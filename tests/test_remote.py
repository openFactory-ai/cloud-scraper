"""Contracts for exports on another computer. A script stands in for SSH and runs the real job in a temporary home."""

import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
import unittest.mock

import requests

import data_scraper.export
import data_scraper.providers.base
import data_scraper.remote
import data_scraper.utils.files
import data_scraper.utils.storage

DataType = data_scraper.providers.base.DataType
ExportError = data_scraper.providers.base.ExportError

# Runs in place of `python3 -I`: the job talks to a fake Apple that knows one sign-in.
_JOB = '''
import pathlib, runpy, sys
sys.path.insert(0, sys.argv[1])
import data_scraper.providers.icloud_photos as photos
import data_scraper.utils.storage as storage
class Fake(photos.ICloudPhotosProvider):
    def authenticate(self, progress=None):
        assert not storage.HAS_KEYRING
        self.last_error = "Refused."
        self._authenticated = storage.load_token(self.key) == {"cookies": "good"}
        return self._authenticated
    def _export_photos(self, folder, progress):
        progress(photos.ExportProgress(photos.DataType.PHOTOS, 1, 2, "Saved 1 of 2 photos"))
        gate = pathlib.Path.home() / "gate"
        while not gate.exists():
            __import__("time").sleep(0.02)
        if not (pathlib.Path.home() / "once").exists():
            (pathlib.Path.home() / "once").touch()
            raise photos.ExportError("1 photo not saved.")
        (folder / "photo").write_text("x")
        self.notes.append("a note")
photos.ICloudPhotosProvider = Fake
import data_scraper.export
data_scraper.export.run.__defaults__ = (1, 0)
sys.path.pop(0)
runpy.run_path(sys.argv[1] + "/data_scraper/remote_job.py", run_name="__main__")
'''
_SSH = '''#!/bin/sh
while [ "$1" != "--" ]; do shift; done
echo "$2" >> "$HOME/hosts"
test -e "$HOME/offline" && exit 255
exec sh -c "$(printf %s "$3" | sed 's|exec python3 -I .cache|exec "$PYTHON" "$HOME/job.py" "$HOME/.cache|; s|app/data_scraper/remote_job.py|app"|')"
'''


class RemoteTest(unittest.TestCase):
    def setUp(self):
        self.home = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.home / "job.py").write_text(_JOB)
        (self.home / "ssh").write_text(_SSH)
        (self.home / "ssh").chmod(0o700)
        self.enterContext(unittest.mock.patch.dict(os.environ, {
            "HOME": str(self.home), "PATH": f"{self.home}:{os.environ['PATH']}", "PYTHON": sys.executable,
            "PYTHONDONTWRITEBYTECODE": "1"}))
        self.enterContext(unittest.mock.patch.object(data_scraper.utils.storage, "HAS_KEYRING", False))
        self.enterContext(unittest.mock.patch.dict(data_scraper.utils.storage._session, clear=True))
        self.enterContext(unittest.mock.patch.object(data_scraper.remote, "_POLL_SECONDS", 0.05))
        self.addCleanup((self.home / "gate").touch)
        self.start = 'cd && exec "$PYTHON" "$HOME/job.py" "$HOME/.cache/cloud-scraper/app"'
        self.providers = {provider.name: provider for provider in data_scraper.export.providers()}
        self.photos = self.providers["iCloud Photos"], [DataType.PHOTOS]
        self.remote = data_scraper.remote.Remote.parse("server:exports/cloud")

    def sign_in(self, cookies="good"):
        data_scraper.utils.storage.store_token("icloud-photos", {"cookies": cookies})

    def test_export_continues_without_this_computer(self):
        self.assertIsNone(self.remote.status())
        self.sign_in()
        self.remote.start([self.photos])
        self.assertTrue(self.remote.status()["running"])
        with self.assertRaisesRegex(ExportError, "already running on server"):
            self.remote.start([self.photos])
        messages = []

        def progress(fraction, message):
            messages.append(message)
            if message.startswith("Saved"):
                self.assertEqual(fraction, 0.5)
                (self.home / "offline").touch()
            elif message.startswith("No contact"):
                (self.home / "offline").unlink()
                (self.home / "gate").touch()

        self.assertEqual(self.remote.follow(progress), {"saved": 1, "failures": [], "notes": ["a note"]})
        self.assertTrue((self.home / "exports/cloud/photo").exists())
        self.assertFalse(self.remote.status()["running"])
        self.assertEqual(set((self.home / "hosts").read_text().split()), {"server"})
        for path in (self.home / ".cache").rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o077, 0, path)
            if path.is_file() and path.suffix != ".py":
                self.assertNotIn(b"good", path.read_bytes(), path)

    def test_refused_sign_in_is_reported_at_once(self):
        self.sign_in("expired")
        with self.assertRaisesRegex(ExportError, "iCloud Photos did not accept your sign-in there. Refused."):
            self.remote.start([self.photos])
        self.assertIsNone(self.remote.status())

    def test_stopping(self):
        self.assertFalse(self.remote.stop())
        self.sign_in()
        self.remote.start([self.photos])
        self.assertRegex(self.remote.status()["started"], r"^\d{4}-\d\d-\d\d \d\d:\d\d")
        self.assertTrue(self.remote.stop())
        self.assertIn("Stopped before the end", self.remote.follow(lambda *_: None)["failures"][0])

    def test_background_of_this_computer(self):
        here = data_scraper.remote.Remote("", str(self.home / "here"))
        self.assertIsNone(here.status())
        self.sign_in()
        with unittest.mock.patch.object(data_scraper.remote, "_START", self.start):
            here.start([self.photos])
        (self.home / "gate").touch()
        self.assertEqual(here.follow(lambda *_: None)["failures"], [])
        self.assertTrue((self.home / "here/photo").exists())
        self.assertFalse((self.home / "hosts").exists())

    def test_an_export_that_dies_is_reported(self):
        self.sign_in()
        self.remote.start([self.photos])
        state = self.home / ".cache/cloud-scraper"
        os.kill(int((state / "lock").read_text()), 9)
        time.sleep(0.2)
        with self.assertRaisesRegex(ExportError, "export on server stopped"):
            self.remote.follow(lambda *_: None)

    def test_what_has_to_stay_on_this_computer(self):
        for name, kind in (("Google", DataType.PHOTOS), ("iPhone Messages", DataType.MESSAGES)):
            with self.assertRaisesRegex(ExportError, "needs you at this computer"):
                self.remote.start([(self.providers[name], [kind])])
        with self.assertRaisesRegex(ExportError, "Connect Apple again"):
            self.remote.start([(self.providers["Apple"], [DataType.EMAIL])])

    def test_addresses(self):
        for address in ("server", "-oProxyCommand=x:/y", ":/data", "server:", "a b:/data"):
            with self.assertRaises(ExportError):
                data_scraper.remote.Remote.parse(address)
        self.assertEqual(data_scraper.remote.Remote.parse("me@server.lan:/a b/c").folder, "/a b/c")

    def test_accounts_continue_without_asking(self):
        with unittest.mock.patch("webbrowser.open") as browser, \
                unittest.mock.patch("requests.adapters.HTTPAdapter.send", side_effect=requests.ConnectionError), \
                unittest.mock.patch("time.sleep"):
            for name in ("Google", "Microsoft", "Apple"):
                self.assertFalse(self.providers[name].take_over({"client_id": "00000000-0000-0000-0000-000000000000"}) and name)
        browser.assert_not_called()
        composio = self.providers["Gmail via Composio"]
        self.assertFalse(composio.hand_over())
        composio.take_over({"token": "t", "connection": "c", "account": "me"})
        self.assertTrue(composio.renew() and composio.is_authenticated)


class ExportTest(unittest.TestCase):
    def repeat(self, results, sign_in):
        provider = unittest.mock.Mock(notes=[], **{"export_data.side_effect": results, "hand_over.return_value": sign_in,
                                                   "renew.return_value": False})
        provider.name = "Test"
        with unittest.mock.patch("time.sleep") as sleep:
            result = data_scraper.export.run([(provider, [DataType.EMAIL])], "folder", lambda *_: None, attempts=4)
        return result["saved"], len(result["failures"]), sleep.call_count

    def test_incomplete_parts_are_repeated_while_signed_in(self):
        broken = ExportError("Could not reach the service.")
        self.assertEqual(self.repeat([broken, broken, {}], {"token": "x"}), (1, 0, 2))
        self.assertEqual(self.repeat([broken] * 4, {"token": "x"}), (0, 1, 3))
        self.assertEqual(self.repeat([broken], None), (0, 1, 0))

    def test_full_disk_is_named(self):
        with tempfile.TemporaryDirectory() as folder, unittest.mock.patch("shutil.disk_usage") as usage:
            usage.return_value = unittest.mock.Mock(free=10 ** 8, total=10 ** 12)
            provider = unittest.mock.Mock(notes=[], export_data=lambda types, target, progress:
                                          data_scraper.utils.files.write(pathlib.Path(target) / "a", b"x"))
            provider.name = "Test"
            result = data_scraper.export.run([(provider, [DataType.PHOTOS])], folder, lambda *_: None)
        self.assertEqual(result["saved"], 0)
        self.assertIn("The disk is full", result["failures"][0])


if __name__ == "__main__":
    unittest.main()
