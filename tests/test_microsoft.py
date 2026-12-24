"""Offline contracts for the direct Microsoft exports."""

import datetime
import unittest
import unittest.mock
import zoneinfo

import icalendar

import data_scraper.providers.base
import data_scraper.providers.microsoft
import tests.fakes

DataType = data_scraper.providers.base.DataType
ExportError = data_scraper.providers.base.ExportError
microsoft = data_scraper.providers.microsoft
reply = tests.fakes.reply

ME = "https://graph.microsoft.com/v1.0/me"
CLIENT_ID = "00000000-0000-4000-8000-000000000000"


@unittest.skipIf(microsoft.msal is None, "Microsoft sign-in library not installed")
class MicrosoftTest(tests.fakes.OfflineTest):
    def setUp(self):
        super().setUp()
        self.enterContext(unittest.mock.patch.object(microsoft, "USER_CONFIG", self.home / "config" / "ms.json"))
        self.enterContext(unittest.mock.patch.object(microsoft, "SYSTEM_CONFIG", self.home / "none.json"))
        self.app = self.enterContext(unittest.mock.patch("msal.PublicClientApplication")).return_value
        self.app.client_id = CLIENT_ID
        self.app.get_accounts.return_value = []
        self.routes["GET", ME] = {"userPrincipalName": "me@example.invalid"}
        self.provider = microsoft.MicrosoftProvider()

    def login(self):
        self.provider.save_client(f" {CLIENT_ID} ")

        def signed_in(scopes, **options):
            self.app.get_accounts.return_value = [{}]
            self.app.acquire_token_silent.return_value = {"access_token": "fixture"}
            return {"access_token": "fixture"}

        self.app.acquire_token_interactive.side_effect = signed_in
        shown = []
        self.assertTrue(self.provider.authenticate(shown.append), self.provider.last_error)
        self.assertIn("browser", shown[0])

    def export(self, kind):
        return self.provider.export_data([kind], self.folder)[kind]

    def test_setup_and_silent_renewal(self):
        self.assertTrue(self.provider.needs_setup)
        self.assertFalse(self.provider.authenticate())
        with self.assertRaises(ExportError):
            self.provider.save_client("not an id")
        self.login()
        self.assertEqual(self.provider.user_email, "me@example.invalid")
        self.app.acquire_token_silent.return_value = {"access_token": "renewed"}
        self.routes["GET", f"{ME}/messages"] = {"value": []}
        self.export(DataType.EMAIL)
        self.assertEqual(self.sent[-1].headers["Authorization"], "Bearer renewed")

    def test_unfinished_browser_sign_in_is_reported(self):
        self.provider.save_client(CLIENT_ID)
        for outcome in (microsoft.msal.BrowserInteractionTimeoutError("late"), [{"error": "access_denied"}]):
            self.app.acquire_token_interactive.side_effect = outcome
            self.assertFalse(self.provider.authenticate())
            self.assertIn("cancelled", self.provider.last_error)

    def test_expired_sign_in_never_looks_complete(self):
        self.login()
        self.routes["GET", f"{ME}/messages"] = {"value": [
            {"id": str(number), "subject": "s", "receivedDateTime": "2026-12-24T10:00:00Z"} for number in range(50)]}
        for number in range(50):
            self.routes["GET", f"{ME}/messages/{number}/$value"] = (
                lambda *_, status=200 if number < 10 else 401: reply(b"mail", status))
        with self.assertRaisesRegex(ExportError, "expired"):
            self.export(DataType.EMAIL)
        self.assertEqual(len(self.names("microsoft", "email")), 10)
        for number in range(10, 50):
            self.routes["GET", f"{ME}/messages/{number}/$value"] = lambda *_: reply(b"mail")
        self.sent.clear()
        self.export(DataType.EMAIL)
        self.assertEqual(len(self.sent), 41)
        self.assertEqual(len(self.names("microsoft", "email")), 50)
        self.assertPrivate()

    def test_an_outage_stops_early(self):
        self.login()
        self.routes["GET", f"{ME}/messages"] = {"value": [{"id": str(number)} for number in range(50)]}
        for number in range(50):
            self.routes["GET", f"{ME}/messages/{number}/$value"] = lambda *_: reply(b"", 503)
        self.sent.clear()
        with self.assertRaisesRegex(ExportError, "not responding"):
            self.export(DataType.EMAIL)
        self.assertEqual(len(self.sent), 1 + 5 * 5)

    def test_contacts_have_phones_and_every_folder(self):
        self.login()
        self.routes["GET", f"{ME}/contacts"] = {"value": [
            {"id": "1", "displayName": "Ana", "mobilePhone": "1", "businessPhones": ["2", "3"], "homePhones": ["4"],
             "homeAddress": {"street": "1 Main St", "city": "San Diego"}, "birthday": "1990-05-06T11:59:00Z"}]}
        self.routes["GET", f"{ME}/contactFolders"] = {"value": [{"id": "f"}]}
        self.routes["GET", f"{ME}/contactFolders/f/contacts"] = {"value": [{"id": "2", "displayName": "Ben"}]}
        self.routes["GET", f"{ME}/contactFolders/f/childFolders"] = {"value": []}
        text = (self.export(DataType.CONTACTS) / "contacts.vcf").read_bytes().decode()
        self.assertEqual(text.count("BEGIN:VCARD"), 2)
        for line in ("TEL;TYPE=CELL:1", "TEL;TYPE=WORK:2", "TEL;TYPE=WORK:3", "TEL;TYPE=HOME:4", "BDAY:1990-05-06",
                     "ADR;TYPE=HOME:;;1 Main St;San Diego;;;"):
            self.assertIn(line + "\r\n", text)

    def test_calendar_series_keep_local_time_and_changes(self):
        self.login()

        def at(value):
            return {"dateTime": value + ".0000000", "timeZone": "UTC"}

        zone = "Pacific Standard Time"
        series = {
            "id": "m", "iCalUId": "series", "type": "seriesMaster", "subject": "Weekly", "originalStartTimeZone": zone,
            "start": at("2026-10-01T16:00:00"), "end": at("2026-10-01T17:00:00"),
            "recurrence": {"pattern": {"type": "weekly", "interval": 1, "daysOfWeek": ["thursday"]},
                           "range": {"type": "endDate", "endDate": "2026-12-31"}},
        }
        self.routes["GET", f"{ME}/calendars"] = {"value": [{"id": "c", "name": "Work"}]}
        self.routes["GET", f"{ME}/calendars/c/events"] = {"value": [
            series,
            {"id": "d", "subject": "Day", "isAllDay": True, "start": at("2026-12-25T00:00:00"), "end": at("2026-12-26T00:00:00")},
            {"id": "bad", "subject": "Broken"},
        ]}
        self.routes["GET", f"{ME}/events/m"] = {
            "cancelledOccurrences": ["OID.m.2026-11-26"],
            "exceptionOccurrences": [{
                "id": "x", "occurrenceId": "OID.m.2026-12-03", "subject": "Moved", "originalStartTimeZone": zone,
                "start": at("2026-12-04T17:00:00"), "end": at("2026-12-04T18:00:00")}],
        }
        with self.assertRaisesRegex(ExportError, "1 of 3 calendar entries"):
            self.export(DataType.CALENDAR)
        calendar = icalendar.Calendar.from_ical((self.folder / "microsoft/calendar/Work.ics").read_bytes())
        master, moved, day = calendar.walk("VEVENT")
        self.assertEqual(master.decoded("dtstart").isoformat(), "2026-10-01T09:00:00-07:00")
        self.assertEqual(master["rrule"]["UNTIL"], [datetime.datetime(2027, 1, 1, 7, 59, 59, tzinfo=datetime.timezone.utc)])
        self.assertEqual(master["exdate"].dts[0].dt.isoformat(), "2026-11-26T09:00:00-08:00")
        self.assertEqual(moved["uid"], master["uid"])
        self.assertEqual(moved.decoded("recurrence-id").isoformat(), "2026-12-03T09:00:00-08:00")
        self.assertEqual(day.decoded("dtstart"), datetime.date(2026, 12, 25))

    def test_recurrence_rules(self):
        zone = zoneinfo.ZoneInfo("America/Los_Angeles")
        start = datetime.datetime(2026, 1, 1, 9, tzinfo=zone)
        endless = {"type": "noEnd"}
        for pattern, limits, day, expected in (
            ({"type": "daily", "interval": 2}, {"type": "numbered", "numberOfOccurrences": 5}, start,
             "FREQ=DAILY;INTERVAL=2;COUNT=5"),
            ({"type": "relativeMonthly", "interval": 1, "daysOfWeek": ["monday"], "index": "last"}, endless, start,
             "FREQ=MONTHLY;INTERVAL=1;BYDAY=MO;BYSETPOS=-1"),
            ({"type": "absoluteMonthly", "interval": 1, "dayOfMonth": 31}, endless, start,
             "FREQ=MONTHLY;INTERVAL=1;BYMONTHDAY=28,29,30,31;BYSETPOS=-1"),
            ({"type": "absoluteYearly", "interval": 1, "dayOfMonth": 4, "month": 7},
             {"type": "endDate", "endDate": "2030-07-04"}, start.date(),
             "FREQ=YEARLY;INTERVAL=1;BYMONTH=7;BYMONTHDAY=4;UNTIL=20300704"),
        ):
            with self.subTest(expected):
                rule = microsoft.recurrence_rule({"pattern": pattern, "range": limits}, day, zone)
                self.assertEqual(rule, "RRULE:" + expected)
                icalendar.vRecur.from_ical(expected)

    def test_onedrive_reads_every_folder(self):
        self.login()
        when = {"lastModifiedDateTime": "2026-12-01T10:00:00Z"}
        self.routes["GET", f"{ME}/drive/root/children"] = {"value": [
            {"id": "f", "name": "Docs", "folder": {}, **when}, {"id": "1", "name": "a.txt", "file": {}, "size": 4, **when},
            {"id": "n", "name": "Notebook", "package": {"type": "oneNote"}, **when}]}
        self.routes["GET", f"{ME}/drive/items/f/children"] = {"value": [
            {"id": "2", "name": "a.txt", "file": {}, "size": 4, **when}]}
        self.routes["GET", f"{ME}/drive/items/1/content"] = lambda *_: reply(b"data")
        self.routes["GET", f"{ME}/drive/items/2/content"] = lambda *_: reply(
            status=302, Location="https://files.example.invalid/2")
        self.routes["GET", "https://files.example.invalid/2"] = lambda *_: reply(b"data")
        self.export(DataType.DRIVE)
        self.assertEqual(self.names("microsoft", "onedrive"), ["Docs/a.txt", "a.txt", "not-saved.txt"])
        self.assertIn("1 files can't be exported", self.provider.notes[0])
        storage = next(request for request in self.sent if "example.invalid" in request.url)
        self.assertNotIn("Authorization", storage.headers)
