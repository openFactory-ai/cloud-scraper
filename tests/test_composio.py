"""Offline contracts for the browser approval and Gmail export flows."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from data_scraper.providers.base import DataType
from data_scraper.providers.composio import ComposioError, ComposioGmailProvider

START = {"user_code": "USER-CODE", "device_code": "private", "interval": 2, "expires_in": 60}
GMAIL = {
    "connection_id": "mail1", "toolkit_slug": "gmail", "status": "ACTIVE",
    "alias": "Personal", "is_default": True,
}
MESSAGE = {
    "messageId": "1", "sender": "example@example.invalid", "messageText": "Hello 🌍",
    "messageTimestamp": "2026-10-12T07:34:00Z", "attachmentList": ["receipt.pdf"],
}


class ComposioTest(unittest.TestCase):
    def setUp(self):
        self.provider = ComposioGmailProvider()
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.browser = self.enterContext(patch("webbrowser.open", return_value=True))
        self.sleep = self.enterContext(patch("time.sleep"))
        self.api = self.enterContext(patch("requests.request"))
        self.api.return_value.status_code = 200

    def login(self, accounts=None):
        self.api.return_value.json.side_effect = [START, {"token": "fixture"}, accounts or [GMAIL]]
        self.assertTrue(self.provider.authenticate(), self.provider.last_error)

    def test_existing_default_and_paged_export(self):
        self.login([{**GMAIL, "connection_id": "mail2", "is_default": False}, GMAIL])
        self.assertEqual(self.provider.user_email, "Personal")
        self.api.return_value.json.side_effect = [
            {"messages": [MESSAGE], "next_page_token": "more"},
            {"messages": [{"messageId": "2"}], "next_page_token": None},
        ]
        progress = []
        result = self.provider.export_data([DataType.EMAIL], self.folder, progress.append)[DataType.EMAIL]
        self.assertEqual(json.loads(result.read_text()), [MESSAGE, {"messageId": "2"}])
        self.assertEqual(result.stat().st_mode & 0o777, 0o600)
        self.assertEqual([item.current for item in progress], [1, 2])
        calls = self.api.call_args_list
        self.assertTrue(all(not c.kwargs["allow_redirects"] for c in calls))
        self.assertTrue(all(not c.kwargs["headers"] for c in calls[:2]))
        self.assertEqual(calls[-1].kwargs["json"], {"connection_id": "mail1", "page_token": "more"})
        self.assertEqual(calls[-1].kwargs["headers"], {"Authorization": "Bearer fixture"})
        self.assertTrue(calls[-1].args[1].endswith("/api/proxy/integrations/composio/gmail/export"))
        self.provider.disconnect()
        self.assertIsNone(self.provider._token)
        with self.assertRaises(ComposioError):
            self.provider.export_data([DataType.EMAIL], self.folder)

    def test_new_connection_via_browser_and_polling(self):
        def response(status, body):
            from unittest.mock import Mock
            obj = Mock(status_code=status)
            obj.json.return_value = body
            return obj

        self.api.side_effect = [
            response(200, START),
            response(400, {"detail": {"error": "authorization_pending"}}),
            response(400, {"detail": {"error": "slow_down", "interval": 8}}),
            response(200, {"token": "fixture"}),
            response(200, [{**GMAIL, "toolkit_slug": "github"}]),
            response(200, {"connection_id": "mail1", "redirect_url": "https://connect.composio.dev/example"}),
            response(200, {**GMAIL, "status": "INITIATED"}),
            response(200, GMAIL),
        ]
        self.assertTrue(self.provider.authenticate(), self.provider.last_error)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [2, 2, 8, 5, 5])
        self.assertEqual([c.args[0] for c in self.browser.call_args_list], [
            "https://build.openfactory.tech/auth/device?user_code=USER-CODE",
            "https://connect.composio.dev/example",
        ])
        self.assertTrue(self.api.call_args_list[-1].args[1].endswith("/connections/mail1/status"))

    def test_dont_guess_account_or_keep_token_after_failed_connection(self):
        self.api.return_value.json.side_effect = [
            START, {"token": "fixture"},
            [{**GMAIL, "is_default": False, "connection_id": cid} for cid in ("a", "b")],
        ]
        self.assertFalse(self.provider.authenticate())
        self.assertIn("default", self.provider.last_error)
        self.assertIsNone(self.provider._token)

    def test_failed_or_repeated_page_never_publishes_partial_archive(self):
        self.login()
        first = {"messages": [MESSAGE], "next_page_token": "more"}
        for second in (first, {"error": "sensitive details"}, {"messages": [None]}):
            with self.subTest(second=second):
                self.api.return_value.json.side_effect = [first, second]
                with self.assertRaises(ComposioError) as caught:
                    self.provider.export_data([DataType.EMAIL], self.folder)
                self.assertNotIn("sensitive details", str(caught.exception))
                self.assertEqual(list(self.folder.iterdir()), [])
