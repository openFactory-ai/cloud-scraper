"""Read files from an iPhone or iPad backup, encrypted or not."""

import hashlib
import pathlib
import plistlib
import shutil
import sqlite3
import struct
import tempfile
import xml.parsers.expat

import cryptography.hazmat.primitives.ciphers
import cryptography.hazmat.primitives.keywrap
import cryptography.hazmat.primitives.padding

import data_scraper.providers.base
import data_scraper.utils.files
import data_scraper.utils.http

ExportError = data_scraper.providers.base.ExportError
ItemError = data_scraper.utils.http.ItemError

_ciphers = cryptography.hazmat.primitives.ciphers
_keywrap = cryptography.hazmat.primitives.keywrap


def _class_keys(keybag: bytes, password: str) -> dict[int, bytes]:
    """Open the backup's key for each protection class with its password."""
    groups, offset = [{}], 0
    while offset + 8 <= len(keybag):
        tag, size = struct.unpack_from(">4sL", keybag, offset)
        value = keybag[offset + 8:offset + 8 + size]
        offset += 8 + size
        # A UUID starts the settings, and then each class.
        if tag == b"UUID":
            groups.append({})
        groups[-1][tag] = value
    settings, *classes = groups[1:]

    def number(value):
        return int.from_bytes(value, "big")

    key = hashlib.pbkdf2_hmac("sha256", password.encode(), settings[b"DPSL"], number(settings[b"DPIC"]), 32)
    key = hashlib.pbkdf2_hmac("sha1", key, settings[b"SALT"], number(settings[b"ITER"]), 32)
    return {number(entry[b"CLAS"]): _keywrap.aes_key_unwrap(key, entry[b"WPKY"])
            for entry in classes if b"WPKY" in entry and number(entry[b"WRAP"]) & 2}


class Backup:
    def __init__(self, folder: pathlib.Path, password: str = ""):
        self._folder = folder
        self._keys = None
        self._work = tempfile.TemporaryDirectory(prefix="cloud-scraper-")
        try:
            self._index = self._open(folder, password)
        except ExportError:
            self._work.cleanup()
            raise

    def _open(self, folder: pathlib.Path, password: str) -> sqlite3.Connection:
        """Read the list of files, which an encrypted backup encrypts as well."""
        index = folder / "Manifest.db"
        try:
            manifest = plistlib.loads((folder / "Manifest.plist").read_bytes())
            if manifest.get("IsEncrypted"):
                if not password:
                    raise ExportError("This backup is encrypted. Connect again and enter the backup password.")
                self._keys = _class_keys(manifest["BackupKeyBag"], password)
                index = pathlib.Path(self._work.name) / "Manifest.db"
                wrapped = manifest["ManifestKey"]
                self._decrypt(folder / "Manifest.db", int.from_bytes(wrapped[:4], "little"), wrapped[4:], index)
            files = sqlite3.connect(f"{index.absolute().as_uri()}?immutable=1", uri=True)
            files.execute("SELECT fileID, file FROM Files LIMIT 1").fetchone()
            return files
        except _keywrap.InvalidUnwrap:
            raise ExportError("The backup password is wrong.") from None
        except (OSError, ValueError, KeyError, sqlite3.Error, struct.error, xml.parsers.expat.ExpatError):
            raise ExportError("That folder has no complete iPhone backup. Choose the one that contains Manifest.db.") from None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._index.close()
        self._work.cleanup()

    def _decrypt(self, source, protection: int, wrapped: bytes, target) -> None:
        """Decrypt one file. The size in the backup's list is often outdated, so only the padding counts."""
        key = _keywrap.aes_key_unwrap(self._keys[protection], wrapped)
        cipher = _ciphers.Cipher(_ciphers.algorithms.AES(key), _ciphers.modes.CBC(bytes(16))).decryptor()
        padding = cryptography.hazmat.primitives.padding.PKCS7(128).unpadder()
        with open(source, "rb") as encrypted, data_scraper.utils.files.replacing(target) as output:
            while block := encrypted.read(1 << 20):
                output.write(padding.update(cipher.update(block)))
            output.write(padding.update(cipher.finalize()) + padding.finalize())

    def copy(self, domain: str, path: str, target: pathlib.Path) -> bool:
        """Copy one file out of the backup. Returns False when the backup doesn't have it."""
        row = self._index.execute("SELECT fileID, file FROM Files WHERE domain = ? AND relativePath = ? AND flags = 1",
                                  (domain, path)).fetchone()
        if not row:
            return False
        source = self._folder / row[0][:2] / row[0]
        if not source.is_file():
            return False
        try:
            if self._keys is None:
                with open(source, "rb") as original, data_scraper.utils.files.replacing(target) as output:
                    shutil.copyfileobj(original, output)
                return True
            archive = plistlib.loads(row[1])
            details = archive["$objects"][archive["$top"]["root"].data]
            wrapped = archive["$objects"][details["EncryptionKey"].data]["NS.data"]
            self._decrypt(source, details["ProtectionClass"], wrapped[4:], target)
        except (_keywrap.InvalidUnwrap, ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ItemError("The backup copy of this file is damaged") from None
        return True

    def temporary(self, domain: str, path: str) -> pathlib.Path | None:
        """Copy one file to a private place that disappears with this object."""
        target = pathlib.Path(self._work.name) / data_scraper.utils.files.short_id(path)
        return target if self.copy(domain, path, target) else None
