"""Apple data export provider: iCloud Mail, Contacts and Calendar.

Uses the services Apple opens to other apps through app-specific passwords:
IMAP, CardDAV and CalDAV. Apple offers no such access to iCloud Drive or Photos.
The photo library has its own provider, which continues an icloud.com session.
"""

import base64
import email
import email.policy
import imaplib
import logging
import re
import ssl
import time
import urllib.parse
import xml.etree.ElementTree

import requests

import data_scraper.providers.base
import data_scraper.utils.files
import data_scraper.utils.formats
import data_scraper.utils.http
import data_scraper.utils.storage

log = logging.getLogger(__name__)

DataType = data_scraper.providers.base.DataType
ExportError = data_scraper.providers.base.ExportError
ExportProgress = data_scraper.providers.base.ExportProgress

CARDDAV_URL = "https://contacts.icloud.com/"
CALDAV_URL = "https://caldav.icloud.com/"
IMAP_HOST = "imap.mail.me.com"
MAIL_DOMAINS = ("icloud.com", "me.com", "mac.com")
_BATCH = 50
_ATTEMPTS = 4
_NS = {"d": "DAV:", "card": "urn:ietf:params:xml:ns:carddav", "cal": "urn:ietf:params:xml:ns:caldav"}
_XMLNS = 'xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav" xmlns:cal="urn:ietf:params:xml:ns:caldav"'
_REFUSED = "Apple refused the sign-in. Use an app-specific password, not your Apple Account password."


def _trusted(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and (host == "icloud.com" or host.endswith(".icloud.com"))


def decode_mailbox(name: str) -> str:
    """Decode the modified UTF-7 that IMAP uses for folder names."""
    def decode(match):
        if not match[1]:
            return "&"
        encoded = match[1].replace(",", "/")
        return base64.b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-16-be", "replace")
    return re.sub(r"&([^-]*)-", decode, name)


PASSWORD_PAGE = "https://account.apple.com/account/manage"


class AppleProvider(data_scraper.providers.base.BaseProvider):
    name = "Apple"
    icon_name = "apple"
    key = "apple"
    experimental = True
    supported_data_types = [DataType.EMAIL, DataType.CONTACTS, DataType.CALENDAR]

    def __init__(self):
        super().__init__()
        self._session = requests.Session()
        self._apple_id: str | None = None
        self._password: str | None = None
        self._mail_address: str | None = None

    @property
    def has_saved_sign_in(self) -> bool:
        return bool((data_scraper.utils.storage.load_token("apple") or {}).get("password"))

    def authenticate(self, progress=lambda message: None) -> bool:
        """Sign in again with the app-specific password from the desktop keyring."""
        saved = data_scraper.utils.storage.load_token("apple") or {}
        if saved.get("apple_id") and saved.get("password"):
            return self.set_credentials(saved["apple_id"], saved["password"], saved.get("mail_address"))
        self.last_error = "Enter your Apple Account email and an app-specific password"
        return False

    def set_credentials(self, apple_id: str, password: str, mail_address: str | None = None) -> bool:
        """Check the app-specific password against iCloud and remember it."""
        self.last_error = None
        self._apple_id, self._password, self._mail_address = apple_id, password, mail_address or None
        self._session.auth = (apple_id, password)
        try:
            self._principal(CALDAV_URL)
        except ExportError as exc:
            self.last_error = str(exc)
            if self.last_error == _REFUSED:
                data_scraper.utils.storage.delete_token("apple")
            self._forget()
            return False
        data_scraper.utils.storage.store_token("apple", {
            "apple_id": apple_id, "password": password, "mail_address": self._mail_address,
        })
        self._authenticated = True
        self._user_email = apple_id
        return True

    def _exporters(self):
        return {
            DataType.EMAIL: self._export_email,
            DataType.CONTACTS: self._export_contacts,
            DataType.CALENDAR: self._export_calendar,
        }

    # -- Contacts and calendars --

    def _send(self, method: str, url: str, body: str, depth: str):
        for attempt in range(_ATTEMPTS):
            reply = None
            try:
                reply = self._session.request(
                    method, url, data=f'<?xml version="1.0" encoding="UTF-8"?>{body}'.encode(),
                    headers={"Depth": depth, "Content-Type": "application/xml; charset=utf-8"},
                    timeout=(10, 60), allow_redirects=False,
                )
                if reply.status_code not in data_scraper.utils.http.RETRY_STATUS:
                    break
            except requests.RequestException:
                pass
            if attempt < _ATTEMPTS - 1:
                time.sleep(data_scraper.utils.http.retry_delay(attempt, reply))
        if reply is None:
            raise ExportError("Could not reach iCloud. Check your connection and retry.")
        return reply

    def _dav(self, method: str, url: str, body: str, depth: str = "0"):
        """Send a DAV request. The password only ever goes to iCloud hosts."""
        for _ in range(6):
            if not _trusted(url):
                raise ExportError("Apple redirected to an unexpected address.")
            reply = self._send(method, url, body, depth)
            if reply.status_code not in (301, 302, 307, 308):
                break
            url = urllib.parse.urljoin(url, reply.headers.get("Location", ""))
        if reply.status_code in (401, 403):
            raise ExportError(_REFUSED)
        if reply.status_code != 207:
            raise ExportError(f"iCloud returned HTTP {reply.status_code}. Please retry.")
        try:
            return url, xml.etree.ElementTree.fromstring(reply.content)
        except xml.etree.ElementTree.ParseError:
            raise ExportError("iCloud sent an unreadable answer. Please retry.") from None

    def _href(self, url: str, prop: str) -> str:
        url, tree = self._dav("PROPFIND", url, f"<d:propfind {_XMLNS}><d:prop><{prop}/></d:prop></d:propfind>")
        href = tree.findtext(f".//{prop}/d:href", None, _NS)
        if not href:
            raise ExportError("iCloud did not say where this data is stored. Please retry.")
        return urllib.parse.urljoin(url, href.strip())

    def _principal(self, server: str) -> str:
        return self._href(server, "d:current-user-principal")

    def _collections(self, home: str, kind: str) -> list[tuple[str, str]]:
        """List (url, name) of the address books or calendars in a home folder."""
        url, tree = self._dav(
            "PROPFIND", home,
            f"<d:propfind {_XMLNS}><d:prop><d:resourcetype/><d:displayname/></d:prop></d:propfind>", "1",
        )
        return [
            (urllib.parse.urljoin(url, entry.findtext("d:href", "", _NS).strip()),
             entry.findtext(".//d:displayname", "", _NS) or "")
            for entry in tree.findall("d:response", _NS)
            if entry.find(f".//d:resourcetype/{kind}", _NS) is not None
        ]

    def _documents(self, collection: str, multiget: str, data: str, report, on_progress) -> list[str]:
        """Read every item of a collection in batches."""
        url, tree = self._dav(
            "PROPFIND", collection,
            f"<d:propfind {_XMLNS}><d:prop><d:getetag/><d:resourcetype/></d:prop></d:propfind>", "1",
        )
        hrefs = [
            entry.findtext("d:href", "", _NS).strip() for entry in tree.findall("d:response", _NS)
            if entry.find(".//d:resourcetype/d:collection", _NS) is None
            and entry.find(".//d:getetag", _NS) is not None
        ]
        documents = []
        for start in range(0, len(hrefs), _BATCH):
            batch = hrefs[start:start + _BATCH]
            items = "".join(f"<d:href>{self._xml(href)}</d:href>" for href in batch)
            _, tree = self._dav(
                "REPORT", url,
                f"<{multiget} {_XMLNS}><d:prop><d:getetag/><{data}/></d:prop>{items}</{multiget}>", "1",
            )
            found = [text for text in (e.findtext(f".//{data}", "", _NS).strip()
                                       for e in tree.findall("d:response", _NS)) if text]
            documents += found
            for _ in range(len(batch) - len(found)):
                report.failed("item", "iCloud did not return it")
            on_progress(min(start + _BATCH, len(hrefs)), len(hrefs))
        return documents

    @staticmethod
    def _xml(text: str) -> str:
        return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def _export_contacts(self, dest_dir, progress_cb):
        folder = data_scraper.utils.files.private_folder(dest_dir, "apple", "contacts")
        report = data_scraper.utils.files.Report(self, folder, "contacts")
        home = self._href(self._principal(CARDDAV_URL), "card:addressbook-home-set")
        cards = []
        for url, _ in self._collections(home, "card:addressbook"):
            cards += self._documents(
                url, "card:addressbook-multiget", "card:address-data", report,
                lambda done, total: progress_cb(ExportProgress(DataType.CONTACTS, done, total, f"Contact {done}/{total}")),
            )
        text = "".join(card.replace("\r\n", "\n").replace("\n", "\r\n") + "\r\n" for card in cards)
        data_scraper.utils.files.write(folder / "contacts.vcf", text.encode())
        progress_cb(ExportProgress(DataType.CONTACTS, 1, 1, f"{len(cards)} contacts exported"))
        report.finish(len(cards))
        return folder

    def _export_calendar(self, dest_dir, progress_cb):
        folder = data_scraper.utils.files.private_folder(dest_dir, "apple", "calendar")
        report = data_scraper.utils.files.Report(self, folder, "calendar entries")
        home = self._href(self._principal(CALDAV_URL), "cal:calendar-home-set")
        names = data_scraper.utils.files.Names()
        count = 0
        for url, name in self._collections(home, "cal:calendar"):
            entries = self._documents(
                url, "cal:calendar-multiget", "cal:calendar-data", report,
                lambda done, total: progress_cb(ExportProgress(DataType.CALENDAR, done, total, f"{name}: {done}/{total}")),
            )
            count += len(entries)
            target = names.claim(folder / (data_scraper.utils.files.safe_name(name, "calendar") + ".ics"))
            data_scraper.utils.files.write(target, data_scraper.utils.formats.merge_calendars(name, entries))
        progress_cb(ExportProgress(DataType.CALENDAR, 1, 1, f"{count} calendar entries exported"))
        report.finish(count)
        return folder

    # -- Mail --

    def _mail_login(self):
        address = self._mail_address or self._apple_id
        local, _, domain = address.partition("@")
        users = [local, address] if domain.lower() in MAIL_DOMAINS else [address]
        try:
            for user in users:
                connection = imaplib.IMAP4_SSL(IMAP_HOST, 993, ssl_context=ssl.create_default_context(), timeout=60)
                try:
                    connection.login(user, self._password)
                    return connection
                except imaplib.IMAP4.error:
                    connection.shutdown()
        except OSError:
            raise ExportError("Could not reach iCloud Mail. Check your connection and retry.") from None
        raise ExportError("iCloud Mail refused the sign-in. Reconnect and enter your iCloud Mail address.")

    def _export_email(self, dest_dir, progress_cb):
        files = data_scraper.utils.files
        folder = files.private_folder(dest_dir, "apple", "email")
        report = files.Report(self, folder, "messages")
        connection = self._mail_login()
        seen = 0
        try:
            for raw in connection.list()[1]:
                match = re.match(rb'\((?P<flags>[^)]*)\) (?:"(?P<sep>.)"|NIL) (?P<name>.+)$', raw or b"")
                if not match or b"\\noselect" in match["flags"].lower():
                    continue
                mailbox = match["name"].decode("ascii", "replace")
                label = decode_mailbox(mailbox.strip('"'))
                parts = label.split((match["sep"] or b"/").decode())
                target = files.private_folder(folder, *(files.safe_name(part) for part in parts))
                quoted = mailbox if mailbox.startswith('"') else f'"{mailbox}"'
                if connection.select(quoted, readonly=True)[0] != "OK":
                    report.failed(label, "iCloud Mail did not open this folder")
                    continue
                validity = (connection.response("UIDVALIDITY")[1] or [b"0"])[0] or b"0"
                status, found = connection.uid("SEARCH", "ALL")
                if status != "OK":
                    report.failed(label, "iCloud Mail did not list this folder")
                    continue
                uids = (found[0] or b"").split()
                saved = {path.stem.rsplit("_", 1)[-1] for path in target.glob("*.eml")}
                for number, uid in enumerate(uids, 1):
                    seen += 1
                    key = f"{validity.decode()}-{uid.decode()}"
                    if key not in saved:
                        status, data = connection.uid("FETCH", uid, "(BODY.PEEK[])")
                        body = next((part[1] for part in data or [] if isinstance(part, tuple)), None)
                        if status == "OK" and body:
                            files.write(target / f"{self._subject(body)}_{key}.eml", body)
                        else:
                            report.failed(f"{label} message {uid.decode()}", "iCloud Mail did not return it")
                    if number % 10 == 0 or number == len(uids):
                        progress_cb(ExportProgress(DataType.EMAIL, number, len(uids), f"{label}: {number}/{len(uids)}"))
        except (imaplib.IMAP4.error, OSError):
            raise ExportError(f"iCloud Mail closed the connection after {seen} messages. Export again to continue.") from None
        finally:
            try:
                connection.logout()
            except (imaplib.IMAP4.error, OSError):
                pass
        report.finish(seen)
        return folder

    @staticmethod
    def _subject(raw: bytes) -> str:
        try:
            subject = email.message_from_bytes(raw, policy=email.policy.default)["Subject"]
        except (ValueError, LookupError, IndexError, AttributeError):
            subject = None
        return data_scraper.utils.files.safe_name(str(subject or ""), "no subject", 80)

    def _forget(self):
        self._session = requests.Session()
        self._apple_id = self._password = self._mail_address = None

    def disconnect(self) -> None:
        super().disconnect()
        self._forget()
        data_scraper.utils.storage.delete_token("apple")
