"""Token storage via keyring for secure credential persistence."""

import json
import logging

try:
    import keyring
    HAS_KEYRING = True
except ImportError:
    HAS_KEYRING = False

from data_scraper import APP_ID

log = logging.getLogger(__name__)

_SERVICE = APP_ID

# Sign-ins of this session, for desktops without a keyring.
_session: dict[str, dict] = {}


def keep_in_memory() -> None:
    """Never touch the desktop keyring in this process."""
    global HAS_KEYRING
    HAS_KEYRING = False


def store_token(provider: str, token_data: dict) -> None:
    """Store an OAuth token for a provider."""
    _session[provider] = token_data
    if not HAS_KEYRING:
        return
    try:
        keyring.set_password(_SERVICE, provider, json.dumps(token_data))
    except keyring.errors.KeyringError:
        log.warning("Desktop keyring unavailable for %s. Sign in again next session.", provider)


def load_token(provider: str) -> dict | None:
    """Load a stored OAuth token for a provider."""
    if provider in _session or not HAS_KEYRING:
        return _session.get(provider)
    try:
        data = keyring.get_password(_SERVICE, provider)
        if data:
            return json.loads(data)
    except Exception as e:
        log.warning("Failed to load token for %s: %s", provider, e)
    return None


def is_kept(provider: str) -> bool:
    """Whether the desktop keyring holds the sign-in for later."""
    try:
        return HAS_KEYRING and bool(keyring.get_password(_SERVICE, provider))
    except keyring.errors.KeyringError:
        return False


def delete_token(provider: str) -> None:
    """Remove a stored token for a provider."""
    _session.pop(provider, None)
    if not HAS_KEYRING:
        return
    try:
        keyring.delete_password(_SERVICE, provider)
    except Exception:
        pass
