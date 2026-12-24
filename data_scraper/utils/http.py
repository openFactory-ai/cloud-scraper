"""HTTP requests that retry brief failures and never save half a file."""

import hashlib
import time
import urllib.parse

import requests

import data_scraper.providers.base
import data_scraper.utils.files

ExportError = data_scraper.providers.base.ExportError

RETRY_STATUS = {429, 500, 502, 503, 504}
_ATTEMPTS = 5
_MAX_WAIT = 120
_MAX_FAILURES = 5


class ItemError(ExportError):
    """One item could not be read. The rest of the export can continue."""

    def __init__(self, message: str, status: int = 0, reason: str = ""):
        super().__init__(message)
        self.status = status
        self.reason = reason


def retry_delay(attempt: int, response=None) -> float:
    try:
        wait = float(response.headers.get("Retry-After"))
    except (AttributeError, TypeError, ValueError):
        wait = 2 ** (attempt + 1)
    return min(max(wait, 1), _MAX_WAIT)


def _reason(response) -> str:
    """Return the machine-readable error code of a Google or Microsoft reply."""
    try:
        error = response.json()["error"]
        return (error.get("errors") or [{}])[0].get("reason") or error.get("code") or error.get("status") or ""
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        return ""


class BearerAuth(requests.auth.AuthBase):
    """Attach a current access token, and only to the provider's own hosts."""

    def __init__(self, token, domains: tuple[str, ...]):
        self._token = token
        self._domains = domains

    def __call__(self, request):
        parts = urllib.parse.urlsplit(request.url)
        host = f".{parts.hostname}"
        if parts.scheme != "https" or not any(host.endswith(f".{domain}") for domain in self._domains):
            raise ExportError("The service sent an unexpected address.")
        request.headers["Authorization"] = f"Bearer {self._token()}"
        return request


class Client:
    """Requests for one service. `session` adds the sign-in to each request."""

    def __init__(self, service: str, session):
        self._service = service
        self._session = session
        self._failures = 0

    def request(self, method: str, url: str, **options):
        for attempt in range(_ATTEMPTS):
            last = attempt == _ATTEMPTS - 1
            try:
                response = self._session.request(method, url, timeout=(10, 120), **options)
            except requests.RequestException:
                if last:
                    raise ExportError(f"Could not reach {self._service}. Check your connection and export again.") from None
                time.sleep(retry_delay(attempt))
                continue
            if response.status_code < 400:
                self._failures = 0
                return response
            reason = str(_reason(response))
            limited = response.status_code == 403 and "ratelimit" in reason.lower()
            if last or not (limited or response.status_code in RETRY_STATUS):
                break
            time.sleep(retry_delay(attempt, response))
        if response.status_code == 401:
            raise ExportError(f"Your {self._service} sign-in expired. Reconnect and export again.")
        if response.status_code in RETRY_STATUS:
            self._failures += 1
            if self._failures >= _MAX_FAILURES:
                raise ExportError(f"{self._service} is not responding properly. Export again later to continue.")
        raise ItemError(f"{self._service} returned HTTP {response.status_code} {reason}".rstrip(),
                        response.status_code, reason)

    def json(self, url: str, method: str = "GET", **options) -> dict:
        try:
            result = self.request(method, url, **options).json()
        except ValueError:
            raise ItemError(f"{self._service} sent an unreadable answer") from None
        if not isinstance(result, dict):
            raise ItemError(f"{self._service} sent an unreadable answer")
        return result

    def download(self, url: str, target, size: int | None = None, md5: str | None = None, **options) -> None:
        for attempt in range(_ATTEMPTS):
            response = self.request("GET", url, stream=True, **options)
            digest, received = hashlib.md5(usedforsecurity=False), 0
            try:
                with response, data_scraper.utils.files.replacing(target) as output:
                    for block in response.iter_content(1 << 20):
                        output.write(block)
                        digest.update(block)
                        received += len(block)
                    if (size is not None and received != size) or (md5 and digest.hexdigest() != md5):
                        raise ItemError(f"{self._service} sent an incomplete file")
                return
            except (requests.RequestException, ItemError):
                if attempt == _ATTEMPTS - 1:
                    raise ItemError(f"{self._service} did not send the whole file") from None
                time.sleep(retry_delay(attempt))
