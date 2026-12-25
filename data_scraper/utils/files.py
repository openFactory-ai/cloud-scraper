"""Private, collision-free output files and an account of what is missing."""

import contextlib
import errno
import hashlib
import os
import pathlib
import re
import shutil
import unicodedata

import data_scraper.providers.base

_REPORT_NAME = "not-saved.txt"
# Other programs fail on a disk without any free space.
_RESERVE = 10 ** 9


def safe_name(name: str | None, fallback: str = "untitled", limit: int = 120) -> str:
    """Return one path component that is valid on Linux and common USB filesystems."""
    text = unicodedata.normalize("NFC", name or "")
    text = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]+', "_", text).strip(" .")
    stem, suffix = os.path.splitext(text)
    if len(suffix.encode()) > 16:
        stem, suffix = text, ""
    stem = stem.encode()[:limit - len(suffix.encode())].decode(errors="ignore")
    return (stem + suffix).rstrip(" .") or fallback


def private_folder(base, *parts) -> pathlib.Path:
    """Create a folder below base. New folders are closed to other users."""
    folder = pathlib.Path(base)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    for part in pathlib.PurePath(*parts).parts:
        folder /= part
        folder.mkdir(mode=0o700, exist_ok=True)
    return folder


def short_id(identifier: str) -> str:
    """Stable identifier for a file name, so a repeated export can skip it."""
    return hashlib.sha256(identifier.encode()).hexdigest()[:16]


class Names:
    """Hand out paths that never overwrite each other, ignoring letter case."""

    def __init__(self):
        self._used = {_REPORT_NAME}

    def claim(self, path: pathlib.PurePath) -> pathlib.PurePath:
        candidate, number = path, 1
        while str(candidate).casefold() in self._used:
            number += 1
            candidate = path.with_name(f"{path.stem} ({number}){path.suffix}")
        self._used.add(str(candidate).casefold())
        return candidate


def unused(path: pathlib.Path) -> pathlib.Path:
    """Return the path, numbered if a file of that name exists."""
    candidate, number = path, 1
    while candidate.exists():
        number += 1
        candidate = path.with_name(f"{path.stem}-{number}{path.suffix}")
    return candidate


@contextlib.contextmanager
def replacing(target: pathlib.Path):
    """Write a private file that appears under its name only once complete."""
    disk = shutil.disk_usage(target.parent)
    if disk.free < min(_RESERVE, disk.total // 20):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
    partial = target.with_name(f".{short_id(target.name)}.part")
    try:
        with open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as output:
            yield output
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def write(target: pathlib.Path, content: bytes) -> None:
    with replacing(target) as output:
        output.write(content)


class Report:
    """Track items that an export did not save and state them in the folder."""

    def __init__(self, provider, folder: pathlib.Path, noun: str):
        self._provider = provider
        self._path = folder / _REPORT_NAME
        self._noun = noun
        self._failed: list[str] = []
        self._skipped: list[str] = []

    def failed(self, name: str, reason) -> None:
        self._failed.append(f"FAILED\t{name}\t{reason}")

    def skipped(self, name: str, reason: str) -> None:
        self._skipped.append(f"SKIPPED\t{name}\t{reason}")

    def finish(self, total: int) -> None:
        lines = [" ".join(line.split("\n")) for line in self._failed + self._skipped]
        if not lines:
            self._path.unlink(missing_ok=True)
            return
        write(self._path, ("\n".join(lines) + "\n").encode())
        if self._skipped:
            self._provider.notes.append(
                f"{len(self._skipped)} {self._noun} can't be exported. See {self._path}"
            )
        if self._failed:
            raise data_scraper.providers.base.ExportError(
                f"{len(self._failed)} of {total} {self._noun} not saved. Export again to retry them. See {self._path}"
            )
