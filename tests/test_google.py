"""Offline contracts for the direct Google exports."""

import base64
import datetime
import hashlib
import unittest
import unittest.mock

import icalendar
import requests

import data_scraper.providers.base
import data_scraper.providers.google
import tests.fakes

DataType = data_scraper.providers.base.DataType
ExportError = data_scraper.providers.base.ExportError
google = data_scraper.providers.google
reply = tests.fakes.reply

CLIENT = b'{"installed": {"client_id": "id", "client_secret": "fixture"}}'
CALENDAR = "https://www.googleapis.com/calendar/v3"
DRIVE = "https://www.googleapis.com/drive/v3/files"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
PICKER = "https://photospicker.googleapis.com/v1"


@unittest.skipUnless(google.HAS_SDK, "Google sign-in library not installed")
class GoogleTest(tests.fakes.OfflineTest):
    def setUp(self):
        super().setUp()
        self.config = self.home / "config" / "google.json"
        self.enterContext(unittest.mock.patch.object(google, "USER_CONFIG", self.config))
        self.enterContext(unittest.mock.patch.object(google, "SYSTEM_CONFIG", self.home / "none.json"))
        self.provider = google.GoogleProvider()
        self.routes["GET", "https://openidconnect.googleapis.com/v1/userinfo"] = {"email": "me@example.invalid"}

    def login(self, scopes=google.SCOPES):
        self.keyring["google"] = {
            "token": "fixture", "refresh_token": "r", "client_id": "id", "client_secret": "s",
            "expiry": "2999-01-01T00:00:00Z", "scopes": list(scopes), "asked": google.SCOPES,
        }
        self.assertTrue(self.provider.authenticate(), self.provider.last_error)

    def export(self, kind):
        return self.provider.export_data([kind], self.folder)[kind]

    def test_setup_accepts_only_a_desktop_client_file(self):
        self.assertTrue(self.provider.needs_setup)
        self.assertFalse(self.provider.authenticate())
        source = self.home / "download.json"
        source.write_text('{"web": {"client_id": "id"}}')
        with self.assertRaises(ExportError):
            self.provider.save_client(source)
        source.write_bytes(CLIENT)
        self.provider.save_client(source)
        self.assertFalse(self.provider.needs_setup)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)

    def test_new_sign_in_remembers_the_access_that_was_allowed(self):
        self.config.parent.mkdir()
        self.config.write_bytes(CLIENT)
        flow = unittest.mock.Mock()
        flow.run_local_server.return_value.to_json.return_value = (
            '{"token": "fixture", "refresh_token": "r", "client_id": "id", "client_secret": "s", '
            '"expiry": "2999-01-01T00:00:00Z"}')
        flow.oauth2session.token = {"scope": [google.TYPE_SCOPES[DataType.CONTACTS]]}
        with unittest.mock.patch("google_auth_oauthlib.flow.InstalledAppFlow.from_client_config", return_value=flow):
            self.assertTrue(self.provider.authenticate(), self.provider.last_error)
        self.assertEqual(self.provider.user_email, "me@example.invalid")
        with self.assertRaisesRegex(ExportError, "did not allow"):
            self.export(DataType.EMAIL)
        self.assertEqual(self.keyring["google"]["asked"], google.SCOPES)

    def test_earlier_sign_in_with_the_removed_photos_access_is_not_reused(self):
        self.keyring["google"] = {"token": "t", "refresh_token": "r", "client_id": "id", "client_secret": "s",
                                  "expiry": "2999-01-01T00:00:00Z"}
        self.assertFalse(self.provider.authenticate())
        self.assertIn("Set up", self.provider.last_error)

    def test_mail_continues_past_one_failure_and_skips_saved_messages(self):
        self.login()

        def mail(subject):
            raw = f"Subject: {subject}\r\nDate: Thu, 24 Dec 2026 10:00:00 -0800\r\n\r\nHello".encode()
            return {"raw": base64.urlsafe_b64encode(raw).decode().rstrip("=")}

        self.routes["GET", GMAIL] = lambda request, query: reply(
            {"messages": [{"id": "c"}]} if query.get("pageToken")
            else {"messages": [{"id": "a"}, {"id": "b"}, {"id": "gone"}], "nextPageToken": "2"})
        self.routes["GET", f"{GMAIL}/a"] = mail("a/b: caf\u00e9")
        self.routes["GET", f"{GMAIL}/b"] = reply({}, 400)
        self.routes["GET", f"{GMAIL}/c"] = [reply({}, 503, Retry_After="7"), requests.ConnectionError(), mail("last")]
        with self.assertRaisesRegex(ExportError, "1 of 4 messages not saved"):
            self.export(DataType.EMAIL)
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [7, 4])
        saved = self.names("google", "email")
        self.assertEqual([name for name in saved if name.endswith("_c.eml")], ["2026-12-24_last_c.eml"])
        self.assertIn("not-saved.txt", saved)
        self.routes["GET", f"{GMAIL}/b"] = mail("fixed")
        self.sent.clear()
        self.export(DataType.EMAIL)
        self.assertNotIn(f"{GMAIL}/a?format=raw", [request.url for request in self.sent])
        self.assertEqual(len(self.names("google", "email")), 3)
        self.assertPrivate()

    def test_expired_sign_in_stops_the_export(self):
        self.login()
        self.routes["GET", GMAIL] = {"messages": [{"id": "a"}, {"id": "b"}]}
        self.routes["GET", f"{GMAIL}/a"] = lambda *_: reply({}, 401)
        with self.assertRaisesRegex(ExportError, "expired"):
            self.export(DataType.EMAIL)
        self.assertEqual(self.sent[-1].url.split("?")[0], f"{GMAIL}/a")

    def test_contacts_are_complete_vcards(self):
        self.login()
        self.routes["GET", "https://people.googleapis.com/v1/people/me/connections"] = {"connections": [{
            "names": [{"displayName": "Ana; Example", "familyName": "Example", "givenName": "Ana"}],
            "emailAddresses": [{"value": "ana@example.invalid"}], "phoneNumbers": [{"value": "+1 555 0100", "type": "mobile"}],
            "addresses": [{"streetAddress": "1 Main St\nUnit 2", "city": "San Diego", "type": "home"}],
            "biographies": [{"value": "long " * 40}],
        }, {"organizations": [{"name": "Only, Inc."}]}]}
        text = (self.export(DataType.CONTACTS) / "contacts.vcf").read_bytes().decode()
        self.assertTrue(all(len(line.encode()) <= 75 for line in text.split("\r\n")))
        self.assertIn("FN:Ana\\; Example\r\nN:Example;Ana;;;\r\n", text)
        self.assertIn("TEL;TYPE=CELL:+1 555 0100\r\n", text)
        self.assertIn("ADR;TYPE=HOME:;;1 Main St\\nUnit 2;San Diego;;;\r\n", text)
        self.assertIn("FN:Only\\, Inc.\r\n", text)

    def test_calendar_keeps_times_series_and_changes(self):
        self.login()
        self.routes["GET", f"{CALENDAR}/users/me/calendarList"] = {"items": [
            {"id": "me@example.invalid", "summary": "Home", "timeZone": "America/Los_Angeles"},
            {"id": "other", "summary": "home"},
        ]}

        def at(day, hour=9):
            return {"dateTime": f"2026-12-{day:02d}T{hour:02d}:00:00-08:00", "timeZone": "America/Los_Angeles"}

        self.routes["GET", f"{CALENDAR}/calendars/me@example.invalid/events"] = {"items": [
            {"id": "s", "iCalUID": "series", "summary": "Weekly", "start": at(3), "end": at(3, 10),
             "recurrence": ["RRULE:FREQ=WEEKLY;BYDAY=TH", "EXDATE;TZID=America/Los_Angeles:20270107T090000"],
             "description": "x" * 500},
            {"id": "s_1", "iCalUID": "series", "recurringEventId": "s", "summary": "Moved",
             "originalStartTime": at(10), "start": at(11), "end": at(11, 10)},
            {"id": "s_2", "status": "cancelled", "recurringEventId": "s", "originalStartTime": at(17)},
            {"id": "d", "summary": "Day", "start": {"date": "2026-12-25"}, "end": {"date": "2026-12-26"}},
        ]}
        self.routes["GET", f"{CALENDAR}/calendars/other/events"] = {"items": []}
        folder = self.export(DataType.CALENDAR)
        self.assertEqual(self.names("google", "calendar"), ["Home.ics", "home (2).ics"])
        calendar = icalendar.Calendar.from_ical((folder / "Home.ics").read_bytes())
        series, moved, day = calendar.walk("VEVENT")
        self.assertEqual(series.decoded("dtstart").isoformat(), "2026-12-03T09:00:00-08:00")
        self.assertEqual(series["dtstart"].params["TZID"], "America/Los_Angeles")
        self.assertEqual(series["rrule"]["BYDAY"], ["TH"])
        self.assertEqual(sorted(entry.dt.day for group in series["exdate"] for entry in group.dts), [7, 17])
        self.assertEqual(len(series.decoded("description")), 500)
        self.assertEqual(moved["uid"], series["uid"])
        self.assertEqual(moved.decoded("recurrence-id").day, 10)
        self.assertEqual(day.decoded("dtstart"), datetime.date(2026, 12, 25))
        self.assertEqual(len(calendar.walk("VTIMEZONE")), 1)

    def test_drive_keeps_folders_same_names_and_reports_the_rest(self):
        self.login()
        native = "application/vnd.google-apps."

        def entry(identifier, name, mime="text/plain", parent="root1", **more):
            return {"id": identifier, "name": name, "mimeType": mime, "parents": [parent], "ownedByMe": True,
                    "modifiedTime": "2026-12-01T10:00:00.000Z", **more}

        good = hashlib.md5(b"data").hexdigest()
        self.routes["GET", f"{DRIVE}/root"] = {"id": "root1"}
        self.routes["GET", DRIVE] = {"files": [
            entry("in", "Inner", native + "folder", "out"), entry("out", "Outer", native + "folder"),
            entry("1", "Notes", size="4", md5Checksum=good, parent="in"), entry("2", "notes", size="4", parent="in"),
            entry("3", "Plan", native + "document"), entry("4", "Form", native + "form"),
            entry("5", "broken", size="9"), entry("6", "../../etc/passwd", size="4", parent="x", ownedByMe=False),
            entry("7", "Huge", native + "spreadsheet", exportLinks={
                google._OFFICE + "spreadsheetml.sheet": "https://docs.google.com/export"}),
            entry("8", "locked", size="4", capabilities={"canDownload": False}),
        ]}
        for number in "1256":
            self.routes["GET", f"{DRIVE}/{number}"] = lambda *_: reply(b"data")
        self.routes["GET", f"{DRIVE}/3/export"] = lambda *_: reply(b"docx")
        self.routes["GET", f"{DRIVE}/7/export"] = lambda *_: reply(
            {"error": {"errors": [{"reason": "exportSizeLimitExceeded"}]}}, 403)
        self.routes["GET", "https://docs.google.com/export"] = lambda *_: reply(b"xlsx")
        with self.assertRaisesRegex(ExportError, "1 of 8 files not saved"):
            self.export(DataType.DRIVE)
        self.assertEqual(self.names("google", "drive"), [
            "Huge.xlsx", "Outer/Inner/Notes", "Outer/Inner/notes (2)", "Plan.docx", "Shared with me/_.._etc_passwd",
            "not-saved.txt",
        ])
        report = (self.folder / "google/drive/not-saved.txt").read_text()
        self.assertIn("SKIPPED\tForm", report)
        self.assertIn("SKIPPED\tlocked", report)
        self.assertIn("FAILED\tbroken", report)
        self.routes["GET", f"{DRIVE}/5"] = lambda *_: reply(b"nine char")
        self.sent.clear()
        self.export(DataType.DRIVE)
        self.assertEqual([request.url.split("?")[0] for request in self.sent[2:]], [f"{DRIVE}/5"])
        self.assertPrivate()

    def test_photos_use_the_picker(self):
        self.login()
        session = {"id": "p", "pickerUri": "https://photos.google.com/picker/p",
                   "pollingConfig": {"pollInterval": "3.5s", "timeoutIn": "600s"}}
        self.routes["POST", f"{PICKER}/sessions"] = session
        self.routes["GET", f"{PICKER}/sessions/p"] = [session, {**session, "mediaItemsSet": True}]
        self.routes["DELETE", f"{PICKER}/sessions/p"] = {}
        base = "https://lh3.googleusercontent.com/"
        self.routes["GET", f"{PICKER}/mediaItems"] = {"mediaItems": [
            {"id": "1", "type": "PHOTO", "mediaFile": {"baseUrl": base + "1", "filename": "IMG.JPG"}},
            {"id": "2", "type": "VIDEO", "mediaFile": {
                "baseUrl": base + "2", "filename": "IMG.JPG",
                "mediaFileMetadata": {"videoMetadata": {"processingStatus": "READY"}}}},
        ]}
        self.routes["GET", base + "1=d"] = lambda *_: reply(b"photo")
        self.routes["GET", base + "2=dv"] = lambda *_: reply(b"video")
        self.export(DataType.PHOTOS)
        self.browser.assert_called_with("https://photos.google.com/picker/p")
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [3.5, 3.5])
        self.assertEqual(len(self.names("google", "photos")), 2)
        self.assertEqual(self.sent[-1].method, "DELETE")
        self.assertIn("takeout.google.com", self.provider.notes[0])

    def test_access_token_never_leaves_google(self):
        self.login()
        with self.assertRaises(ExportError):
            self.provider._http.request("GET", "https://google.com.example.invalid/")
        self.assertNotIn("example.invalid/", self.sent[-1].url)
