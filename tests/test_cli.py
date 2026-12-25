"""Contracts for the command line. No account, keyring, browser or window is used."""

import contextlib
import io
import json
import pathlib
import re
import tempfile
import unittest
import unittest.mock

import data_scraper
import data_scraper.cli
import data_scraper.export
import data_scraper.providers.base
import data_scraper.remote
import data_scraper.utils.storage

DataType = data_scraper.providers.base.DataType
storage = data_scraper.utils.storage


class CliTest(unittest.TestCase):
    def setUp(self):
        self.folder = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(unittest.mock.patch.object(storage, "HAS_KEYRING", False))
        self.enterContext(unittest.mock.patch.dict(storage._session, clear=True))
        self.browser = self.enterContext(unittest.mock.patch("webbrowser.open"))
        self.enterContext(unittest.mock.patch("requests.adapters.HTTPAdapter.send", side_effect=AssertionError))
        self.terminal = self.enterContext(unittest.mock.patch("sys.stdin"))
        self.terminal.isatty.return_value = False
        self.connected = self.enterContext(unittest.mock.patch.object(data_scraper.cli, "_connect"))
        self.exported = self.enterContext(unittest.mock.patch.object(
            data_scraper.export, "run", return_value={"saved": 1, "failures": [], "notes": []}))

    def run_cli(self, *arguments):
        """Return the exit code, standard output and standard error."""
        with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()) as errors:
            try:
                code = data_scraper.cli.main(list(arguments))
            except SystemExit as exc:
                code = exc.code
        return code, output.getvalue(), errors.getvalue()

    def plan(self):
        plan, folder, _ = self.exported.call_args[0]
        return {provider.key: [kind.value for kind in kinds] for provider, kinds in plan}, folder

    def test_versions_agree(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        for name, pattern in (("pyproject.toml", r'^version = "(.+)"'), ("PKGBUILD", r"^pkgver=(.+)"),
                              ("cloud-scraper.spec", r"^Version: +(.+)"), ("debian/changelog", r"^cloud-scraper \((.+)\)")):
            self.assertEqual(re.search(pattern, (root / name).read_text(), re.M)[1], data_scraper.VERSION, name)
        self.assertEqual(self.run_cli("--version")[1], f"cloud-scraper {data_scraper.VERSION}\n")

    def test_accounts(self):
        storage.store_token("google", {"token": "secret"})
        code, output, _ = self.run_cli("accounts", "--json")
        rows = {row["account"]: row for row in json.loads(output)}
        self.assertEqual((code, list(rows)), (0, ["composio", "google", "microsoft", "icloud-photos", "apple", "iphone"]))
        self.assertEqual([key for key, row in rows.items() if row["connected"]], ["google"])
        text = self.run_cli("accounts")[1]
        self.assertIn("asks at every export", text)
        self.assertNotIn("secret", output + text)

    def test_export_picks_accounts_and_types(self):
        for number, (arguments, expected) in enumerate((
                (["microsoft"], {"microsoft": ["email", "contacts", "calendar", "drive"]}),
                (["google"], {"google": ["email", "contacts", "calendar", "drive"]}),
                (["google:email", "apple:calendar", "google:photos,email"],
                 {"google": ["email", "photos"], "apple": ["calendar"]}),
                (["iphone"], {"iphone": ["messages"]}))):
            target = self.folder / str(number)
            self.assertEqual(self.run_cli("export", *arguments, "--to", str(target))[0], 0)
            self.assertEqual(self.plan(), (expected, target))
            self.assertEqual(target.stat().st_mode & 0o777, 0o700)
        self.assertIn("Run `cloud-scraper connect ACCOUNT`", self.run_cli("export", "--to", str(self.folder))[2])
        storage.store_token("icloud-photos", {"cookies": []})
        self.run_cli("export", "--to", str(self.folder))
        self.assertEqual(self.plan()[0], {"icloud-photos": ["photos"]})

    def test_mistakes_are_named_before_anything_starts(self):
        for arguments, problem in (
                (["export", "yahoo"], "no account called yahoo. Choose from: composio, google"),
                (["export", "apple:drive"], "apple has no drive. Choose from: email, contacts, calendar"),
                (["export", "apple", "--to", "/x", "--remote", "a:/b"], "either --to or --remote"),
                (["export", "apple", "--remote", "server"], "HOST:FOLDER"),
                (["export", "iphone", "--remote", "a:/b"], "Leave it out to export on a."),
                (["export", "iphone", "--background"], "Leave it out to export in the background."),
                (["connect", "iphone"], "asks at every export"),
                (["connect", "apple", "--client", "x"], "needs no --client"),
                (["connect", "microsoft", "--client", "x"], "not an application (client) ID"),
                (["disconnect", "apple"], "not connected"),
                (["status", "--remote=-oProxyCommand=x"], "HOST:FOLDER")):
            with self.subTest(arguments):
                code, _, errors = self.run_cli(*arguments)
                self.assertEqual(code, 1)
                self.assertIn(problem, errors)
        self.connected.assert_not_called()
        self.exported.assert_not_called()

    def test_failures_set_the_exit_code(self):
        self.exported.return_value = {"saved": 1, "failures": ["Apple (email): \x1b[2J no"], "notes": ["a note"]}
        code, output, errors = self.run_cli("export", "apple", "--to", str(self.folder))
        self.assertEqual((code, output), (1, ""))
        self.assertIn("Saved 1 of 2 data types", errors)
        self.assertIn("a note", errors)
        self.assertNotIn("\x1b", errors)

    def test_remote_option_counts_before_the_command_too(self):
        with unittest.mock.patch.object(data_scraper.remote.Remote, "start") as start:
            for arguments in (["--remote", "a:/b", "export"], ["export", "--remote", "a:/b"]):
                self.assertEqual(self.run_cli(*arguments, "apple", "--background")[0], 0)
        self.assertEqual(start.call_count, 2)
        self.exported.assert_not_called()

    def test_status(self):
        running = {"folder": "/data", "fraction": 0.42, "message": "Saved 42 of 100 photos", "running": True}
        done = {**running, "running": False, "result": {"saved": 1, "failures": [], "notes": []}}
        failed = {**done, "result": {"saved": 0, "failures": ["x"], "notes": []}}
        for status, code, text in ((None, 1, "No export has run on server"), (running, 0, "42% done"), (done, 0, "Saved 1 of 1"),
                                   ({**running, "started": "2026-12-24 19:40 PST"}, 0, "since 2026-12-24 19:40 PST, 42%"),
                                   (failed, 1, "Saved 0 of 1"), ({**running, "running": False}, 1, "stopped before the end")):
            with unittest.mock.patch.object(data_scraper.remote.Remote, "status", return_value=status):
                result = self.run_cli("status", "--remote", "server")
                self.assertEqual(result[0], code)
                self.assertIn(text, result[2])
                result = self.run_cli("status", "--remote", "server:/data", "--json")
                self.assertEqual((result[0], json.loads(result[1])), (code, status))

    def test_leaving_the_progress_does_not_stop_the_export(self):
        with unittest.mock.patch.object(data_scraper.remote.Remote, "status", return_value={"folder": "/data", "running": True}), \
                unittest.mock.patch.object(data_scraper.remote.Remote, "follow", side_effect=KeyboardInterrupt):
            code, _, errors = self.run_cli("status", "--remote", "server", "--follow")
        self.assertEqual(code, 130)
        self.assertIn("The export continues", errors)
        self.assertIn("cloud-scraper stop --remote server", errors)

    def test_window_without_a_desktop(self):
        with unittest.mock.patch.object(data_scraper.cli, "HAS_DESKTOP", False):
            code, _, errors = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("The window needs a desktop", errors)


class ConnectTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(unittest.mock.patch.object(storage, "HAS_KEYRING", False))
        self.enterContext(unittest.mock.patch.dict(storage._session, clear=True))
        self.browser = self.enterContext(unittest.mock.patch("webbrowser.open"))
        self.terminal = self.enterContext(unittest.mock.patch("sys.stdin"))
        self.providers = {provider.key: provider for provider in data_scraper.export.providers()}
        self.errors = self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def refuse(self, key, text):
        with self.assertRaisesRegex(data_scraper.providers.base.ExportError, text):
            data_scraper.cli._connect(self.providers[key])

    def test_without_a_terminal_nobody_is_asked(self):
        self.terminal.isatty.return_value = False
        with unittest.mock.patch("getpass.getpass") as password, unittest.mock.patch("builtins.input") as question:
            self.refuse("composio", "needs your approval in the browser")
            self.refuse("apple", "cloud-scraper connect apple")
            self.refuse("icloud-photos", "cloud-scraper connect icloud-photos")
        for asked in (password, question, self.browser):
            asked.assert_not_called()

    def test_setup_is_explained(self):
        with unittest.mock.patch.object(type(self.providers["google"]), "needs_setup", True):
            self.refuse("google", "connect google --client FILE")

    def test_apple_password_is_asked_and_not_shown(self):
        self.terminal.isatty.return_value = True
        apple = self.providers["apple"]
        with unittest.mock.patch("getpass.getpass", return_value=" secret "), \
                unittest.mock.patch("builtins.input", side_effect=["me@example.com", ""]), \
                unittest.mock.patch.object(apple, "_principal"):
            data_scraper.cli._connect(apple)
        self.assertEqual(storage.load_token("apple"), {"apple_id": "me@example.com", "password": "secret", "mail_address": None})
        self.assertIn("Apple: connected as me@example.com", self.errors.getvalue())
        self.assertNotIn("secret", self.errors.getvalue())

    def test_icloud_page_needs_a_desktop(self):
        self.terminal.isatty.return_value = True
        with unittest.mock.patch.object(data_scraper.cli, "HAS_DESKTOP", False):
            self.refuse("icloud-photos", "needs a desktop")


if __name__ == "__main__":
    unittest.main()
