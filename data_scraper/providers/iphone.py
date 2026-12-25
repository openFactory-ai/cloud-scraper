"""iMessage and SMS export from an iPhone backup.

Apple keeps Messages out of icloud.com and encrypts its iCloud copy, so the
phone is the only source. The backup comes over USB or from an existing folder.
"""

import collections
import contextlib
import datetime
import json
import logging
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import time

import data_scraper.providers.base
import data_scraper.utils.backup
import data_scraper.utils.files
import data_scraper.utils.http

log = logging.getLogger(__name__)

DataType = data_scraper.providers.base.DataType
ExportError = data_scraper.providers.base.ExportError
ExportProgress = data_scraper.providers.base.ExportProgress
ItemError = data_scraper.utils.http.ItemError

_PAIR_SECONDS = 180
_EPOCH = datetime.datetime(2001, 1, 1, tzinfo=datetime.timezone.utc)
_REACTIONS = {2000: "love", 2001: "like", 2002: "dislike", 2003: "laugh", 2004: "emphasize", 2005: "question",
              2006: "emoji", 2007: "sticker"}
_ATTACHMENT = "\N{OBJECT REPLACEMENT CHARACTER}"


def _run(tool: str, *arguments: str) -> tuple[bool, str]:
    try:
        done = subprocess.run([tool, *arguments], capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        raise ExportError("The iPhone tools are missing. Install libimobiledevice and usbmuxd.") from None
    except subprocess.TimeoutExpired:
        return False, ""
    return done.returncode == 0, (done.stdout + done.stderr).strip()


def _when(value) -> datetime.datetime | None:
    """Convert a time from the Messages database: nanoseconds, or seconds before iOS 11."""
    if not value:
        return None
    return (_EPOCH + datetime.timedelta(seconds=value / 1e9 if value > 1e12 else value)).astimezone()


def _archived_text(blob: bytes | None) -> str | None:
    """Return the text of an attributedBody, an NSAttributedString in a typedstream."""
    data = (blob or b"").partition(b"NSString")[2].partition(b"\x01+")[2]
    if not data:
        return None
    extra = {0x81: 2, 0x82: 4}.get(data[0], 0)
    size = int.from_bytes(data[1:1 + extra], "little") if extra else data[0]
    return data[1 + extra:1 + extra + size].decode(errors="replace")


def _handle_key(handle: str) -> str:
    """Make a phone number in the address book comparable with one in Messages."""
    digits = re.sub(r"\D", "", handle)
    return handle.strip().lower() if "@" in handle or not digits else digits[-10:]


def _open(database: pathlib.Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{database.absolute().as_uri()}?immutable=1", uri=True)
    connection.row_factory = sqlite3.Row
    connection.text_factory = lambda value: value.decode(errors="replace")
    return connection


class IPhoneProvider(data_scraper.providers.base.BaseProvider):
    name = "iPhone Messages"
    icon_name = "phone-symbolic"
    key = "iphone"
    saves_sign_in = False
    experimental = True
    supported_data_types = [DataType.MESSAGES]
    local_data_types = (DataType.MESSAGES,)

    def __init__(self):
        super().__init__()
        self._folder: pathlib.Path | None = None
        self._password = ""
        self._device = ""

    # -- Connection --

    def choose(self, folder: pathlib.Path | None, password: str) -> None:
        """Use an existing backup folder, or the connected iPhone when there is none."""
        self._folder, self._password = folder, password

    def authenticate(self, progress=lambda message: None) -> bool:
        self.last_error = None
        try:
            if self._folder:
                if not (self._folder / "Manifest.db").exists():
                    inside = [path.parent for path in self._folder.glob("*/Manifest.db")]
                    self._folder = inside[0] if len(inside) == 1 else self._folder
                progress("Opening the backup…")
                with data_scraper.utils.backup.Backup(self._folder, self._password):
                    self._user_email = f"Backup in {self._folder.name}"
            else:
                self._device = self._find_device(progress)
                encrypted = _run("ideviceinfo", "-u", self._device, "-q", "com.apple.mobile.backup", "-k", "WillEncrypt")
                if encrypted == (True, "true") and not self._password:
                    raise ExportError("This iPhone encrypts its backups. Connect again and enter the backup password.")
                named, label = _run("idevicename", "-u", self._device)
                self._user_email = label if named and label else "iPhone"
        except ExportError as exc:
            self.last_error = str(exc)
            return False
        self._authenticated = True
        return True

    @staticmethod
    def _find_device(progress) -> str:
        deadline = time.monotonic() + _PAIR_SECONDS
        while time.monotonic() < deadline:
            found, devices = _run("idevice_id", "-l")
            if not found or not devices:
                progress("Connect your iPhone with a USB cable and unlock it")
            else:
                device = devices.split()[0]
                if _run("idevicepair", "-u", device, "validate")[0] or _run("idevicepair", "-u", device, "pair")[0]:
                    return device
                progress("Tap Trust on the iPhone and enter its passcode")
            time.sleep(2)
        raise ExportError("No iPhone answered. Connect it with a USB cable, unlock it and tap Trust.")

    def disconnect(self) -> None:
        super().disconnect()
        self.choose(None, "")

    def _back_up(self, folder: pathlib.Path, progress_cb) -> pathlib.Path:
        """Copy the iPhone to folder. An interrupted backup continues where it stopped."""
        progress_cb(ExportProgress(DataType.MESSAGES, 0, 0, "Enter the passcode on your iPhone to start the backup"))
        last = ""
        with subprocess.Popen(["idevicebackup2", "-u", self._device, "backup", str(folder)], text=True,
                              errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
            for line in process.stdout:
                percent = re.search(r"(\d+)%", line)
                if percent:
                    progress_cb(ExportProgress(DataType.MESSAGES, int(percent[1]), 100,
                                               f"Backing up the iPhone: {percent[1]}%. Keep it connected"))
                elif line.strip() and not last.startswith("ErrorCode"):
                    last = line.strip()
        if process.returncode:
            log.warning("idevicebackup2 stopped with status %s", process.returncode)
            raise ExportError(f"The iPhone backup did not finish ({last[:200]}). Export again to continue it.")
        return folder / self._device

    # -- Export --

    def _exporters(self):
        return {DataType.MESSAGES: self._export_messages}

    def _export_messages(self, dest_dir, progress_cb):
        files = data_scraper.utils.files
        folder = files.private_folder(dest_dir, "iphone", "messages")
        report = files.Report(self, folder, "attachments")
        source, unfinished = self._folder, None
        if not source:
            unfinished = files.private_folder(dest_dir, "iphone", "unfinished-backup")
            source = self._back_up(unfinished, progress_cb)
        try:
            with data_scraper.utils.backup.Backup(source, self._password) as backup:
                attachments = self._save_messages(backup, folder, report, progress_cb)
        except sqlite3.Error:
            raise ExportError("The messages in this backup can't be read.") from None
        report.finish(attachments)
        # The backup holds everything on the phone. Keep it only while it is needed to retry.
        if unfinished:
            shutil.rmtree(unfinished)
        return folder

    @staticmethod
    def _contact_names(backup) -> dict[str, str]:
        book = backup.temporary("HomeDomain", "Library/AddressBook/AddressBook.sqlitedb")
        if not book:
            return {}
        with contextlib.closing(_open(book)) as database:
            rows = database.execute(
                "SELECT First, Last, Organization, value FROM ABMultiValue JOIN ABPerson ON ABPerson.ROWID = record_id "
                "WHERE property IN (3, 4) AND value IS NOT NULL").fetchall()
        return {_handle_key(row["value"]): " ".join(filter(None, (row["First"], row["Last"]))) or row["Organization"]
                for row in rows}

    def _save_messages(self, backup, folder, report, progress_cb) -> int:
        """Write a readable and a structured file per conversation. Returns the number of attachments."""
        files = data_scraper.utils.files
        if not backup.copy("HomeDomain", "Library/SMS/sms.db", folder / "sms.db"):
            raise ExportError("This backup has no messages.")
        names = self._contact_names(backup)
        total = 0
        with contextlib.closing(_open(folder / "sms.db")) as database:
            people = collections.defaultdict(list)
            for row in database.execute("SELECT chat_id, id FROM chat_handle_join JOIN handle ON handle.ROWID = handle_id"):
                people[row["chat_id"]].append(names.get(_handle_key(row["id"])) or row["id"])
            # iMessage and SMS with the same person are separate chats with one identifier.
            conversations = {}
            for row in database.execute("SELECT ROWID, chat_identifier, display_name FROM chat ORDER BY ROWID"):
                chats, title = conversations.get(row["chat_identifier"], ([], ""))
                title = title or row["display_name"] or ", ".join(dict.fromkeys(people[row["ROWID"]]))
                conversations[row["chat_identifier"]] = [*chats, row["ROWID"]], title
            for number, (identifier, (chats, title)) in enumerate(conversations.items(), 1):
                progress_cb(ExportProgress(DataType.MESSAGES, number, len(conversations),
                                           f"Saving conversation {number} of {len(conversations)}"))
                inside = ("IN (SELECT message_id FROM chat_message_join WHERE chat_id IN "
                          f"({','.join('?' * len(chats))}))")
                messages = database.execute(
                    "SELECT message.*, handle.id AS sender FROM message LEFT JOIN handle ON handle.ROWID = handle_id "
                    f"WHERE message.ROWID {inside} ORDER BY date, message.ROWID", chats).fetchall()
                if not messages:
                    continue
                attached = collections.defaultdict(list)
                for row in database.execute(
                        "SELECT message_id, attachment.* FROM message_attachment_join JOIN attachment "
                        f"ON attachment.ROWID = attachment_id WHERE message_id {inside} ORDER BY attachment_id", chats):
                    # Link previews that Messages makes by itself.
                    if not (row["filename"] or "").endswith(".pluginPayloadAttachment"):
                        attached[row["message_id"]].append(row)
                key = files.short_id(identifier or "")
                place = next(folder.glob(f"*_{key}"), None) or files.private_folder(
                    folder, files.safe_name(title or identifier, "conversation", 80) + f"_{key}")
                records = [self._record(row, names, [self._attachment(backup, item, place, report)
                                                     for item in attached[row["ROWID"]]]) for row in messages]
                total += sum(map(len, attached.values()))
                files.write(place / "messages.jsonl", "".join(
                    json.dumps(record, ensure_ascii=False) + "\n" for record in records).encode())
                files.write(place / "messages.txt", "".join(map(self._line, records)).encode())
        return total

    @staticmethod
    def _attachment(backup, row, place, report) -> dict:
        """Copy one attachment and return its name, type and file."""
        files = data_scraper.utils.files
        path = re.sub(r"^(~|(/private)?/var/mobile)/", "", row["filename"] or "")
        name = files.safe_name(row["transfer_name"] or os.path.basename(path), "attachment")
        stem, suffix = os.path.splitext(name)
        entry = {"name": name, "type": row["mime_type"]}
        target = files.private_folder(place, "attachments") / f"{stem}_{files.short_id(row['guid'])}{suffix}"
        try:
            if target.exists() or (path and backup.copy("MediaDomain", path, target)):
                return {**entry, "file": f"attachments/{target.name}"}
            report.skipped(name, "Not stored on the iPhone. Download it in Messages there and export again")
        except (ItemError, OSError) as exc:
            report.failed(name, exc)
        return entry

    @staticmethod
    def _record(row, names, attachments) -> dict:
        """Reduce a database row to the parts that make sense outside Messages."""
        columns = set(row.keys())

        def value(name):
            return row[name] if name in columns else None

        def moment(name):
            time_value = _when(value(name))
            return time_value.isoformat(timespec="seconds") if time_value else None

        sender = "me" if row["is_from_me"] else row["sender"]
        # Removing a reaction has the number of the reaction plus 1000.
        kind = value("associated_message_type") or 0
        reaction = _REACTIONS.get(kind) or _REACTIONS.get(kind - 1000)
        record = {
            "id": row["guid"], "date": moment("date"), "from": sender,
            "name": None if row["is_from_me"] or not sender else names.get(_handle_key(sender)),
            "service": value("service"), "subject": value("subject"),
            "text": value("text") or _archived_text(value("attributedBody")),
            "attachments": attachments,
            "reply_to": value("thread_originator_guid"),
            "reaction": reaction and (value("associated_message_emoji") or reaction),
            "reaction_removed": bool(reaction) and kind >= 3000,
            "reaction_to": reaction and re.sub(r"^(p:\d+/|bp:)", "", value("associated_message_guid") or ""),
            "read": moment("date_read"), "edited": moment("date_edited"), "unsent": moment("date_retracted"),
            "group_name": value("group_title"), "app": value("balloon_bundle_id"),
        }
        return {name: item for name, item in record.items() if item}

    @staticmethod
    def _line(record: dict) -> str:
        text = record.get("text") or ""
        for item in record.get("attachments", []):
            label = f"[{item.get('file', item['name'] + ', not saved')}]"
            text = text.replace(_ATTACHMENT, label, 1) if _ATTACHMENT in text else f"{text} {label}".strip()
        if not text:
            if "unsent" in record:
                text = "[unsent message]"
            elif "reaction" in record:
                text = f"[reaction: {record['reaction']}]"
            elif "group_name" in record:
                text = f"[named the group {record['group_name']}]"
            else:
                text = f"[{record.get('app') or 'group change'}]"
        stamp = record.get("date", "")[:16].replace("T", " ")
        return f"{stamp}  {record.get('name') or record.get('from', 'unknown')}: " + text.replace("\n", "\n    ") + "\n"
