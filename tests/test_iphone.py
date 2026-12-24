"""Offline contracts for iMessage and SMS from an iPhone backup."""

import hashlib
import json
import os
import pathlib
import plistlib
import sqlite3
import struct
import unittest
import unittest.mock

import cryptography.hazmat.primitives.ciphers
import cryptography.hazmat.primitives.keywrap

import data_scraper.providers.base
import data_scraper.providers.iphone
import data_scraper.utils.backup
import tests.fakes

DataType = data_scraper.providers.base.DataType
ExportError = data_scraper.providers.base.ExportError
iphone = data_scraper.providers.iphone
ciphers = cryptography.hazmat.primitives.ciphers
wrap = cryptography.hazmat.primitives.keywrap.aes_key_wrap

DAY = 788_000_000 * 10 ** 9
SMS, BOOK = "Library/SMS/sms.db", "Library/AddressBook/AddressBook.sqlitedb"


def archived(text):
    """Return text the way Messages stores a formatted body."""
    data = text.encode()
    size = bytes([len(data)]) if len(data) < 128 else b"\x81" + struct.pack("<H", len(data))
    return (b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject\x00\x85"
            b"\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+" + size + data + b"\x86\x84\x02iI\x01")


def database(path, script, rows=()):
    connection = sqlite3.connect(path)
    connection.executescript(script)
    for statement, values in rows:
        connection.execute(statement, values)
    connection.commit()
    connection.close()
    return pathlib.Path(path).read_bytes()


def message(number, **values):
    values = {"ROWID": number, "guid": f"G{number}", "date": DAY + number * 60 * 10 ** 9, "handle_id": 1,
              "is_from_me": 0, "service": "iMessage", **values}
    return (f"INSERT INTO message ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})", tuple(values.values()))


def messages_database(path):
    return database(path, """
        CREATE TABLE message (guid TEXT, text TEXT, attributedBody BLOB, date INTEGER, date_read INTEGER, date_edited INTEGER,
            date_retracted INTEGER, handle_id INTEGER, is_from_me INTEGER, service TEXT, subject TEXT, item_type INTEGER,
            group_title TEXT, associated_message_guid TEXT, associated_message_type INTEGER, thread_originator_guid TEXT,
            balloon_bundle_id TEXT, ROWID INTEGER PRIMARY KEY);
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
        CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, chat_identifier TEXT, display_name TEXT);
        CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER);
        CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);
        CREATE TABLE attachment (ROWID INTEGER PRIMARY KEY, guid TEXT, filename TEXT, transfer_name TEXT, mime_type TEXT);
        CREATE TABLE message_attachment_join (message_id INTEGER, attachment_id INTEGER);
        INSERT INTO handle VALUES (1, '+14155550123'), (2, 'ben@example.invalid');
        INSERT INTO chat VALUES (1, '+14155550123', ''), (2, '+14155550123', ''), (3, 'chat99', 'Trip / 2026'), (4, 'x', '');
        INSERT INTO chat_handle_join VALUES (1, 1), (2, 1), (3, 1), (3, 2);
        INSERT INTO chat_message_join VALUES (1, 1), (2, 2), (1, 3), (1, 4), (3, 5), (3, 6), (3, 7);
        INSERT INTO attachment VALUES
            (1, 'a1', '~/Library/SMS/Attachments/aa/01/photo.jpg', 'photo.jpg', 'image/jpeg'),
            (2, 'a2', '~/Library/SMS/Attachments/bb/02/photo.jpg', 'photo.jpg', 'image/jpeg'),
            (3, 'a3', '~/Library/SMS/Attachments/cc/03/x.pluginPayloadAttachment', 'x', NULL);
        INSERT INTO message_attachment_join VALUES (3, 1), (6, 2), (6, 3);
    """, [
        message(1, text="Hi\nthere"),
        message(2, attributedBody=archived("Café " + "x" * 200), is_from_me=1, handle_id=0, service="SMS"),
        message(3, attributedBody=archived("\N{OBJECT REPLACEMENT CHARACTER}Look"), thread_originator_guid="G1"),
        message(4, associated_message_guid="p:0/G1", associated_message_type=2001, text="Liked “Hi”"),
        message(5, handle_id=2, date_retracted=DAY),
        message(6, handle_id=2, text="Two"),
        message(7, group_title="Trip", item_type=2),
        message(8, text="deleted"),
    ])


def contacts_database(path):
    return database(path, """
        CREATE TABLE ABPerson (ROWID INTEGER PRIMARY KEY, First TEXT, Last TEXT, Organization TEXT);
        CREATE TABLE ABMultiValue (record_id INTEGER, property INTEGER, value TEXT);
        INSERT INTO ABPerson VALUES (1, 'Ana', 'Ruiz', NULL), (2, NULL, NULL, 'Ben Co');
        INSERT INTO ABMultiValue VALUES (1, 3, '(415) 555-0123'), (2, 4, 'Ben@example.invalid'), (1, 5, NULL);
    """)


class IPhoneTest(tests.fakes.OfflineTest):
    def setUp(self):
        super().setUp()
        self.provider = iphone.IPhoneProvider()

    def make_backup(self, folder, password=None, **changes):
        """Write the files of a backup as an iPhone does."""
        folder.mkdir(parents=True)
        scratch = pathlib.Path(self.enterContext(tests.fakes.tempfile.TemporaryDirectory()))
        contents = {("HomeDomain", SMS): messages_database(scratch / "sms.db"),
                    ("HomeDomain", BOOK): contacts_database(scratch / "book.db"),
                    ("MediaDomain", "Library/SMS/Attachments/aa/01/photo.jpg"): b"picture one"}
        class_key, master, manifest = os.urandom(32), None, {"IsEncrypted": bool(password)}

        def seal(data):
            """Encrypt data and return it with its wrapped key."""
            key = os.urandom(32)
            missing = 16 - len(data) % 16
            padded = data + bytes([missing]) * missing
            encryptor = ciphers.Cipher(ciphers.algorithms.AES(key), ciphers.modes.CBC(bytes(16))).encryptor()
            return encryptor.update(padded), struct.pack("<L", 3) + wrap(class_key, key)

        if password:
            master = hashlib.pbkdf2_hmac("sha256", password.encode(), b"s" * 20, 20, 32)
            master = hashlib.pbkdf2_hmac("sha1", master, b"t" * 20, 10, 32)
            tags = [(b"VERS", 5), (b"TYPE", 1), (b"UUID", b"u" * 16), (b"HMCK", b"h" * 40), (b"WRAP", 1), (b"SALT", b"t" * 20),
                    (b"ITER", 10), (b"DPWT", 1), (b"DPIC", 20), (b"DPSL", b"s" * 20),
                    (b"UUID", b"c" * 16), (b"CLAS", 3), (b"WRAP", 2), (b"KTYP", 0), (b"WPKY", wrap(master, class_key)),
                    (b"UUID", b"d" * 16), (b"CLAS", 11), (b"WRAP", 1), (b"KTYP", 0)]
            packed = [(tag, struct.pack(">L", value) if isinstance(value, int) else value) for tag, value in tags]
            manifest["BackupKeyBag"] = b"".join(tag + struct.pack(">L", len(value)) + value for tag, value in packed)
        rows = []
        for (domain, path), data in contents.items():
            name = hashlib.sha1(f"{domain}-{path}".encode()).hexdigest()
            # iPhones often record an outdated size.
            record = {"Size": len(data) - 3, "ProtectionClass": 3}
            objects = ["$null", record]
            if password:
                data, wrapped = seal(data)
                record["EncryptionKey"] = plistlib.UID(2)
                objects.append({"NS.data": wrapped})
            (folder / name[:2]).mkdir(exist_ok=True)
            (folder / name[:2] / name).write_bytes(data)
            blob = plistlib.dumps({"$top": {"root": plistlib.UID(1)}, "$objects": objects}, fmt=plistlib.FMT_BINARY)
            rows.append(("INSERT INTO Files VALUES (?, ?, ?, 1, ?)", (name, domain, path, blob)))
        index = database(scratch / "Manifest.db",
                         "CREATE TABLE Files (fileID TEXT, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB);", rows)
        if password:
            index, manifest["ManifestKey"] = seal(index)
        (folder / "Manifest.db").write_bytes(index)
        (folder / "Manifest.plist").write_bytes(plistlib.dumps(manifest, fmt=plistlib.FMT_BINARY))
        return folder

    def export(self):
        return self.provider.export_data([DataType.MESSAGES], self.folder)[DataType.MESSAGES]

    def check_messages(self):
        root = self.folder / "iphone/messages"
        folders = sorted(path.name[:-17] for path in root.iterdir() if path.is_dir())
        self.assertEqual(folders, ["Ana Ruiz", "Trip _ 2026"])
        ana = next(root.glob("Ana Ruiz_*"))
        records = [json.loads(line) for line in (ana / "messages.jsonl").read_text().splitlines()]
        self.assertEqual([record["id"] for record in records], ["G1", "G2", "G3", "G4"])
        self.assertEqual(records[0]["name"], "Ana Ruiz")
        self.assertEqual((records[1]["from"], records[1]["text"]), ("me", "Café " + "x" * 200))
        self.assertEqual((records[2]["reply_to"], (ana / records[2]["attachments"][0]["file"]).read_bytes()), ("G1", b"picture one"))
        self.assertEqual((records[3]["reaction"], records[3]["reaction_to"]), ("like", "G1"))
        text = (ana / "messages.txt").read_text()
        self.assertIn("Ana Ruiz: Hi\n    there\n", text)
        self.assertRegex(text, r"Ana Ruiz: \[attachments/photo_\w{16}\.jpg\]Look\n")
        trip = (next(root.glob("Trip*")) / "messages.txt").read_text()
        for part in ("Ben Co: [unsent message]", "Ben Co: Two [photo.jpg, not saved]", "[named the group Trip]"):
            self.assertIn(part, trip)
        self.assertNotIn("deleted", text + trip)
        self.assertIn("Not stored on the iPhone", (root / "not-saved.txt").read_text())
        self.assertPrivate()

    def test_plain_backup(self):
        self.provider.choose(self.make_backup(self.home / "all" / "device").parent, "")
        self.assertTrue(self.provider.authenticate(), self.provider.last_error)
        self.export()
        self.check_messages()
        self.assertTrue(self.provider.notes)
        self.export()
        self.check_messages()

    def test_encrypted_backup_needs_its_password(self):
        folder = self.make_backup(self.home / "device", "correct horse")
        for password, text in (("", "is encrypted"), ("wrong", "password is wrong")):
            self.provider.choose(folder, password)
            self.assertFalse(self.provider.authenticate())
            self.assertIn(text, self.provider.last_error)
        self.provider.choose(folder, "correct horse")
        self.assertTrue(self.provider.authenticate(), self.provider.last_error)
        self.export()
        self.check_messages()

    def test_damaged_attachment_is_reported(self):
        folder = self.make_backup(self.home / "device", "correct horse")
        name = hashlib.sha1(b"MediaDomain-Library/SMS/Attachments/aa/01/photo.jpg").hexdigest()
        stored = folder / name[:2] / name
        stored.write_bytes(stored.read_bytes()[:-3])
        self.provider.choose(folder, "correct horse")
        self.assertTrue(self.provider.authenticate(), self.provider.last_error)
        with self.assertRaisesRegex(ExportError, "1 of 2 attachments"):
            self.export()
        self.assertIn("damaged", (self.folder / "iphone/messages/not-saved.txt").read_text())
        self.assertEqual(len(list(self.folder.rglob("messages.txt"))), 2)

    def test_other_folders_are_refused(self):
        for content in (None, b"not a property list"):
            if content:
                (self.home / "Manifest.plist").write_bytes(content)
            self.provider.choose(self.home, "")
            self.assertFalse(self.provider.authenticate())
            self.assertIn("Manifest.db", self.provider.last_error)

    def phone(self, *outputs):
        """Answer the iPhone tools in order."""
        answers = iter(outputs)
        return self.enterContext(unittest.mock.patch.object(iphone, "_run", side_effect=lambda *_: next(answers)))

    def test_phone_is_paired_backed_up_and_the_copy_removed(self):
        tools = self.phone((False, "no service"), (True, "UDID1"), (False, "not paired"), (False, "accept the dialog"),
                           (True, "UDID1"), (False, "not paired"), (True, "SUCCESS"), (True, "false"), (True, "Ana's iPhone"))
        shown = []
        self.assertTrue(self.provider.authenticate(shown.append), self.provider.last_error)
        self.assertEqual(self.provider.user_email, "Ana's iPhone")
        self.assertIn("USB", shown[0])
        self.assertIn("Trust", shown[1])
        self.assertEqual(tools.call_args_list[-1].args, ("idevicename", "-u", "UDID1"))

        def back_up(command, **options):
            self.assertEqual(command[:4], ["idevicebackup2", "-u", "UDID1", "backup"])
            if not self.failing:
                self.make_backup(pathlib.Path(command[4]) / "UDID1")
            process = unittest.mock.MagicMock(returncode=int(self.failing))
            process.stdout = ["[==   ]  40%\n", "ErrorCode 105: Insufficient free disk space\n", "Backup Failed\n"]
            process.__enter__.return_value = process
            return process

        self.enterContext(unittest.mock.patch("subprocess.Popen", side_effect=back_up))
        self.failing = True
        with self.assertRaisesRegex(ExportError, "Insufficient free disk space"):
            self.export()
        self.failing = False
        self.export()
        self.check_messages()
        self.assertFalse((self.folder / "iphone/unfinished-backup").exists())

    def test_phone_with_encrypted_backups_asks_first(self):
        self.phone((True, "UDID1"), (True, "SUCCESS"), (True, "true"))
        self.assertFalse(self.provider.authenticate())
        self.assertIn("backup password", self.provider.last_error)

    def test_missing_tools_are_named(self):
        self.enterContext(unittest.mock.patch("subprocess.run", side_effect=FileNotFoundError))
        self.assertFalse(self.provider.authenticate())
        self.assertIn("libimobiledevice", self.provider.last_error)


if __name__ == "__main__":
    unittest.main()
