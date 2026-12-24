"""Offline contracts for iCloud Mail, Contacts and Calendar."""

import base64
import imaplib
import re
import unittest
import unittest.mock

import icalendar

import data_scraper.providers.apple
import data_scraper.providers.base
import tests.fakes

DataType = data_scraper.providers.base.DataType
ExportError = data_scraper.providers.base.ExportError
apple = data_scraper.providers.apple
reply = tests.fakes.reply

CONTACTS, CALENDARS = "https://contacts.icloud.com", "https://caldav.icloud.com"
CARDS, EVENTS = "https://p42-contacts.icloud.com", "https://p42-caldav.icloud.com"


def multistatus(*responses):
    body = "".join(
        f"<response><href>{href}</href><propstat><prop>{prop}</prop><status>HTTP/1.1 200 OK</status></propstat></response>"
        for href, prop in responses)
    return lambda *_: reply((
        '<?xml version="1.0"?><multistatus xmlns="DAV:" xmlns:A="urn:ietf:params:xml:ns:carddav" '
        f'xmlns:C="urn:ietf:params:xml:ns:caldav">{body}</multistatus>').encode(), 207)


def event(uid):
    zone = ("BEGIN:VTIMEZONE\r\nTZID:America/Los_Angeles\r\nBEGIN:STANDARD\r\nDTSTART:19701101T020000\r\n"
            "TZOFFSETFROM:-0700\r\nTZOFFSETTO:-0800\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\n")
    return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + zone + f"BEGIN:VEVENT\r\nUID:{uid}\r\nDTSTAMP:20261224T000000Z\r\n"
            "DTSTART;TZID=America/Los_Angeles:20261224T090000\r\nSUMMARY:Tea &amp; cake\r\n"
            "BEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-PT5M\r\nEND:VALARM\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


class FakeMail:
    """The part of an IMAP server that the export uses."""

    users = ("me",)
    boxes = {b'"INBOX"': {b"1": b"Subject: One\r\n\r\nHi", b"2": b"Subject: =?utf-8?q?Caf=C3=A9?=\r\n\r\nHi"},
             b'"Work/M&APw-ll"': {b"1": b"Subject: a/b\r\n\r\nHi"}}
    fail_after = None
    fetched = 0
    logins = []

    def __init__(self, host, port, **options):
        assert (host, port) == ("imap.mail.me.com", 993) and options["ssl_context"].check_hostname

    def login(self, user, password):
        FakeMail.logins.append(user)
        if user not in self.users:
            raise imaplib.IMAP4.error("private details")

    def list(self):
        return "OK", [b'(\\Noselect) "/" "Work"'] + [b'(\\HasNoChildren) "/" ' + name for name in self.boxes]

    def select(self, name, readonly):
        assert readonly
        self.box = self.boxes[name.encode()]
        return "OK", [b"1"]

    def response(self, code):
        return code, [b"77"]

    def uid(self, command, *arguments):
        if command == "SEARCH":
            return "OK", [b" ".join(self.box)]
        FakeMail.fetched += 1
        if self.fail_after is not None and FakeMail.fetched > self.fail_after:
            raise imaplib.IMAP4.abort("closed")
        return "OK", [(b"1 (BODY[] {9}", self.box[arguments[0]]), b")"]

    def shutdown(self):
        pass

    logout = shutdown


class AppleTest(tests.fakes.OfflineTest):
    def setUp(self):
        super().setUp()
        FakeMail.logins, FakeMail.fetched, FakeMail.fail_after = [], 0, None
        self.enterContext(unittest.mock.patch("imaplib.IMAP4_SSL", FakeMail))
        self.provider = apple.AppleProvider()
        for host in (CONTACTS, CALENDARS):
            self.routes["PROPFIND", f"{host}/"] = multistatus(
                ("/", "<current-user-principal><href>/123/principal/</href></current-user-principal>"))
        self.routes["PROPFIND", f"{CONTACTS}/123/principal/"] = multistatus(
            ("/123/principal/", f"<A:addressbook-home-set><href>{CARDS}:443/123/carddavhome/</href></A:addressbook-home-set>"))
        self.routes["PROPFIND", f"{CALENDARS}/123/principal/"] = multistatus(
            ("/123/principal/", f"<C:calendar-home-set><href>{EVENTS}:443/123/calendars/</href></C:calendar-home-set>"))

    def login(self, apple_id="me@icloud.com"):
        self.assertTrue(self.provider.set_credentials(apple_id, "app-password"), self.provider.last_error)

    def export(self, kind):
        return self.provider.export_data([kind], self.folder)[kind]

    def test_sign_in_uses_the_app_password_and_restores_it(self):
        self.login()
        expected = "Basic " + base64.b64encode(b"me@icloud.com:app-password").decode()
        self.assertEqual(self.sent[0].headers["Authorization"], expected)
        self.assertTrue(self.provider.has_saved_sign_in)
        again = apple.AppleProvider()
        self.assertTrue(again.authenticate())
        again.disconnect()
        self.assertEqual(self.keyring, {})

    def test_refused_password_is_reported_and_forgotten(self):
        self.routes["PROPFIND", f"{CALENDARS}/"] = lambda *_: reply(b"", 401)
        self.assertFalse(self.provider.set_credentials("me@icloud.com", "wrong"))
        self.assertIn("app-specific password", self.provider.last_error)
        self.assertEqual(self.keyring, {})
        with self.assertRaises(ExportError):
            self.export(DataType.CONTACTS)

    def test_password_is_not_sent_to_other_hosts(self):
        for target in ("https://example.invalid/", "http://caldav.icloud.com/", "https://icloud.com.example.invalid/"):
            self.routes["PROPFIND", f"{CALENDARS}/"] = lambda *_, target=target: reply(status=302, Location=target)
            self.sent.clear()
            self.assertFalse(self.provider.set_credentials("me@icloud.com", "app-password"))
            self.assertEqual(len(self.sent), 1)

    def test_contacts_are_vcards_in_batches(self):
        self.login()
        home = f"{CARDS}:443/123/carddavhome/"
        self.routes["PROPFIND", home] = multistatus(
            ("/123/carddavhome/", "<resourcetype><collection/></resourcetype>"),
            ("/123/carddavhome/card/", "<resourcetype><collection/><A:addressbook/></resourcetype>"))
        card = f"{CARDS}:443/123/carddavhome/card/"
        self.routes["PROPFIND", card] = multistatus(
            ("/123/carddavhome/card/", "<resourcetype><collection/></resourcetype><getetag>c</getetag>"),
            *((f"/card/{number}.vcf", "<getetag>e</getetag><resourcetype/>") for number in range(120)))

        def report(request, query):
            hrefs = re.findall(r"<d:href>([^<]+)</d:href>", request.body.decode())
            return multistatus(*((href, "<A:address-data>BEGIN:VCARD\nVERSION:3.0\nFN:A &amp; B\nEND:VCARD\n</A:address-data>")
                                 for href in hrefs if href != "/card/7.vcf"))()

        self.routes["REPORT", card] = report
        with self.assertRaisesRegex(ExportError, "1 of 119 contacts"):
            self.export(DataType.CONTACTS)
        text = (self.folder / "apple/contacts/contacts.vcf").read_bytes()
        self.assertTrue(text.startswith(b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:A & B\r\nEND:VCARD\r\n"))
        self.assertEqual(text.count(b"BEGIN:VCARD"), 119)
        self.assertEqual(sum(request.method == "REPORT" for request in self.sent), 3)
        self.assertPrivate()

    def test_each_calendar_becomes_a_valid_file_with_its_events(self):
        self.login()
        kind = "<resourcetype><collection/><C:calendar/></resourcetype>"
        self.routes["PROPFIND", f"{EVENTS}:443/123/calendars/"] = multistatus(
            ("/123/calendars/a/", kind + "<displayname>Home</displayname>"),
            ("/123/calendars/b/", kind + "<displayname>Home</displayname>"),
            ("/123/calendars/inbox/", "<resourcetype><collection/></resourcetype>"))
        for name, uids in (("a", ("1", "2")), ("b", ())):
            url = f"{EVENTS}:443/123/calendars/{name}/"
            self.routes["PROPFIND", url] = multistatus(
                *((f"/{uid}.ics", "<getetag>e</getetag><resourcetype/>") for uid in uids))
            self.routes["REPORT", url] = multistatus(
                *((f"/{uid}.ics", f"<C:calendar-data>{event(uid)}</C:calendar-data>") for uid in uids))
        folder = self.export(DataType.CALENDAR)
        self.assertEqual(self.names("apple", "calendar"), ["Home (2).ics", "Home.ics"])
        calendar = icalendar.Calendar.from_ical((folder / "Home.ics").read_bytes())
        first, second = calendar.walk("VEVENT")
        self.assertEqual((first["uid"], second["uid"], first["summary"]), ("1", "2", "Tea & cake"))
        self.assertEqual(first.decoded("dtstart").utcoffset().total_seconds(), -8 * 3600)
        self.assertEqual((len(calendar.walk("VTIMEZONE")), len(calendar.walk("VALARM"))), (1, 2))

    def test_brief_outage_is_retried(self):
        answer = self.routes["PROPFIND", f"{CALENDARS}/"]
        self.routes["PROPFIND", f"{CALENDARS}/"] = [lambda *_: reply(b"", 503), answer]
        self.login()

    def test_mail_keeps_folders_and_continues_after_a_dropped_connection(self):
        self.login()
        FakeMail.fail_after = 1
        with self.assertRaisesRegex(ExportError, "closed the connection"):
            self.export(DataType.EMAIL)
        self.assertEqual(self.names("apple", "email"), ["INBOX/One_77-1.eml"])
        FakeMail.fetched, FakeMail.fail_after = 0, None
        self.export(DataType.EMAIL)
        self.assertEqual(FakeMail.fetched, 2)
        self.assertEqual(self.names("apple", "email"), [
            "INBOX/Caf\u00e9_77-2.eml", "INBOX/One_77-1.eml", "Work/M\u00fcll/a_b_77-1.eml"])
        self.assertPrivate()

    def test_mail_sign_in_names(self):
        self.login("me@example.invalid")
        with self.assertRaisesRegex(ExportError, "iCloud Mail address") as caught:
            self.export(DataType.EMAIL)
        self.assertNotIn("private details", str(caught.exception))
        self.assertTrue(self.provider.set_credentials("me@example.invalid", "app-password", "me@icloud.com"))
        self.export(DataType.EMAIL)
        self.assertEqual(FakeMail.logins, ["me@example.invalid", "me"])
