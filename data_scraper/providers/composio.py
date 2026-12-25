"""Read Gmail through an explicitly approved OpenFactory connection."""

import hashlib
import json
import os
import time
import webbrowser
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests

import data_scraper.utils.files
import data_scraper.utils.http
from data_scraper.providers.base import BaseProvider, DataType, ExportError, ExportProgress, ProgressCallback

_SITE = "https://build.openfactory.tech"
_API = "/proxy/integrations/composio"


_PAGE_ATTEMPTS = 6
_RESUME_SECONDS = 24 * 3600


class ComposioError(ExportError):
    """Safe to display. Never include request bodies, tokens or remote errors."""


class ComposioUnavailable(ComposioError):
    """A failure that may pass, so the pages read so far are worth keeping."""

    def __init__(self, message: str, response=None):
        super().__init__(message)
        self.response = response


class ComposioGmailProvider(BaseProvider):
    name = "Gmail via Composio"
    icon_name = "mail-unread-symbolic"
    key = "composio"
    saves_sign_in = False
    supported_data_types = [DataType.EMAIL]

    def __init__(self):
        super().__init__()
        self._token = None
        self._connection_id = None

    def disconnect(self):
        self._token = self._connection_id = None
        super().disconnect()

    def hand_over(self):
        return self._authenticated and {"token": self._token, "connection": self._connection_id, "account": self._user_email}

    def take_over(self, sign_in):
        self._token, self._connection_id, self._user_email = sign_in["token"], sign_in["connection"], sign_in["account"]
        self._authenticated = True
        return True

    def _request(self, path, body=None):
        headers = {"Authorization": f"Bearer {self._token}"} if self._token else {}
        try:
            response = requests.request(
                "GET" if body is None else "POST", f"{_SITE}/api{path}",
                json=body, headers=headers, allow_redirects=False, timeout=(10, 60),
            )
            if path == "/device-auth/token" and response.status_code == 400:
                detail = response.json().get("detail", {})
                if isinstance(detail, dict) and detail.get("error") in ("authorization_pending", "slow_down"):
                    return detail
                raise ComposioError("Approval expired. Please reconnect.")
            if response.status_code in (401, 403):
                self.disconnect()
                raise ComposioError("Sign-in expired or access was denied. Please reconnect.")
            if response.status_code == 409:
                raise ComposioError("Check your Gmail connections in OpenFactory settings.")
            if not 200 <= response.status_code < 300:
                message = f"OpenFactory returned HTTP {response.status_code}. Please retry."
                if response.status_code in data_scraper.utils.http.RETRY_STATUS:
                    raise ComposioUnavailable(message, response)
                raise ComposioError(message)
            return response.json()
        except (requests.RequestException, ValueError):
            raise ComposioUnavailable("Could not reach OpenFactory. Check your connection and retry.") from None

    def _sign_in(self, progress):
        start = self._request("/device-auth/start", {"client_name": "Cloud Scraper"})
        code = start["user_code"]
        progress(f"Approve code {code} at build.openfactory.tech/auth/device")
        webbrowser.open(f"{_SITE}/auth/device?user_code={quote(code, safe='')}")
        interval = max(1, start["interval"])
        deadline = time.monotonic() + start["expires_in"]
        while time.monotonic() + interval < deadline:
            time.sleep(interval)
            result = self._request("/device-auth/token", {"device_code": start["device_code"]})
            if result.get("token"):
                self._token = result["token"]
                return
            if result.get("error") == "slow_down":
                interval = max(interval + 5, result.get("interval", 0))
            elif result.get("error") != "authorization_pending":
                break
        raise ComposioError("Sign-in timed out. Please reconnect.")

    def _gmail_account(self, progress):
        accounts = [
            c for c in self._request(f"{_API}/connections")
            if c["toolkit_slug"] == "gmail" and c["status"] == "ACTIVE"
        ]
        if accounts:
            default = next((c for c in accounts if c["is_default"]), None)
            if not default and len(accounts) > 1:
                raise ComposioError("Choose a default Gmail account in OpenFactory settings.")
            return default or accounts[0]

        progress("Approve Gmail access in your browser")
        link = self._request(f"{_API}/gmail/connect", {})
        url = urlsplit(link["redirect_url"])
        if url.scheme != "https" or not url.hostname or not webbrowser.open(link["redirect_url"]):
            raise ComposioError("Could not open the Gmail approval page. Check your default browser.")
        connection_id = quote(link["connection_id"], safe="")
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            time.sleep(5)
            account = self._request(f"{_API}/connections/{connection_id}/status")
            if account["connection_id"] != link["connection_id"] or account["toolkit_slug"] != "gmail":
                raise ComposioError("Gmail connection changed. Please reconnect.")
            if account["status"] == "ACTIVE":
                return account
            if account["status"] in {"FAILED", "EXPIRED", "REVOKED", "INACTIVE"}:
                break
        raise ComposioError("Gmail approval did not finish. Check OpenFactory settings and reconnect.")

    def authenticate(self, progress=lambda message: None) -> bool:
        self.disconnect()
        self.last_error = None
        if self.unattended:
            self.last_error = "Each export needs your approval in the browser."
            return False
        try:
            self._sign_in(progress)
            account = self._gmail_account(progress)
            self._connection_id = account["connection_id"]
            self._user_email = account["alias"]
            self._authenticated = True
            return True
        except ComposioError as exc:
            self.last_error = str(exc)
        except (KeyError, ValueError, TypeError, AttributeError, webbrowser.Error, OSError):
            self.last_error = "Could not complete sign-in. Please reconnect."
        self.disconnect()
        return False

    def _page(self, body: dict) -> dict:
        """Read one page, waiting out brief failures."""
        for attempt in range(_PAGE_ATTEMPTS):
            try:
                page = self._request(f"{_API}/gmail/export", body)
                break
            except ComposioUnavailable as exc:
                if attempt == _PAGE_ATTEMPTS - 1:
                    raise
                time.sleep(data_scraper.utils.http.retry_delay(attempt, exc.response))
        if not isinstance(page, dict) or not isinstance(page.get("messages"), list):
            raise ComposioError("Incomplete Gmail response. Please retry.")
        if not all(isinstance(message, dict) and message.get("messageId") for message in page["messages"]):
            raise ComposioError("Incomplete Gmail message. Please retry.")
        token = page.get("next_page_token")
        if token and not isinstance(token, str):
            raise ComposioError("Gmail pagination stalled. Please retry.")
        return page

    @staticmethod
    def _saved_state(state: Path, partial: Path) -> dict:
        """Return where an interrupted export stopped, or an empty start."""
        try:
            saved = json.loads(state.read_text())
            if (time.time() - state.stat().st_mtime < _RESUME_SECONDS and saved["token"]
                    and partial.stat().st_size >= saved["size"] > 0 and saved["count"] >= 0):
                return saved
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return {"token": None, "size": 0, "count": 0}

    def export_data(
        self, data_types: list[DataType], dest_dir: Path, progress_cb: ProgressCallback | None = None,
    ) -> dict[DataType, Path]:
        if DataType.EMAIL not in data_types:
            return {}
        if not self._authenticated:
            raise ComposioError("Connect your Gmail account first.")

        # An interrupted export stays in hidden private files and continues from
        # its last complete page. Only a finished archive gets a .json name.
        dest_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = hashlib.sha256(self._connection_id.encode()).hexdigest()[:16]
        partial, state = dest_dir / f".gmail-{key}.part", dest_dir / f".gmail-{key}.state"
        saved = self._saved_state(state, partial)
        body = {"connection_id": self._connection_id}
        page = None
        if saved["token"]:
            try:
                page = self._page({**body, "page_token": saved["token"]})
            except ComposioError:
                if not self._authenticated:
                    raise
                # Gmail may have dropped the old position. Start again only if
                # the service itself works, so an outage never costs the pages.
                page = self._page(body)
                saved = {"token": None, "size": 0, "count": 0}
        count, token, seen = saved["count"], saved["token"], {saved["token"]}
        try:
            with open(os.open(partial, os.O_RDWR | os.O_CREAT, 0o600), "r+b") as output:
                output.truncate(saved["size"])
                output.seek(0, os.SEEK_END)
                if not saved["size"]:
                    output.write(b"[")
                while True:
                    page = page or self._page({**body, "page_token": token} if token else body)
                    for message in page["messages"]:
                        output.write(b",\n" if count else b"\n")
                        output.write(json.dumps(message, ensure_ascii=False).encode("utf-8", "replace"))
                        count += 1
                    if progress_cb:
                        progress_cb(ExportProgress(DataType.EMAIL, count, 0, f"Read {count} Gmail messages"))
                    token, page = page.get("next_page_token"), None
                    if not token:
                        break
                    if token in seen:
                        raise ComposioError("Gmail pagination stalled. Please retry.")
                    seen.add(token)
                    output.flush()
                    data_scraper.utils.files.write(state, json.dumps(
                        {"token": token, "size": output.tell(), "count": count},
                    ).encode())
                output.write(b"\n]\n")
        except ComposioUnavailable as exc:
            raise ComposioUnavailable(f"{exc} {count} messages are kept. Export again to continue.") from None
        except ComposioError:
            if self._authenticated:
                partial.unlink(missing_ok=True)
                state.unlink(missing_ok=True)
            raise
        target = data_scraper.utils.files.unused(dest_dir / time.strftime("gmail-%Y-%m-%d.json"))
        partial.replace(target)
        state.unlink(missing_ok=True)
        return {DataType.EMAIL: target}
