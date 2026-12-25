"""iCloud Photos export through the web service behind icloud.com.

Apple has no photo library interface for other apps. The person signs in on
Apple's own page, and this module continues that web session.
"""

import base64
import datetime
import json
import logging
import os
import pathlib
import threading
import time
import urllib.parse
import uuid

import requests

import data_scraper.providers.base
import data_scraper.utils.files
import data_scraper.utils.http
import data_scraper.utils.storage

log = logging.getLogger(__name__)

DataType = data_scraper.providers.base.DataType
ExportError = data_scraper.providers.base.ExportError
ExportProgress = data_scraper.providers.base.ExportProgress
ItemError = data_scraper.utils.http.ItemError

SIGN_IN_URL = "https://www.icloud.com/photos/"
SESSION_COOKIE = "X-APPLE-WEBAUTH-TOKEN"

_SETUP = "https://setup.icloud.com/setup/ws/1"
_DATABASE = "/database/1/com.apple.photos.cloud/production"
_DOWNLOAD_DOMAINS = (".icloud.com", ".icloud-content.com")
_EXPIRED = (401, 403, 421, 450)
_PAGE = 100
# Download addresses expire, so a slow page is listed again before they do.
_PAGE_SECONDS = 1800
_COMPLETE = 0.99

# Folder, index of photos with their files, and the name of its counter.
_LISTS = (
    ("", "CPLAssetAndMasterByAssetDateWithoutHiddenOrDeleted", "CPLAssetByAssetDateWithoutHiddenOrDeleted"),
    ("hidden", "CPLAssetAndMasterHiddenByAssetDate", "CPLAssetHiddenByAssetDate"),
)
_ORIGINALS = ("resOriginal", "resOriginalAlt", "resOriginalVidCompl")
_EDITS = ("resJPEGFull", "resVidFull")
_FIELDS = [
    "recordName", "recordType", "masterRef", "assetDate", "timeZoneOffset", "filenameEnc",
    *(name + part for name in _ORIGINALS + _EDITS for part in ("Res", "FileType")),
]
_SUFFIXES = {
    "public.heic": ".HEIC", "public.heif": ".HEIF", "public.jpeg": ".JPG", "public.png": ".PNG",
    "public.jpeg-xl": ".JXL", "com.compuserve.gif": ".GIF", "public.tiff": ".TIFF", "org.webmproject.webp": ".WEBP",
    "com.apple.quicktime-movie": ".MOV", "public.mpeg-4": ".MP4", "com.apple.m4v-video": ".M4V",
    "com.adobe.raw-image": ".DNG", "com.canon.cr2-raw-image": ".CR2", "com.canon.cr3-raw-image": ".CR3",
    "com.canon.crw-raw-image": ".CRW", "com.sony.arw-raw-image": ".ARW", "com.fuji.raw-image": ".RAF",
    "com.panasonic.rw2-raw-image": ".RW2", "com.nikon.raw-image": ".NEF", "com.nikon.nrw-raw-image": ".NRW",
    "com.pentax.raw-image": ".PEF", "com.olympus.raw-image": ".ORF", "com.olympus.or-raw-image": ".ORF",
}


def _value(fields: dict, name: str):
    return (fields.get(name) or {}).get("value")


def _file_name(fields: dict) -> str | None:
    """Return the camera's file name, which Apple sends as base64 or as plain text."""
    name = _value(fields, "filenameEnc")
    if not isinstance(name, str) or fields["filenameEnc"].get("type") == "STRING":
        return name
    try:
        return base64.b64decode(name, validate=True).decode()
    except ValueError:
        return name


def _taken(fields: dict) -> datetime.datetime | None:
    """Return the local time at which the photo was taken."""
    try:
        return datetime.datetime(1970, 1, 1) + datetime.timedelta(
            milliseconds=_value(fields, "assetDate"), seconds=_value(fields, "timeZoneOffset") or 0)
    except (TypeError, OverflowError):
        return None


class ICloudPhotosProvider(data_scraper.providers.base.BaseProvider):
    name = "iCloud Photos"
    icon_name = "image-x-generic-symbolic"
    key = "icloud-photos"
    experimental = True
    supported_data_types = [DataType.PHOTOS]

    def __init__(self):
        super().__init__()
        self._http = None
        self._session = None
        self._root = ""
        self._params = {}
        self._zones = []

    # -- Sign-in --

    @property
    def has_saved_sign_in(self) -> bool:
        return bool((data_scraper.utils.storage.load_token("icloud-photos") or {}).get("cookies"))

    def authenticate(self, progress=lambda message: None) -> bool:
        """Continue the web session kept in the desktop keyring."""
        saved = data_scraper.utils.storage.load_token("icloud-photos") or {}
        if saved.get("cookies") and self.sign_in(saved["cookies"], saved.get("agent") or ""):
            return True
        return False

    def sign_in(self, cookies: list[dict], agent: str) -> bool:
        """Adopt a web session. Returns False while Apple's page still needs the person."""
        session = requests.Session()
        session.headers.update({
            "Origin": "https://www.icloud.com", "Referer": "https://www.icloud.com/",
            "Content-Type": "text/plain", "User-Agent": agent,
        })
        for cookie in cookies:
            session.cookies.set(cookie["name"], cookie["value"], domain=cookie["domain"], path=cookie["path"], secure=True)
        self._session = session
        self._http = data_scraper.utils.http.Client("iCloud", session)
        self._params = {"clientBuildNumber": "2534Project66", "clientMasteringNumber": "2534B22",
                        "clientId": str(uuid.uuid4())}
        try:
            account = self._http.json(f"{_SETUP}/validate", "POST", params=self._params, data="null")
            service = (account.get("webservices") or {}).get("ckdatabasews") or {}
            if account.get("hsaChallengeRequired") or not service.get("url"):
                return False
            person = account["dsInfo"]
            self._params["dsid"] = person["dsid"]
            self._root = self._trusted(service["url"]) + _DATABASE
            # Accounts with Advanced Data Protection answer only after approval on a device.
            self._zones = self._photo_zones()
            self._indexing(*self._zones[0])
        except (ExportError, KeyError, IndexError) as exc:
            log.info("The iCloud session is not ready (%s)", type(exc).__name__)
            return False
        data_scraper.utils.storage.store_token("icloud-photos", {"agent": agent, "cookies": [
            {"name": cookie.name, "value": cookie.value, "domain": cookie.domain, "path": cookie.path}
            for cookie in session.cookies]})
        self._user_email = person.get("appleId") or person.get("primaryEmail")
        self._authenticated = True
        return True

    def disconnect(self) -> None:
        if self._authenticated or self.authenticate():
            threading.Thread(target=self._sign_out, args=(self._session, dict(self._params))).start()
        super().disconnect()
        self._http = self._session = None
        data_scraper.utils.storage.delete_token("icloud-photos")

    @staticmethod
    def _sign_out(session, params) -> None:
        try:
            session.post(f"{_SETUP}/logout", params=params, timeout=30,
                         data=json.dumps({"trustBrowser": False, "allBrowsers": False}))
        except requests.RequestException:
            log.info("iCloud did not confirm the sign-out")

    # -- Requests --

    @staticmethod
    def _trusted(url: str) -> str:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or not (parts.hostname or "").endswith(_DOWNLOAD_DOMAINS):
            raise ItemError("iCloud sent no usable address")
        return url

    def _ask(self, path: str, body: dict) -> dict:
        params = {**self._params, "remapEnums": "true", "getCurrentSyncToken": "true"}
        try:
            reply = self._http.json(self._root + path, "POST", params=params, data=json.dumps(body))
        except ItemError as exc:
            if exc.status in _EXPIRED:
                raise ExportError("Your iCloud sign-in expired. Disconnect, connect again and export again.") from None
            raise
        for part in (reply, *(reply.get("records") or [])):
            if part.get("serverErrorCode"):
                raise ItemError(f"iCloud answered {part['serverErrorCode']}")
        return reply

    def _photo_zones(self) -> list[tuple[str, dict]]:
        """Return the person's own library first, then shared libraries."""
        zones = []
        for scope in ("private", "shared"):
            for zone in self._ask(f"/{scope}/zones/list", {}).get("zones") or []:
                identity = zone.get("zoneID") or {}
                if not zone.get("deleted") and identity.get("zoneName", "").startswith(("PrimarySync", "SharedSync-")):
                    zones.append((scope, identity))
        return sorted(zones, key=lambda zone: zone[1]["zoneName"].startswith("SharedSync-"))

    def _indexing(self, scope: str, zone: dict) -> bool:
        """Return whether Apple is still preparing the list of photos."""
        reply = self._ask(f"/{scope}/records/query", {"query": {"recordType": "CheckIndexingState"}, "zoneID": zone})
        return _value(reply["records"][0]["fields"], "state") != "FINISHED"

    def _count(self, scope: str, zone: dict, counter: str) -> int:
        query = {"recordType": "HyperionIndexCountLookup", "filterBy": {
            "fieldName": "indexCountID", "comparator": "IN", "fieldValue": {"type": "STRING_LIST", "value": [counter]}}}
        try:
            reply = self._ask(f"/{scope}/internal/records/query/batch", {
                "batch": [{"resultsLimit": 1, "query": query, "zoneWide": True, "zoneID": zone}]})
            return int(_value(reply["batch"][0]["records"][0]["fields"], "itemCount"))
        except (ItemError, KeyError, IndexError, TypeError, ValueError):
            return 0

    def _page(self, scope: str, zone: dict, index: str, rank: int) -> list[dict]:
        def equals(name, kind, value):
            return {"fieldName": name, "comparator": "EQUALS", "fieldValue": {"type": kind, "value": value}}
        return self._ask(f"/{scope}/records/query", {
            "query": {"recordType": index,
                      "filterBy": [equals("startRank", "INT64", rank), equals("direction", "STRING", "ASCENDING")]},
            # Every photo is two records.
            "resultsLimit": _PAGE * 2, "desiredKeys": _FIELDS, "zoneID": zone,
        }).get("records") or []

    # -- Export --

    def _exporters(self):
        return {DataType.PHOTOS: self._export_photos}

    def _export_photos(self, dest_dir, progress_cb):
        files = data_scraper.utils.files
        folder = files.private_folder(dest_dir, "apple", "photos")
        report = files.Report(self, folder, "photos")
        progress_cb(ExportProgress(DataType.PHOTOS, 0, 0, "Reading the photo library…"))
        plan, shared = [], 0
        for scope, zone in self._photo_zones():
            place = ""
            if zone["zoneName"].startswith("SharedSync-"):
                shared += 1
                place = "shared library" if shared == 1 else f"shared library {shared}"
            if self._indexing(scope, zone):
                report.skipped("Recent photos", "Apple is still indexing this library. Export again later")
            for part, index, counter in _LISTS:
                count = self._count(scope, zone, counter)
                # Shared libraries do not always have a list of hidden photos.
                if count or not (place and part):
                    plan.append((scope, zone, index, pathlib.PurePath(place, part), count))
        expected = sum(count for *_, count in plan)
        done = 0
        index_file = folder / "photos.jsonl"
        files.write(index_file, b"")
        for scope, zone, index, place, count in plan:
            listed = 0
            for asset, original in self._photos(scope, zone, index):
                listed += 1
                self._save(asset, original, folder, place, report)
                self._note(index_file, asset, place)
                progress_cb(ExportProgress(DataType.PHOTOS, min(done + listed, expected), expected,
                                           f"Saved {done + listed} of {max(expected, done + listed)} photos"))
            done += listed
            if listed < count:
                report.skipped(" ".join(place.parts) or "library", f"Apple counts {count} photos but listed {listed}")
        report.finish(done)
        # The counter can be slightly behind, but a large gap means that the list broke off.
        if done < expected * _COMPLETE:
            raise ExportError(f"Apple listed only {done} of {expected} photos. Export again to continue.")
        return folder

    @staticmethod
    def _note(index_file: pathlib.Path, asset: dict, place: pathlib.PurePath) -> None:
        """Add a photo to the index. File times can't hold the time zone in which it was taken."""
        taken = _taken(asset["fields"])
        zone = datetime.timezone(datetime.timedelta(seconds=_value(asset["fields"], "timeZoneOffset") or 0))
        with open(index_file, "a") as output:
            output.write(json.dumps({
                "id": data_scraper.utils.files.short_id(asset["recordName"]), "folder": "" if place == pathlib.PurePath() else str(place),
                "taken": taken and taken.replace(tzinfo=zone).isoformat(timespec="seconds")}) + "\n")

    def _photos(self, scope: str, zone: dict, index: str):
        """Yield each photo with the record that holds its original files."""
        rank, seen, originals = 0, set(), {}
        while True:
            listed = time.monotonic()
            records = self._page(scope, zone, index, rank)
            # Duplicated photos share one original, which can be on the page before.
            earlier = originals
            originals = {record["recordName"]: record for record in records if record.get("recordType") == "CPLMaster"}
            assets = [record for record in records if record.get("recordType") == "CPLAsset"]
            if all(asset["recordName"] in seen for asset in assets):
                return
            for asset in assets:
                rank += 1
                if asset["recordName"] in seen:
                    continue
                seen.add(asset["recordName"])
                original = (_value(asset["fields"], "masterRef") or {}).get("recordName")
                yield asset, originals.get(original) or earlier.get(original)
                if time.monotonic() - listed > _PAGE_SECONDS:
                    break

    def _save(self, asset: dict, original: dict | None, folder, place, report) -> None:
        """Save the original, its Live Photo video or second format, and the edited version."""
        files = data_scraper.utils.files
        edits, originals = asset["fields"], (original or {}).get("fields") or {}
        name = files.safe_name(_file_name(originals), "photo")
        stem, suffix = os.path.splitext(name)
        key = files.short_id(asset["recordName"])
        taken = _taken(edits)
        target_dir = files.private_folder(folder, place, *((f"{taken:%Y}", f"{taken:%Y-%m}") if taken else ("undated",)))
        names = files.Names()
        if not _value(originals, "resOriginalRes"):
            report.failed(name, "Apple did not send the original file")
        for fields, kind in [(originals, kind) for kind in _ORIGINALS] + [(edits, kind) for kind in _EDITS]:
            source = _value(fields, kind + "Res")
            if not source:
                continue
            ending = suffix if kind == "resOriginal" and suffix else _SUFFIXES.get(_value(fields, kind + "FileType"), ".bin")
            mark = "_edited" if fields is edits else ""
            target = target_dir / names.claim(pathlib.PurePath(f"{stem}_{key}{mark}{ending}"))
            size = source.get("size")
            if target.exists() and size in (None, target.stat().st_size):
                continue
            try:
                self._http.download(self._trusted(source.get("downloadURL") or ""), target, size)
            except ItemError as exc:
                report.failed(target.name, exc)
                continue
            if taken:
                stamp = taken.replace(tzinfo=datetime.timezone.utc).timestamp() - (_value(edits, "timeZoneOffset") or 0)
                os.utime(target, (stamp, stamp))
