"""Offline contracts for the iCloud Photos export."""

import base64
import json
import unittest

import data_scraper.providers.base
import data_scraper.providers.icloud_photos
import tests.fakes

DataType = data_scraper.providers.base.DataType
ExportError = data_scraper.providers.base.ExportError
photos = data_scraper.providers.icloud_photos
reply = tests.fakes.reply

SETUP = "https://setup.icloud.com/setup/ws/1"
SERVICE = "https://p42-ckdatabasews.icloud.com:443"
ROOT = SERVICE + "/database/1/com.apple.photos.cloud/production"
FILES = "https://cvws.icloud-content.com/"
COOKIES = [{"name": photos.SESSION_COOKIE, "value": '"v=2:t=secret"', "domain": ".icloud.com", "path": "/"}]
TAKEN = 1766600000000  # 2025-12-24 18:13:20 UTC


def fields(**values):
    return {name: {"value": value} for name, value in values.items()}


def resource(name, kind, size=3):
    return fields(**{f"{name}Res": {"downloadURL": f"{FILES}{kind}", "size": size}, f"{name}FileType": kind})


def photo(number, name="IMG.HEIC", original=None, **asset):
    """Return the two records of one photo."""
    original = original or f"M{number}"
    return [
        {"recordType": "CPLMaster", "recordName": original, "fields": {
            "filenameEnc": {"value": base64.b64encode(name.encode()).decode(), "type": "ENCRYPTED_BYTES"},
            **resource("resOriginal", "public.heic")}},
        {"recordType": "CPLAsset", "recordName": f"A{number}", "fields": {
            **fields(masterRef={"recordName": original}, assetDate=TAKEN, timeZoneOffset=-28800), **asset}},
    ]


class ICloudPhotosTest(tests.fakes.OfflineTest):
    def setUp(self):
        super().setUp()
        self.provider = photos.ICloudPhotosProvider()
        self.zones = {"private": ["PrimarySync"], "shared": []}
        self.lists = {}
        self.counts = {}
        self.state = "FINISHED"
        self.routes["POST", f"{SETUP}/validate"] = lambda *_: reply({
            "dsInfo": {"dsid": "123", "appleId": "me@example.invalid"},
            "webservices": {"ckdatabasews": {"url": SERVICE}}})
        for scope in ("private", "shared"):
            self.routes["POST", f"{ROOT}/{scope}/zones/list"] = lambda request, query, scope=scope: reply({
                "zones": [{"zoneID": {"zoneName": name}} for name in self.zones[scope]]
                + [{"zoneID": {"zoneName": "Other"}}, {"zoneID": {"zoneName": "PrimarySync-old"}, "deleted": True}]})
            self.routes["POST", f"{ROOT}/{scope}/records/query"] = self._query
            self.routes["POST", f"{ROOT}/{scope}/internal/records/query/batch"] = self._count
        for kind in photos._SUFFIXES:
            self.routes["GET", FILES + kind] = lambda *_: reply(b"abc")

    def names(self, *parts):
        return [name for name in super().names(*parts) if not name.endswith("photos.jsonl")]

    def _query(self, request, query):
        body = json.loads(request.body)
        if body["query"]["recordType"] == "CheckIndexingState":
            return reply({"records": [{"fields": fields(state=self.state)}]})
        rank = body["query"]["filterBy"][0]["fieldValue"]["value"]
        photo_list = self.lists.get((body["zoneID"]["zoneName"], "MasterHidden" in body["query"]["recordType"]), [])
        chosen = photo_list[rank:rank + body["resultsLimit"] // 2]
        return reply({"records": [record for pair in chosen for record in pair]})

    def _count(self, request, query):
        batch = json.loads(request.body)["batch"][0]
        key = batch["zoneID"]["zoneName"], "AssetHidden" in batch["query"]["filterBy"]["fieldValue"]["value"][0]
        count = self.counts.get(key, len(self.lists.get(key, [])))
        return reply({"batch": [{"records": [{"fields": fields(itemCount=count)}]}]})

    def login(self):
        self.assertTrue(self.provider.sign_in(COOKIES, "Agent"))

    def export(self):
        return self.provider.export_data([DataType.PHOTOS], self.folder)

    def saved(self):
        return self.names("apple", "photos")

    def test_session_is_kept_and_ended(self):
        self.login()
        self.assertEqual(self.provider.user_email, "me@example.invalid")
        self.assertEqual(self.sent[0].headers["Cookie"], 'X-APPLE-WEBAUTH-TOKEN="v=2:t=secret"')
        self.assertEqual(self.sent[-1].headers["User-Agent"], "Agent")
        again = photos.ICloudPhotosProvider()
        self.assertTrue(again.has_saved_sign_in and again.authenticate())
        again._sign_out(again._session, {})
        self.assertEqual(self.sent[-1].url, f"{SETUP}/logout")
        again.disconnect()
        self.assertEqual(self.keyring, {})

    def test_sign_in_waits_until_apple_opens_the_library(self):
        ready = self.routes["POST", f"{SETUP}/validate"]
        for answer in (reply({}, 421), reply({"hsaChallengeRequired": True, "dsInfo": {"dsid": "1"}, "webservices": {
                "ckdatabasews": {"url": SERVICE}}}), reply({"dsInfo": {"dsid": "1"}, "webservices": {}}),
                reply({"dsInfo": {"dsid": "1"}, "webservices": {"ckdatabasews": {"url": "https://example.invalid"}}})):
            self.routes["POST", f"{SETUP}/validate"] = answer
            self.assertFalse(self.provider.sign_in(COOKIES, "Agent"))
        self.assertTrue(all("example.invalid" not in request.url for request in self.sent))
        self.routes["POST", f"{SETUP}/validate"] = ready
        self.routes["POST", f"{ROOT}/private/records/query"] = lambda *_: reply({"serverErrorCode": "ACCESS_DENIED"})
        self.assertFalse(self.provider.sign_in(COOKIES, "Agent"))
        self.assertFalse(self.provider.is_authenticated)
        self.assertEqual(self.keyring, {})

    def test_every_page_and_file_is_saved_once(self):
        self.login()
        self.lists["PrimarySync", False] = [photo(number) for number in range(230)]
        self.export()
        self.assertEqual(len(self.saved()), 230)
        self.assertTrue(self.saved()[0].startswith("2025/2025-12/IMG_"))
        path = next((self.folder / "apple/photos/2025/2025-12").iterdir())
        self.assertEqual((path.read_bytes(), path.stat().st_mtime), (b"abc", TAKEN / 1000))
        self.assertPrivate()
        downloads = [request for request in self.sent if request.method == "GET"]
        self.assertEqual(len(downloads), 230)
        self.assertNotIn("Cookie", downloads[0].headers)
        self.sent.clear()
        self.export()
        self.assertFalse([request for request in self.sent if request.method == "GET"])

    def test_live_photos_edits_and_second_formats(self):
        self.login()
        live = photo(1, "Beach.HEIC", **resource("resJPEGFull", "public.jpeg"),
                     **resource("resVidFull", "com.apple.quicktime-movie"))
        live[0]["fields"].update({**resource("resOriginalVidCompl", "com.apple.quicktime-movie"),
                                  **resource("resOriginalAlt", "com.adobe.raw-image")})
        self.lists["PrimarySync", False] = [live]
        self.export()
        endings = sorted(name.split("Beach_")[1][16:] for name in self.saved())
        self.assertEqual(endings, [".DNG", ".HEIC", ".MOV", "_edited.JPG", "_edited.MOV"])
        live[1]["fields"].update(resource("resJPEGFull", "public.jpeg", 4))
        self.routes["GET", FILES + "public.jpeg"] = lambda *_: reply(b"new!")
        self.export()
        self.assertEqual(next(self.folder.rglob("*_edited.JPG")).read_bytes(), b"new!")

    def test_duplicates_across_pages_share_an_original(self):
        self.login()
        pages = [photo(number) for number in range(100)]
        self.lists["PrimarySync", False] = [*pages, photo(100, original="M99")[1:]]
        self.export()
        self.assertEqual(len(self.saved()), 101)

    def test_hidden_and_shared_libraries_have_their_own_folders(self):
        self.zones = {"private": ["SharedSync-1", "PrimarySync"], "shared": ["SharedSync-2"]}
        self.login()
        self.lists = {("PrimarySync", True): [photo(1)], ("SharedSync-1", False): [photo(2)],
                      ("SharedSync-2", False): [photo(3)]}
        self.export()
        self.assertEqual({name.split("/2025")[0] for name in self.saved()}, {"hidden", "shared library", "shared library 2"})

    def test_missing_photos_are_never_silent(self):
        self.login()
        self.lists["PrimarySync", False] = [photo(1), photo(2, "Lost.HEIC", **resource("resJPEGFull", "public.png")),
                                            photo(3)[1:]]
        self.counts["PrimarySync", False] = 5
        self.state = "RUNNING"
        self.routes["GET", FILES + "public.png"] = lambda *_: reply(b"", 404)
        with self.assertRaisesRegex(ExportError, "2 of 3 photos"):
            self.export()
        report = (self.folder / "apple/photos/not-saved.txt").read_text()
        for text in ("Lost_", "did not send the original", "counts 5 photos but listed 3", "still indexing"):
            self.assertIn(text, report)

    def test_index_lists_local_times(self):
        self.login()
        self.lists["PrimarySync", False] = [photo(1), photo(2, **fields(timeZoneOffset=3600))]
        self.lists["PrimarySync", True] = [photo(3)]
        for _ in range(2):
            self.export()
        rows = [json.loads(line) for line in (self.folder / "apple/photos/photos.jsonl").read_text().splitlines()]
        self.assertEqual([(row["folder"], row["taken"]) for row in rows], [
            ("", "2025-12-24T10:13:20-08:00"), ("", "2025-12-24T19:13:20+01:00"), ("hidden", "2025-12-24T10:13:20-08:00")])
        self.assertTrue(any(rows[0]["id"] in name for name in self.names("apple/photos")))

    def test_a_list_that_breaks_off_is_not_complete(self):
        self.login()
        self.lists["PrimarySync", False] = [photo(number) for number in range(100)]
        self.counts["PrimarySync", False] = 101
        self.export()
        self.assertIn("counts 101", (self.folder / "apple/photos/not-saved.txt").read_text())
        self.counts["PrimarySync", False] = 5000
        with self.assertRaisesRegex(ExportError, "only 100 of 5000"):
            self.export()

    def test_expired_session_stops_the_export(self):
        self.login()
        self.routes["POST", f"{ROOT}/private/zones/list"] = lambda *_: reply({}, 421)
        with self.assertRaisesRegex(ExportError, "expired"):
            self.export()

    def test_files_come_only_from_apple(self):
        self.login()
        bad = photo(1)
        bad[0]["fields"]["resOriginalRes"]["value"]["downloadURL"] = "https://icloud-content.com.example.invalid/x"
        self.lists["PrimarySync", False] = [bad]
        with self.assertRaises(ExportError):
            self.export()
        self.assertFalse([request for request in self.sent if request.method == "GET"])


if __name__ == "__main__":
    unittest.main()
