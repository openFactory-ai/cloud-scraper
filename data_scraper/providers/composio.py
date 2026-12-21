"""Read Gmail through an explicitly approved OpenFactory connection."""

import json
import tempfile
import time
import webbrowser
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests

from data_scraper.providers.base import BaseProvider, DataType, ExportProgress, ProgressCallback

_SITE = "https://build.openfactory.tech"
_API = "/proxy/integrations/composio"


class ComposioError(Exception):
    """Safe to display. Never include request bodies, tokens or remote errors."""


class ComposioGmailProvider(BaseProvider):
    name = "Gmail via Composio"
    icon_name = "mail-unread-symbolic"
    supported_data_types = [DataType.EMAIL]

    def __init__(self):
        super().__init__()
        self._token = None
        self._connection_id = None

    def disconnect(self):
        self._token = self._connection_id = None
        super().disconnect()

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
                raise ComposioError(f"OpenFactory returned HTTP {response.status_code}. Please retry.")
            return response.json()
        except (requests.RequestException, ValueError):
            raise ComposioError("Could not reach OpenFactory. Check your connection and retry.") from None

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

    def export_data(
        self, data_types: list[DataType], dest_dir: Path, progress_cb: ProgressCallback | None = None,
    ) -> dict[DataType, Path]:
        if DataType.EMAIL not in data_types:
            return {}
        if not self._authenticated:
            raise ComposioError("Connect your Gmail account first.")

        # Keep incomplete pages out of the final archive. A fresh private
        # filename also preserves older exports when switching Gmail accounts.
        dest_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        body = {"connection_id": self._connection_id}
        seen = set()
        count = 0
        output = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=dest_dir, prefix="gmail-", suffix=".part", delete=False,
        )
        partial = Path(output.name)
        target = partial.with_suffix(".json")
        try:
            with output:
                output.write("[")
                while True:
                    page = self._request(f"{_API}/gmail/export", body)
                    if not isinstance(page, dict) or not isinstance(page.get("messages"), list):
                        raise ComposioError("Incomplete Gmail response. Please retry.")
                    for message in page["messages"]:
                        if not isinstance(message, dict) or not message.get("messageId"):
                            raise ComposioError("Incomplete Gmail message. Please retry.")
                        if count:
                            output.write(",")
                        output.write("\n")
                        json.dump(message, output, ensure_ascii=False)
                        count += 1
                    token = page.get("next_page_token")
                    if progress_cb:
                        progress_cb(ExportProgress(DataType.EMAIL, count, 0, f"Read {count} Gmail messages"))
                    if not token:
                        break
                    if not isinstance(token, str) or token in seen:
                        raise ComposioError("Gmail pagination stalled. Please retry.")
                    seen.add(token)
                    body["page_token"] = token
                output.write("\n]\n")
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
        return {DataType.EMAIL: target}
