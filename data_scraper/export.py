"""Run the selected exports one after another, in the window or on another computer."""

import errno
import logging
import time

import requests

import data_scraper.providers.apple
import data_scraper.providers.base
import data_scraper.providers.composio
import data_scraper.providers.google
import data_scraper.providers.icloud_photos
import data_scraper.providers.iphone
import data_scraper.providers.microsoft

log = logging.getLogger(__name__)

ExportError = data_scraper.providers.base.ExportError


def providers() -> list[data_scraper.providers.base.BaseProvider]:
    """Return every supported account, in the order in which the window shows them."""
    return [
        data_scraper.providers.composio.ComposioGmailProvider(),
        data_scraper.providers.google.GoogleProvider(),
        data_scraper.providers.microsoft.MicrosoftProvider(),
        data_scraper.providers.icloud_photos.ICloudPhotosProvider(),
        data_scraper.providers.apple.AppleProvider(),
        data_scraper.providers.iphone.IPhoneProvider(),
    ]


def _attempt(provider, data_type, folder, progress) -> str | None:
    """Export one data type. Returns what went wrong, or None."""
    try:
        provider.export_data([data_type], folder, progress)
    except ExportError as exc:
        return str(exc)
    except Exception as exc:
        log.error("Export failed for %s %s (%s)", provider.name, data_type.value, type(exc).__name__)
        # Network failures are operating system errors too.
        if not isinstance(exc, OSError) or isinstance(exc, requests.RequestException):
            return "It stopped unexpectedly. Export again to continue."
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            return "The disk is full. Free some space and export again to continue."
        return f"Could not save files: {exc.strerror or 'unknown error'}"
    return None


def run(plan, folder, progress, attempts: int = 1, pause: int = 120) -> dict:
    """Export every (provider, data types) pair of the plan into the folder.

    `progress` receives a fraction or None, and a message. An export without a
    person at the screen repeats incomplete parts, which continue where they stopped.
    """
    parts = [(provider, data_type) for provider, data_types in plan for data_type in data_types]
    saved, failures, notes = 0, [], []
    for number, (provider, data_type) in enumerate(parts):
        def update(state, number=number):
            progress((number + min(state.current / state.total, 1)) / len(parts) if state.total > 0 else None, state.message)

        for attempt in range(attempts):
            problem = _attempt(provider, data_type, folder, update)
            # A service that ends the sign-in for good also removes it here.
            if not problem or attempt == attempts - 1 or not provider.hand_over():
                break
            progress(None, f"{provider.name}: {problem} Trying again soon.")
            time.sleep(pause)
            provider.renew()
        if problem:
            failures.append(f"{provider.name} ({data_type.value}): {problem}")
        else:
            saved += 1
        notes += provider.notes
    return {"saved": saved, "failures": failures, "notes": notes}
