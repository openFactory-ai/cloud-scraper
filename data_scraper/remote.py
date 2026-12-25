"""Exports that run on another computer over SSH, or in the background of this one.

People sign in here, in their own browser and on Apple's page. The app and the
sign-ins then go to the other computer, where `remote_job.py` runs the export
without this one.
"""

import io
import json
import logging
import pathlib
import re
import subprocess
import tarfile
import time

import data_scraper.providers.base

log = logging.getLogger(__name__)

ExportError = data_scraper.providers.base.ExportError

_POLL_SECONDS = 5
_STOP_SECONDS = 30
_SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4"]
_RECEIVE = ('umask 077; cd && mkdir -p .cache/cloud-scraper && cd .cache/cloud-scraper && rm -rf new && mkdir new '
            '&& tar -xzf - -C new && rm -rf app && mv new app')
_START = "cd && exec python3 -I .cache/cloud-scraper/app/data_scraper/remote_job.py"
_ENTER = "cd && cd .cache/cloud-scraper 2>/dev/null || exit 0; test -f job.json || exit 0; "
_STATUS = _ENTER + "if flock -n lock true; then echo idle; else echo running; fi; cat job.json"
_STOP = _ENTER + 'flock -n lock true || kill "$(cat lock)"'


class Remote:
    """The export of one computer. Without a host, that is this computer."""

    def __init__(self, host: str = "", folder: str = ""):
        self.host, self.folder = host, folder
        self.name = host or "this computer"
        self.address = f"{host}:{folder}" if host else folder

    @classmethod
    def parse(cls, address: str, needs_folder: bool = True):
        """Read HOST:FOLDER, or only HOST where the folder doesn't matter."""
        match = re.fullmatch(r"(\w[\w.@-]*)(?::(.+))?", address)
        if not match or (needs_folder and not match[2]):
            raise ExportError("Write the destination as HOST:FOLDER, for example server:/data/cloud-export.")
        return cls(match[1], match[2] or "")

    def _run(self, command: str, content: bytes = b"", timeout: int = 60) -> str:
        try:
            result = subprocess.run([*_SSH, "--", self.host, command] if self.host else ["sh", "-c", command],
                                    input=content, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ExportError(f"{self.name} did not answer in time.") from None
        except OSError:
            raise ExportError("SSH is missing. Install the OpenSSH client.") from None
        if self.host and result.returncode == 255:
            raise ExportError(f"Could not connect to {self.host}. Check that `ssh {self.host}` works without a password.")
        if result.returncode:
            lines = result.stderr.decode(errors="replace").strip().splitlines()
            raise ExportError(f"{self.name}: {lines[-1] if lines else 'the export could not start'}")
        return result.stdout.decode(errors="replace")

    def status(self) -> dict | None:
        """Return the state of the last export there, or None if there was none."""
        state, _, details = self._run(_STATUS).partition("\n")
        if not details:
            return None
        try:
            return {**json.loads(details), "running": state == "running"}
        except ValueError:
            raise ExportError(f"{self.name} sent an unreadable status.") from None

    def check(self, provider, data_types) -> None:
        """Refuse data that can't be exported without the person."""
        for kind in data_types:
            if kind in provider.local_data_types:
                raise ExportError(f"{provider.name} ({kind.value}) needs you at this computer. Leave it out to export "
                                  f"{f'on {self.host}' if self.host else 'in the background'}.")

    def start(self, plan) -> None:
        """Hand the sign-ins over and start the export. Returns once the services accepted them there."""
        order = {"folder": self.folder, "plan": []}
        for provider, data_types in plan:
            self.check(provider, data_types)
            sign_in = provider.hand_over()
            if not sign_in:
                raise ExportError(f"Connect {provider.name} again first.")
            order["plan"].append({"provider": provider.name, "types": [kind.value for kind in data_types], "sign_in": sign_in})
        if (self.status() or {}).get("running"):
            raise ExportError(f"An export is already running on {self.name}.")
        self._run(_RECEIVE, _app(), timeout=600)
        self._run(_START, json.dumps(order).encode(), timeout=300)

    def follow(self, progress) -> dict:
        """Report progress until the export there ends. Lost connections do not affect it."""
        while True:
            try:
                status = self.status()
            except ExportError as exc:
                log.info("No status from the other computer (%s)", exc)
                progress(None, f"No contact with {self.name} at the moment. The export continues there.")
            else:
                if status and status.get("result"):
                    return status["result"]
                if not status or not status["running"]:
                    raise ExportError(f"The export on {self.name} stopped. See ~/.cache/cloud-scraper/job.log there.")
                progress(status["fraction"], status["message"])
            time.sleep(_POLL_SECONDS)

    def stop(self) -> bool:
        """End the running export. Returns False if there was none."""
        if not (self.status() or {}).get("running"):
            return False
        self._run(_STOP)
        deadline = time.monotonic() + _STOP_SECONDS
        while self.status()["running"]:
            if time.monotonic() > deadline:
                raise ExportError(f"The export on {self.name} is still ending. Check its status again soon.")
            time.sleep(1)
        return True


def _app() -> bytes:
    """Pack this version of the app, so that nothing has to be installed on the other computer."""
    root = pathlib.Path(__file__).resolve().parents[1]
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz", compresslevel=6) as tar:
        for name in ("data_scraper", "sdk"):
            if (root / name).is_dir():
                tar.add(root / name, name, filter=lambda item: None if item.name.endswith("__pycache__") else item)
    return archive.getvalue()
