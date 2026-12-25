"""Google data export provider: Gmail, Contacts, Calendar, Drive and picked Photos."""

import base64
import datetime
import email
import email.policy
import json
import logging
import os
import pathlib
import time
import urllib.parse
import webbrowser

import requests

import data_scraper.providers.base
import data_scraper.utils.files
import data_scraper.utils.formats
import data_scraper.utils.http
import data_scraper.utils.storage

try:
    import google.auth.exceptions
    import google.auth.transport.requests
    import google.oauth2.credentials
    import google_auth_oauthlib.flow
    HAS_SDK = True
except ImportError:
    HAS_SDK = False

log = logging.getLogger(__name__)

DataType = data_scraper.providers.base.DataType
ExportError = data_scraper.providers.base.ExportError
ExportProgress = data_scraper.providers.base.ExportProgress
ItemError = data_scraper.utils.http.ItemError

_SCOPE = "https://www.googleapis.com/auth/"
TYPE_SCOPES = {
    DataType.EMAIL: _SCOPE + "gmail.readonly",
    DataType.CONTACTS: _SCOPE + "contacts.readonly",
    DataType.CALENDAR: _SCOPE + "calendar.readonly",
    DataType.DRIVE: _SCOPE + "drive.readonly",
    DataType.PHOTOS: _SCOPE + "photospicker.mediaitems.readonly",
}
SCOPES = [*TYPE_SCOPES.values(), "openid", _SCOPE + "userinfo.email"]

USER_CONFIG = pathlib.Path.home() / ".config" / "data-scraper" / "google-credentials.json"
SYSTEM_CONFIG = pathlib.Path("/opt/openfactory/cloud-scraper/credentials/google.json")

_GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
_PEOPLE = "https://people.googleapis.com/v1/people/me/connections"
_CALENDAR = "https://www.googleapis.com/calendar/v3"
_DRIVE = "https://www.googleapis.com/drive/v3/files"
_PICKER = "https://photospicker.googleapis.com/v1"
_DOMAINS = ("googleapis.com", "google.com", "googleusercontent.com")
_USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"

_NATIVE = "application/vnd.google-apps."
_OFFICE = "application/vnd.openxmlformats-officedocument."
_NATIVE_EXPORTS = {
    _NATIVE + "document": (_OFFICE + "wordprocessingml.document", ".docx"),
    _NATIVE + "spreadsheet": (_OFFICE + "spreadsheetml.sheet", ".xlsx"),
    _NATIVE + "presentation": (_OFFICE + "presentationml.presentation", ".pptx"),
    _NATIVE + "drawing": ("application/pdf", ".pdf"),
    _NATIVE + "script": (_NATIVE + "script+json", ".json"),
}


def _seconds(duration: str | None, default: float) -> float:
    try:
        return float((duration or "").removesuffix("s"))
    except ValueError:
        return default


class GoogleProvider(data_scraper.providers.base.BaseProvider):
    name = "Google"
    icon_name = "google"
    key = "google"
    client_hint = "FILE"
    # Google opens its photo picker in the browser.
    local_data_types = (DataType.PHOTOS,)
    supported_data_types = list(TYPE_SCOPES)

    def __init__(self):
        super().__init__()
        self._creds = None
        self._http = None

    # -- Sign-in --

    def client_config(self) -> dict | None:
        """Return the desktop OAuth client, preferring the user's own."""
        for path in (USER_CONFIG, SYSTEM_CONFIG):
            try:
                config = json.loads(path.read_text())
                if config["installed"]["client_id"]:
                    return config
            except FileNotFoundError:
                continue
            except (OSError, ValueError, KeyError, TypeError):
                log.warning("%s is not a Google desktop client file", path)
        return None

    @property
    def needs_setup(self) -> bool:
        return self.client_config() is None

    def save_client(self, source: pathlib.Path | str) -> None:
        """Keep a copy of the client file downloaded from Google Cloud Console."""
        try:
            content = pathlib.Path(source).expanduser().read_bytes()
            valid = bool(json.loads(content)["installed"]["client_id"])
        except (OSError, ValueError, KeyError, TypeError):
            valid = False
        if not valid:
            raise ExportError("That is not a Google client file for a desktop app.")
        data_scraper.utils.files.private_folder(USER_CONFIG.parent)
        data_scraper.utils.files.write(USER_CONFIG, content)

    def authenticate(self, progress=lambda message: None) -> bool:
        self.last_error = None
        if not HAS_SDK:
            self.last_error = "The Google sign-in library is missing. Reinstall Cloud Scraper."
            return False
        if self._restore() or (not self.unattended and self._sign_in(progress)):
            session = requests.Session()
            session.auth = data_scraper.utils.http.BearerAuth(self._token, _DOMAINS)
            self._http = data_scraper.utils.http.Client("Google", session)
            try:
                self._user_email = self._http.json(_USERINFO).get("email")
            except ExportError as exc:
                self.last_error = str(exc)
                return False
            self._authenticated = True
            return True
        return False

    def _restore(self) -> bool:
        saved = data_scraper.utils.storage.load_token("google")
        if not saved:
            return False
        try:
            self._creds = google.oauth2.credentials.Credentials.from_authorized_user_info(saved)
            if not self._creds.valid:
                self._creds.refresh(google.auth.transport.requests.Request())
        except (ValueError, google.auth.exceptions.GoogleAuthError):
            return False
        # Sign in again when an earlier version asked for different access.
        return _SCOPE + "photospicker.mediaitems.readonly" in (saved.get("asked") or [])

    def _sign_in(self, progress) -> bool:
        config = self.client_config()
        if not config:
            self.last_error = "Set up Google sign-in first"
            return False
        progress("Approve access in your browser")
        # Google lets people untick single permissions. Accept what they allow.
        os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
        try:
            flow = google_auth_oauthlib.flow.InstalledAppFlow.from_client_config(config, SCOPES)
            self._creds = flow.run_local_server(port=0, prompt="consent", timeout_seconds=300)
            granted = flow.oauth2session.token.get("scope") or []
        except Exception as exc:
            log.warning("Google sign-in failed (%s)", type(exc).__name__)
            self.last_error = "Google sign-in was cancelled, refused or timed out"
            return False
        granted = granted.split() if isinstance(granted, str) else list(granted)
        saved = json.loads(self._creds.to_json())
        data_scraper.utils.storage.store_token("google", {**saved, "scopes": granted, "asked": SCOPES})
        self._creds = google.oauth2.credentials.Credentials.from_authorized_user_info({**saved, "scopes": granted})
        return True

    def _token(self) -> str:
        if not self._creds.valid:
            try:
                self._creds.refresh(google.auth.transport.requests.Request())
            except google.auth.exceptions.TransportError:
                raise requests.ConnectionError("Could not renew the sign-in") from None
            except google.auth.exceptions.GoogleAuthError:
                raise ExportError("Your Google sign-in expired. Disconnect, connect again and export again.") from None
        return self._creds.token

    def disconnect(self) -> None:
        super().disconnect()
        self._creds = self._http = None
        data_scraper.utils.storage.delete_token("google")

    # -- Exports --

    def _exporters(self):
        return {
            DataType.EMAIL: self._export_email,
            DataType.CONTACTS: self._export_contacts,
            DataType.CALENDAR: self._export_calendar,
            DataType.DRIVE: self._export_drive,
            DataType.PHOTOS: self._export_photos,
        }

    def export_data(self, data_types, dest_dir, progress_cb=None):
        granted = getattr(self._creds, "scopes", None) or []
        for data_type in data_types:
            if self._authenticated and TYPE_SCOPES[data_type] not in granted:
                raise ExportError("You did not allow this access. Disconnect, connect again and tick it.")
        return super().export_data(data_types, dest_dir, progress_cb)

    def _pages(self, url: str, key: str, **params):
        while True:
            page = self._http.json(url, params=params)
            yield from page.get(key) or []
            if not page.get("nextPageToken"):
                return
            params["pageToken"] = page["nextPageToken"]

    def _export_email(self, dest_dir, progress_cb):
        files = data_scraper.utils.files
        folder = files.private_folder(dest_dir, "google", "email")
        report = files.Report(self, folder, "messages")
        progress_cb(ExportProgress(DataType.EMAIL, 0, 0, "Listing messages"))
        identifiers = [message["id"] for message in self._pages(_GMAIL, "messages", maxResults=500)]
        saved = {path.stem.rsplit("_", 1)[-1] for path in folder.glob("*.eml")}
        total = len(identifiers)
        for number, identifier in enumerate(identifiers, 1):
            if identifier not in saved:
                try:
                    raw = self._http.json(f"{_GMAIL}/{identifier}", params={"format": "raw"})["raw"]
                    content = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
                    files.write(folder / f"{self._title(content)}_{identifier}.eml", content)
                except (ItemError, KeyError, ValueError) as exc:
                    if getattr(exc, "status", 0) != 404:
                        report.failed(identifier, exc)
            if number % 10 == 0 or number == total:
                progress_cb(ExportProgress(DataType.EMAIL, number, total, f"Email {number}/{total}"))
        report.finish(total)
        return folder

    @staticmethod
    def _title(content: bytes) -> str:
        message = email.message_from_bytes(content, policy=email.policy.default)
        try:
            day = message["Date"].datetime.strftime("%Y-%m-%d_")
        except (AttributeError, ValueError, TypeError, IndexError, LookupError):
            day = ""
        try:
            subject = str(message["Subject"] or "")
        except (AttributeError, ValueError, TypeError, IndexError, LookupError):
            subject = ""
        return day + data_scraper.utils.files.safe_name(subject, "no subject", 80)

    def _export_contacts(self, dest_dir, progress_cb):
        files = data_scraper.utils.files
        folder = files.private_folder(dest_dir, "google", "contacts")
        cards = []
        fields = "names,emailAddresses,phoneNumbers,addresses,organizations,birthdays,biographies,urls"
        for person in self._pages(_PEOPLE, "connections", pageSize=1000, personFields=fields):
            cards.append(self._card(person))
            if len(cards) % 100 == 0:
                progress_cb(ExportProgress(DataType.CONTACTS, 0, 0, f"Read {len(cards)} contacts"))
        files.write(folder / "contacts.vcf", "".join(cards).encode())
        progress_cb(ExportProgress(DataType.CONTACTS, 1, 1, f"{len(cards)} contacts exported"))
        return folder

    @staticmethod
    def _card(person: dict) -> str:
        def values(field, key="value"):
            return [entry.get(key, "") for entry in person.get(field) or []]

        def kind(entry):
            return {"mobile": "CELL", "home": "HOME", "work": "WORK"}.get(entry.get("type"), "VOICE")

        name = (person.get("names") or [{}])[0]
        work = (person.get("organizations") or [{}])[0]
        date = ((person.get("birthdays") or [{}])[0]).get("date") or {}
        birthday = ""
        if date.get("month") and date.get("day"):
            birthday = f"{date.get('year') or 1604:04d}-{date['month']:02d}-{date['day']:02d}"
        return data_scraper.utils.formats.vcard(
            name.get("displayName", ""), name.get("familyName", ""), name.get("givenName", ""),
            name.get("middleName", ""), emails=values("emailAddresses"),
            phones=[(kind(entry), entry.get("value")) for entry in person.get("phoneNumbers") or []],
            addresses=[
                ("WORK" if entry.get("type") == "work" else "HOME", tuple(entry.get(part, "") for part in (
                    "poBox", "extendedAddress", "streetAddress", "city", "region", "postalCode", "country",
                ))) for entry in person.get("addresses") or []
            ],
            organization=work.get("name", ""), title=work.get("title", ""), birthday=birthday,
            note="\n".join(filter(None, values("biographies"))), urls=values("urls"),
        )

    def _export_calendar(self, dest_dir, progress_cb):
        files = data_scraper.utils.files
        folder = files.private_folder(dest_dir, "google", "calendar")
        report = files.Report(self, folder, "calendar entries")
        names = files.Names()
        calendars = list(self._pages(f"{_CALENDAR}/users/me/calendarList", "items", maxResults=250))
        count = 0
        for number, entry in enumerate(calendars, 1):
            title = entry.get("summaryOverride") or entry.get("summary") or entry["id"]
            url = f"{_CALENDAR}/calendars/{urllib.parse.quote(entry['id'], safe='')}/events"
            target = names.claim(pathlib.Path(files.safe_name(title, "calendar") + ".ics"))
            try:
                events = list(self._pages(url, "items", maxResults=2500))
            except ItemError as exc:
                report.failed(title, exc)
                continue
            count += len(events)
            files.write(folder / target, self._calendar(title, events, entry.get("timeZone"), report))
            progress_cb(ExportProgress(DataType.CALENDAR, number, len(calendars), f"Calendar {number}/{len(calendars)}"))
        report.finish(count)
        return folder

    @staticmethod
    def _moment(value: dict, zone):
        if value.get("date"):
            return datetime.date.fromisoformat(value["date"])
        moment = datetime.datetime.fromisoformat(value["dateTime"])
        own = data_scraper.utils.formats.timezone(value["timeZone"]) if value.get("timeZone") else None
        return moment.astimezone(own or zone)

    def _calendar(self, title: str, events: list[dict], zone_name, report) -> bytes:
        formats = data_scraper.utils.formats
        result = formats.calendar(title)
        zone = formats.timezone(zone_name) or formats.UTC
        cancelled = {}
        for event in events:
            if event.get("status") == "cancelled" and event.get("recurringEventId") and event.get("originalStartTime"):
                cancelled.setdefault(event["recurringEventId"], []).append(event["originalStartTime"])
        for event in events:
            if event.get("status") == "cancelled":
                continue
            try:
                component = formats.event(
                    event.get("iCalUID") or event["id"], self._moment(event["start"], zone),
                    self._moment(event["end"], zone) if event.get("end") else None,
                    summary=event.get("summary", ""), description=event.get("description", ""),
                    location=event.get("location", ""),
                    created=self._stamp(event.get("created")), updated=self._stamp(event.get("updated")),
                    organizer=(event.get("organizer") or {}).get("email", ""),
                    attendees=[person.get("email") for person in event.get("attendees") or []],
                )
                for line in event.get("recurrence") or []:
                    formats.add_line(component, line)
                if event.get("recurringEventId") and event.get("originalStartTime"):
                    component.add("recurrence-id", self._moment(event["originalStartTime"], zone))
                for original in cancelled.get(event["id"], []):
                    component.add("exdate", self._moment(original, zone))
            except (KeyError, ValueError, TypeError) as exc:
                report.failed(event.get("summary") or event.get("id"), f"unreadable event ({type(exc).__name__})")
                continue
            result.add_component(component)
        return formats.calendar_bytes(result)

    @staticmethod
    def _stamp(value: str | None):
        return datetime.datetime.fromisoformat(value).astimezone(datetime.timezone.utc) if value else None

    def _export_drive(self, dest_dir, progress_cb):
        files = data_scraper.utils.files
        folder = files.private_folder(dest_dir, "google", "drive")
        report = files.Report(self, folder, "files")
        progress_cb(ExportProgress(DataType.DRIVE, 0, 0, "Listing files"))
        root = self._http.json(f"{_DRIVE}/root", params={"fields": "id"})["id"]
        fields = ("nextPageToken,files(id,name,mimeType,size,md5Checksum,modifiedTime,parents,ownedByMe,"
                  "exportLinks,capabilities/canDownload)")
        entries = list(self._pages(
            _DRIVE, "files", pageSize=1000, fields=fields, q="trashed=false", orderBy="createdTime",
        ))
        folders = {entry["id"]: entry for entry in entries if entry["mimeType"] == _NATIVE + "folder"}
        names = files.Names()
        shared = names.claim(pathlib.Path("Shared with me"))
        places = {root: pathlib.Path()}

        def place(entry):
            """Return the folder of an entry, naming its parents first."""
            chain, parent = [], (entry.get("parents") or [None])[0]
            while parent in folders and parent not in places and parent not in chain:
                chain.append(parent)
                parent = (folders[parent].get("parents") or [None])[0]
            path = places.get(parent, pathlib.Path() if entry.get("ownedByMe") else shared)
            for identifier in reversed(chain):
                path = names.claim(path / files.safe_name(folders[identifier]["name"]))
                places[identifier] = path
            return path

        for identifier, entry in folders.items():
            if identifier not in places:
                place({"parents": [identifier], "ownedByMe": entry.get("ownedByMe")})
            files.private_folder(folder, places.get(identifier, ""))
        documents = [entry for entry in entries if entry["id"] not in folders]
        total = len(documents)
        for number, entry in enumerate(documents, 1):
            native = entry["mimeType"].startswith(_NATIVE)
            export = _NATIVE_EXPORTS.get(entry["mimeType"])
            name = files.safe_name(entry["name"]) + (export[1] if export else "")
            relative = names.claim(place(entry) / name)
            if native and not export:
                report.skipped(str(relative), "Google offers no file version of this type")
            elif not (entry.get("capabilities") or {}).get("canDownload", True):
                report.skipped(str(relative), "the owner does not allow downloads")
            else:
                files.private_folder(folder, relative.parent)
                try:
                    self._save_file(entry, export, folder / relative)
                except ItemError as exc:
                    report.failed(str(relative), exc)
            progress_cb(ExportProgress(DataType.DRIVE, number, total, f"Drive {number}/{total}"))
        report.finish(total)
        return folder

    def _save_file(self, entry: dict, export, target: pathlib.Path) -> None:
        modified = self._stamp(entry["modifiedTime"]).timestamp()
        size = None if export else int(entry.get("size") or 0)
        if target.is_file():
            state = target.stat()
            if int(state.st_mtime) == int(modified) and size in (None, state.st_size):
                return
        url = f"{_DRIVE}/{entry['id']}"
        if export:
            try:
                self._http.download(f"{url}/export", target, params={"mimeType": export[0]})
            except ItemError as exc:
                link = (entry.get("exportLinks") or {}).get(export[0])
                if exc.reason != "exportSizeLimitExceeded" or not link:
                    raise
                self._http.download(link, target)
        else:
            self._http.download(url, target, size, entry.get("md5Checksum"), params={"alt": "media"})
        os.utime(target, (modified, modified))

    def _export_photos(self, dest_dir, progress_cb):
        """Save the photos chosen in Google's own picker, the only access Google allows."""
        files = data_scraper.utils.files
        folder = files.private_folder(dest_dir, "google", "photos")
        report = files.Report(self, folder, "photos")
        session = self._http.json(f"{_PICKER}/sessions", "POST", json={})
        url = f"{_PICKER}/sessions/{urllib.parse.quote(session['id'], safe='')}"
        try:
            progress_cb(ExportProgress(DataType.PHOTOS, 0, 0, "Choose photos in your browser, then select Done"))
            if not webbrowser.open(session["pickerUri"]):
                raise ExportError("Could not open Google Photos. Check your default browser.")
            polling = session.get("pollingConfig") or {}
            deadline = time.monotonic() + (_seconds(polling.get("timeoutIn"), 0) or 1800)
            while not session.get("mediaItemsSet"):
                if time.monotonic() > deadline:
                    raise ExportError("No photos were chosen in time. Export again to choose them.")
                time.sleep(max(1, _seconds(polling.get("pollInterval"), 5)))
                session = self._http.json(url)
                polling = session.get("pollingConfig") or polling
            count = self._save_photos(session["id"], folder, report, progress_cb)
        finally:
            try:
                self._http.request("DELETE", url)
            except ExportError:
                log.info("The Google Photos session will expire by itself")
        self.notes.append(
            "Google Photos: only the photos you picked are saved. Use takeout.google.com for the whole library."
        )
        report.finish(count)
        return folder

    def _save_photos(self, session_id: str, folder: pathlib.Path, report, progress_cb) -> int:
        files = data_scraper.utils.files

        def picked():
            return self._pages(f"{_PICKER}/mediaItems", "mediaItems", sessionId=session_id, pageSize=100)

        saved = {path.stem.rsplit("_", 1)[-1] for path in folder.iterdir()}
        # Download addresses expire after an hour, so read each page just before use.
        total = 0
        for item in picked():
            total += 1
            media = item.get("mediaFile") or {}
            name = files.safe_name(media.get("filename"), "photo")
            key = files.short_id(item["id"])
            if key not in saved:
                stem, suffix = os.path.splitext(name)
                video = item.get("type") == "VIDEO"
                status = ((media.get("mediaFileMetadata") or {}).get("videoMetadata") or {}).get("processingStatus")
                try:
                    if video and status not in (None, "READY"):
                        raise ItemError("Google is still processing this video")
                    self._http.download(media["baseUrl"] + ("=dv" if video else "=d"), folder / f"{stem}_{key}{suffix}")
                except (ItemError, KeyError) as exc:
                    report.failed(name, exc)
            progress_cb(ExportProgress(DataType.PHOTOS, 0, 0, f"Saved {total} photos"))
        return total
