"""Run an export for a person who signed in on another computer.

`remote.py` starts this file over SSH and sends the sign-ins on standard input.
They stay in this process and are never written to the disk.
"""

import fcntl
import json
import logging
import os
import pathlib
import signal
import sys
import time

_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(_ROOT), str(_ROOT / "sdk")]

import data_scraper.export
import data_scraper.providers.base
import data_scraper.utils.files
import data_scraper.utils.storage

STATE = pathlib.Path.home() / ".cache" / "cloud-scraper"
_ATTEMPTS = 20
_WRITE_SECONDS = 2


def _report(**details) -> None:
    data_scraper.utils.files.write(STATE / "job.json", json.dumps(details).encode())


def _detach() -> None:
    """Continue in the background, so that the SSH connection can close."""
    if os.fork():
        os._exit(0)
    os.setsid()
    log = os.open(STATE / "job.log", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    empty = os.open(os.devnull, os.O_RDONLY)
    for source, target in ((empty, 0), (log, 1), (log, 2)):
        os.dup2(source, target)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")


def main() -> int | str:
    os.umask(0o077)
    order = json.load(sys.stdin)
    data_scraper.utils.storage.keep_in_memory()
    lock = open(STATE / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return "An export is already running."
    folder = pathlib.Path.home() / pathlib.Path(order["folder"]).expanduser()
    known = {provider.name: provider for provider in data_scraper.export.providers()}
    plan = []
    for part in order["plan"]:
        provider = known[part["provider"]]
        if not provider.take_over(part["sign_in"]):
            return f"{provider.name} did not accept your sign-in there. {provider.last_error or 'Connect again.'}"
        plan.append((provider, [data_scraper.providers.base.DataType(kind) for kind in part["types"]]))
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        return f"Could not open {folder}: {exc.strerror}"

    started = time.strftime("%Y-%m-%d %H:%M %Z")
    written = 0.0

    def report(**details):
        _report(folder=str(folder), started=started, **details)

    def progress(fraction, message):
        nonlocal written
        if time.monotonic() - written > _WRITE_SECONDS:
            written = time.monotonic()
            report(fraction=fraction, message=message)

    report(fraction=None, message="Starting export…")
    _detach()
    print(os.getpid(), file=lock, flush=True)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    try:
        result = data_scraper.export.run(plan, folder, progress, attempts=_ATTEMPTS)
    except SystemExit:
        result = {"saved": 0, "failures": ["Stopped before the end. Export again to continue."], "notes": []}
    report(fraction=1, message="", result=result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
