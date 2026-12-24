"""Microsoft data export provider: Outlook mail, contacts, calendar and OneDrive."""

import datetime
import json
import logging
import os
import pathlib
import urllib.parse
import uuid
import webbrowser

import requests

import data_scraper.providers.base
import data_scraper.utils.files
import data_scraper.utils.formats
import data_scraper.utils.http
import data_scraper.utils.storage

try:
    import msal
except ImportError:
    msal = None

log = logging.getLogger(__name__)

DataType = data_scraper.providers.base.DataType
ExportError = data_scraper.providers.base.ExportError
ExportProgress = data_scraper.providers.base.ExportProgress
ItemError = data_scraper.utils.http.ItemError

SCOPES = [
    f"https://graph.microsoft.com/{scope}"
    for scope in ("Mail.Read", "Contacts.Read", "Calendars.Read", "Files.Read", "User.Read")
]
AUTHORITY = "https://login.microsoftonline.com/common"
USER_CONFIG = pathlib.Path.home() / ".config" / "data-scraper" / "microsoft.json"
SYSTEM_CONFIG = pathlib.Path("/opt/openfactory/cloud-scraper/credentials/microsoft.json")

_ME = "https://graph.microsoft.com/v1.0/me"
_DAYS = {"sunday": "SU", "monday": "MO", "tuesday": "TU", "wednesday": "WE",
         "thursday": "TH", "friday": "FR", "saturday": "SA"}
_POSITION = {"first": 1, "second": 2, "third": 3, "fourth": 4, "last": -1}


def recurrence_rule(recurrence: dict, start, zone) -> str:
    """Convert a Graph patternedRecurrence to an iCalendar RRULE."""
    pattern, limits = recurrence["pattern"], recurrence["range"]
    kind = pattern["type"]
    frequency = {"daily": "DAILY", "weekly": "WEEKLY", "absoluteMonthly": "MONTHLY", "relativeMonthly": "MONTHLY",
                 "absoluteYearly": "YEARLY", "relativeYearly": "YEARLY"}[kind]
    parts = [f"FREQ={frequency}", f"INTERVAL={pattern.get('interval') or 1}"]
    if frequency == "YEARLY":
        parts.append(f"BYMONTH={pattern['month']}")
    if kind.startswith("absolute"):
        # Outlook uses the last day when a month is too short, iCalendar skips it.
        day = pattern["dayOfMonth"]
        parts.append("BYMONTHDAY=" + ",".join(map(str, range(28, day + 1) if day > 28 else (day,))))
        if day > 28:
            parts.append("BYSETPOS=-1")
    if kind == "weekly" or kind.startswith("relative"):
        parts.append("BYDAY=" + ",".join(_DAYS[day.lower()] for day in pattern["daysOfWeek"]))
    if kind.startswith("relative"):
        parts.append(f"BYSETPOS={_POSITION[pattern['index'].lower()]}")
    if kind == "weekly":
        parts.append(f"WKST={_DAYS[(pattern.get('firstDayOfWeek') or 'sunday').lower()]}")
    if limits["type"] == "numbered":
        parts.append(f"COUNT={limits['numberOfOccurrences']}")
    elif limits["type"] == "endDate":
        last = datetime.date.fromisoformat(limits["endDate"])
        if isinstance(start, datetime.datetime):
            end = datetime.datetime.combine(last, datetime.time(23, 59, 59), zone)
            parts.append(end.astimezone(datetime.timezone.utc).strftime("UNTIL=%Y%m%dT%H%M%SZ"))
        else:
            parts.append(last.strftime("UNTIL=%Y%m%d"))
    return "RRULE:" + ";".join(parts)


def _instant(value: str) -> datetime.datetime:
    """Parse a UTC time from Graph, which sends seven decimal places."""
    return datetime.datetime.fromisoformat(value[:19]).replace(tzinfo=datetime.timezone.utc)


class MicrosoftProvider(data_scraper.providers.base.BaseProvider):
    name = "Microsoft"
    icon_name = "microsoft"
    supported_data_types = [DataType.EMAIL, DataType.CONTACTS, DataType.CALENDAR, DataType.DRIVE]

    def __init__(self):
        super().__init__()
        self._app = None
        self._cache = None
        self._http = None

    # -- Sign-in --

    def client_id(self) -> str:
        """Return the public client ID, preferring the user's own."""
        for path in (USER_CONFIG, SYSTEM_CONFIG):
            try:
                identifier = json.loads(path.read_text())["client_id"]
                if identifier:
                    return str(identifier)
            except FileNotFoundError:
                continue
            except (OSError, ValueError, KeyError, TypeError):
                log.warning("%s has no Microsoft client ID", path)
        return ""

    @property
    def needs_setup(self) -> bool:
        return not self.client_id()

    def save_client(self, identifier: str) -> None:
        try:
            identifier = str(uuid.UUID(identifier.strip()))
        except ValueError:
            raise ExportError("That is not an application (client) ID.") from None
        data_scraper.utils.files.private_folder(USER_CONFIG.parent)
        data_scraper.utils.files.write(USER_CONFIG, json.dumps({"client_id": identifier}).encode())

    def authenticate(self, progress=lambda message: None) -> bool:
        self.last_error = None
        if msal is None:
            self.last_error = "The Microsoft sign-in library is missing. Reinstall Cloud Scraper."
            return False
        client_id = self.client_id()
        if not client_id:
            self.last_error = "Set up Microsoft sign-in first"
            return False
        try:
            self._cache = msal.SerializableTokenCache()
            saved = data_scraper.utils.storage.load_token("microsoft") or {}
            if saved.get("client_id") == client_id and saved.get("cache"):
                self._cache.deserialize(saved["cache"])
            self._app = msal.PublicClientApplication(client_id, authority=AUTHORITY, token_cache=self._cache)
            if not self._silent_token() and not self._sign_in(progress):
                return False
        except (requests.RequestException, ValueError):
            self.last_error = "Could not reach Microsoft. Check your connection and retry."
            return False
        session = requests.Session()
        session.auth = data_scraper.utils.http.BearerAuth(self._token, ("graph.microsoft.com",))
        session.headers["Prefer"] = 'IdType="ImmutableId", outlook.body-content-type="text"'
        self._http = data_scraper.utils.http.Client("Microsoft", session)
        try:
            profile = self._http.json(_ME)
        except ExportError as exc:
            self.last_error = str(exc)
            return False
        self._user_email = profile.get("mail") or profile.get("userPrincipalName")
        self._authenticated = True
        return True

    def _sign_in(self, progress) -> bool:
        flow = self._app.initiate_device_flow(scopes=SCOPES)
        if "user_code" not in flow:
            log.warning("Microsoft refused the device sign-in (%s)", flow.get("error"))
            self.last_error = "Microsoft refused this client ID. Check that it allows public client flows."
            return False
        progress(f"Enter code {flow['user_code']} at {flow['verification_uri']}")
        webbrowser.open(flow["verification_uri"])
        result = self._app.acquire_token_by_device_flow(flow)
        if "access_token" not in result:
            log.warning("Microsoft sign-in failed (%s)", result.get("error"))
            self.last_error = "Microsoft sign-in was cancelled, refused or timed out"
            return False
        self._remember()
        return True

    def _remember(self) -> None:
        if self._cache.has_state_changed:
            data_scraper.utils.storage.store_token(
                "microsoft", {"client_id": self._app.client_id, "cache": self._cache.serialize()},
            )
            self._cache.has_state_changed = False

    def _silent_token(self) -> str | None:
        accounts = self._app.get_accounts()
        result = self._app.acquire_token_silent(SCOPES, account=accounts[0]) if accounts else None
        self._remember()
        return (result or {}).get("access_token")

    def _token(self) -> str:
        token = self._silent_token()
        if not token:
            raise ExportError("Your Microsoft sign-in expired. Reconnect and export again.")
        return token

    def disconnect(self) -> None:
        super().disconnect()
        self._app = self._cache = self._http = None
        data_scraper.utils.storage.delete_token("microsoft")

    # -- Exports --

    def _exporters(self):
        return {
            DataType.EMAIL: self._export_email,
            DataType.CONTACTS: self._export_contacts,
            DataType.CALENDAR: self._export_calendar,
            DataType.DRIVE: self._export_drive,
        }

    def _pages(self, url: str, **params):
        params = {f"${key}": value for key, value in params.items()}
        while url:
            page = self._http.json(url, params=params)
            yield from page.get("value") or []
            url, params = page.get("@odata.nextLink"), None

    @staticmethod
    def _path(identifier: str) -> str:
        return urllib.parse.quote(identifier, safe="")

    def _export_email(self, dest_dir, progress_cb):
        files = data_scraper.utils.files
        folder = files.private_folder(dest_dir, "microsoft", "email")
        report = files.Report(self, folder, "messages")
        progress_cb(ExportProgress(DataType.EMAIL, 0, 0, "Listing messages"))
        messages = list(self._pages(f"{_ME}/messages", top=500, select="id,subject,receivedDateTime"))
        saved = {path.stem.rsplit("_", 1)[-1] for path in folder.glob("*.eml")}
        total = len(messages)
        for number, message in enumerate(messages, 1):
            key = files.short_id(message["id"])
            if key not in saved:
                subject = files.safe_name(message.get("subject"), "no subject", 80)
                name = f"{(message.get('receivedDateTime') or 'undated')[:10]}_{subject}_{key}.eml"
                try:
                    self._http.download(f"{_ME}/messages/{self._path(message['id'])}/$value", folder / name)
                except ItemError as exc:
                    if exc.status != 404:
                        report.failed(name, exc)
            if number % 10 == 0 or number == total:
                progress_cb(ExportProgress(DataType.EMAIL, number, total, f"Email {number}/{total}"))
        report.finish(total)
        return folder

    def _export_contacts(self, dest_dir, progress_cb):
        files = data_scraper.utils.files
        folder = files.private_folder(dest_dir, "microsoft", "contacts")
        contacts = {entry["id"]: entry for entry in self._pages(f"{_ME}/contacts", top=100)}
        waiting = [f"{_ME}/contactFolders"]
        while waiting:
            for entry in self._pages(waiting.pop(), top=100):
                url = f"{_ME}/contactFolders/{self._path(entry['id'])}"
                contacts.update((item["id"], item) for item in self._pages(f"{url}/contacts", top=100))
                waiting.append(f"{url}/childFolders")
            progress_cb(ExportProgress(DataType.CONTACTS, 0, 0, f"Read {len(contacts)} contacts"))
        files.write(folder / "contacts.vcf", "".join(map(self._card, contacts.values())).encode())
        progress_cb(ExportProgress(DataType.CONTACTS, 1, 1, f"{len(contacts)} contacts exported"))
        return folder

    @staticmethod
    def _card(contact: dict) -> str:
        phones = [("CELL", contact.get("mobilePhone"))]
        phones += [("HOME", number) for number in contact.get("homePhones") or []]
        phones += [("WORK", number) for number in contact.get("businessPhones") or []]
        addresses = []
        for kind, field in (("HOME", "homeAddress"), ("WORK", "businessAddress"), ("POSTAL", "otherAddress")):
            value = contact.get(field) or {}
            addresses.append((kind, ("", "", *(value.get(part) or "" for part in (
                "street", "city", "state", "postalCode", "countryOrRegion",
            )))))
        return data_scraper.utils.formats.vcard(
            contact.get("displayName") or "", contact.get("surname") or "", contact.get("givenName") or "",
            contact.get("middleName") or "",
            emails=[entry.get("address") for entry in contact.get("emailAddresses") or []],
            phones=phones, addresses=addresses, organization=contact.get("companyName") or "",
            title=contact.get("jobTitle") or "", birthday=(contact.get("birthday") or "")[:10],
            note=contact.get("personalNotes") or "", urls=[contact.get("businessHomePage")],
        )

    def _export_calendar(self, dest_dir, progress_cb):
        files, formats = data_scraper.utils.files, data_scraper.utils.formats
        folder = files.private_folder(dest_dir, "microsoft", "calendar")
        report = files.Report(self, folder, "calendar entries")
        names = files.Names()
        count = 0
        for calendar in self._pages(f"{_ME}/calendars", top=100):
            title = calendar.get("name") or "Calendar"
            target = names.claim(pathlib.Path(files.safe_name(title, "calendar") + ".ics"))
            result = formats.calendar(title)
            try:
                for event in self._pages(f"{_ME}/calendars/{self._path(calendar['id'])}/events", top=100):
                    count += 1
                    try:
                        for component in self._events(event):
                            result.add_component(component)
                    except (KeyError, ValueError, TypeError, ItemError) as exc:
                        reason = exc if isinstance(exc, ItemError) else f"unreadable event ({type(exc).__name__})"
                        report.failed(event.get("subject") or "event", reason)
                    if count % 20 == 0:
                        progress_cb(ExportProgress(DataType.CALENDAR, 0, 0, f"Read {count} calendar entries"))
            except ItemError as exc:
                report.failed(title, exc)
                continue
            files.write(folder / target, formats.calendar_bytes(result))
        progress_cb(ExportProgress(DataType.CALENDAR, 1, 1, f"{count} calendar entries exported"))
        report.finish(count)
        return folder

    def _events(self, event: dict):
        """Return one event and, for a series, its changed dates."""
        master = self._event(event)
        if event.get("type") != "seriesMaster":
            return [master]
        start, zone = master.decoded("dtstart"), self._zone(event)
        data_scraper.utils.formats.add_line(master, recurrence_rule(event["recurrence"], start, zone))
        changes = self._http.json(
            f"{_ME}/events/{self._path(event['id'])}",
            params={"$select": "subject,start,end,isAllDay,body,location,organizer,attendees,createdDateTime,"
                               "lastModifiedDateTime,originalStart,originalStartTimeZone,occurrenceId,"
                               "exceptionOccurrences,cancelledOccurrences",
                    "$expand": "exceptionOccurrences"},
        )

        def original(changed_id):
            """Occurrence IDs end in the date the series had planned."""
            day = datetime.date.fromisoformat(changed_id[-10:])
            return datetime.datetime.combine(day, start.time(), zone) if isinstance(start, datetime.datetime) else day

        for occurrence in changes.get("cancelledOccurrences") or []:
            master.add("exdate", original(occurrence))
        result = [master]
        for changed in changes.get("exceptionOccurrences") or []:
            component = self._event({**changed, "iCalUId": event.get("iCalUId") or event["id"]})
            component.add("recurrence-id", original(changed["occurrenceId"]))
            result.append(component)
        return result

    def _zone(self, event: dict):
        zone = data_scraper.utils.formats.timezone(event.get("originalStartTimeZone"))
        if zone is None:
            note = "Some events use a custom time zone and were saved in UTC."
            if note not in self.notes:
                self.notes.append(note)
        return zone or datetime.timezone.utc

    def _event(self, event: dict):
        zone = self._zone(event)
        start, end = (_instant(event[key]["dateTime"]) for key in ("start", "end"))
        if event.get("isAllDay"):
            start, end = start.date(), end.date()
        else:
            start, end = start.astimezone(zone), end.astimezone(zone)

        def stamp(key):
            return _instant(event[key]) if event.get(key) else None

        def address(person):
            return ((person or {}).get("emailAddress") or {}).get("address") or ""

        return data_scraper.utils.formats.event(
            event.get("iCalUId") or event["id"], start, end, summary=event.get("subject") or "",
            description=((event.get("body") or {}).get("content") or "").strip(),
            location=(event.get("location") or {}).get("displayName") or "",
            created=stamp("createdDateTime"), updated=stamp("lastModifiedDateTime"),
            organizer=address(event.get("organizer")), attendees=map(address, event.get("attendees") or []),
        )

    def _export_drive(self, dest_dir, progress_cb):
        files = data_scraper.utils.files
        folder = files.private_folder(dest_dir, "microsoft", "onedrive")
        report = files.Report(self, folder, "files")
        names = files.Names()
        waiting = [(f"{_ME}/drive/root/children", pathlib.Path())]
        documents = []
        while waiting:
            url, parent = waiting.pop()
            for entry in self._pages(url, top=200):
                relative = names.claim(parent / files.safe_name(entry["name"]))
                if "folder" in entry:
                    files.private_folder(folder, relative)
                    waiting.append((f"{_ME}/drive/items/{self._path(entry['id'])}/children", relative))
                elif "file" in entry:
                    documents.append((entry, relative))
                else:
                    report.skipped(str(relative), "a notebook or shared link that OneDrive does not offer as a file")
            progress_cb(ExportProgress(DataType.DRIVE, 0, 0, f"Found {len(documents)} files"))
        total = len(documents)
        for number, (entry, relative) in enumerate(documents, 1):
            try:
                self._save_file(entry, folder / relative)
            except ItemError as exc:
                report.failed(str(relative), exc)
            progress_cb(ExportProgress(DataType.DRIVE, number, total, f"OneDrive {number}/{total}"))
        report.finish(total)
        return folder

    def _save_file(self, entry: dict, target: pathlib.Path) -> None:
        modified = _instant(entry["lastModifiedDateTime"]).timestamp()
        size = entry.get("size")
        if target.is_file():
            state = target.stat()
            if int(state.st_mtime) == int(modified) and state.st_size == size:
                return
        self._http.download(f"{_ME}/drive/items/{self._path(entry['id'])}/content", target, size)
        os.utime(target, (modified, modified))
