"""An offline stand-in for the network, below the real request handling."""

import io
import json
import pathlib
import tempfile
import unittest
import unittest.mock
import urllib.parse

import requests


def reply(body=b"", status=200, **headers):
    response = requests.Response()
    response.status_code = status
    response.raw = io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
    response.headers.update({key.replace("_", "-"): value for key, value in headers.items()})
    return response


class OfflineTest(unittest.TestCase):
    """Routes maps (method, URL without query) to replies, lists of replies or functions."""

    def setUp(self):
        self.folder = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sleep = self.enterContext(unittest.mock.patch("time.sleep"))
        self.browser = self.enterContext(unittest.mock.patch("webbrowser.open", return_value=True))
        self.routes = {}
        self.sent = []
        self.keyring = {}
        storage = "data_scraper.utils.storage."
        self.enterContext(unittest.mock.patch(storage + "load_token", self.keyring.get))
        self.enterContext(unittest.mock.patch(storage + "store_token", self.keyring.__setitem__))
        self.enterContext(unittest.mock.patch(storage + "delete_token", lambda name: self.keyring.pop(name, None)))
        self.enterContext(unittest.mock.patch("requests.adapters.HTTPAdapter.send", self._send))

    def _send(self, request, **options):
        self.sent.append(request)
        url, _, query = request.url.partition("?")
        answer = self.routes.get((request.method, urllib.parse.unquote(url)))
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if callable(answer):
            answer = answer(request, dict(urllib.parse.parse_qsl(query)))
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            answer = reply({}, 404)
        elif not isinstance(answer, requests.Response):
            answer = reply(answer)
        elif answer.raw.closed or answer._content_consumed:
            raise AssertionError(f"The fake reply for {request.url} was used twice")
        answer.url, answer.request = request.url, request
        return answer

    def names(self, *parts):
        root = self.folder.joinpath(*parts)
        return sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())

    def assertPrivate(self):
        for path in self.folder.rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o077, 0, path)
