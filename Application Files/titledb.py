"""Names and Art for the Library's games, from the eShop's listings in borntohonk/titledb.

Adapted from NX Play's ArtworkStore (Packages/NXPlayKit/Sources/NXPlayKit/Model/Artwork.swift
in varyform/nx-native-wrapper; MIT, see THIRD-PARTY-NOTICES): the same choice when a title is
listed twice, and images from Nintendo's CDN only.

The list is borntohonk/titledb's US.en.json.zst (MIT), a fork of blawar/titledb, which NX Play
used, with the same entries (`id`, `name`, `iconUrl`, `nsuId`): blawar's skips Switch 2
games, and the fork lists them, updated weekly (changed in 0.1.11, for Ocarina of Time,
whose .nup carries no icon of its own). It was US.en.json until 2026-12-21.

The list (22 MB, about 100 MB unpacked) is fetched only when a game appears that the saved
index doesn't know. It's unpacked as a stream, with backports.zstd, and read one entry at a
time: parsed whole, it took 650 MB. Only the Library's titles are kept, in index.json, which
names the list they came from. A title the list lacks, or has without an image, is asked about
again once the index is a week old, as new games are added, or at once when the index came from
another list. So is one whose image won't download, whose address may have changed. Each game's
Art, the eShop's 1024×1024 icon, is downloaded once and kept.

A download that failed, the list's or an image's, is tried again at once when a game is added
(a title ID this launch hasn't asked about) or a Build of a game without Art starts, and
otherwise at most every 15 minutes: the Library asks at every scan, every 2 seconds.

Downloads go through /usr/bin/curl, which uses the system's certificates (the bundled
Python has none of its own).
"""

import io
import json
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from backports import zstd

import library

log = logging.getLogger("switchplayer")

LIST_URL = "https://raw.githubusercontent.com/borntohonk/titledb/master/US.en.json.zst"
IMAGE_HOST = "img-eshop.cdn.nintendo.net"  # the list is third-party data: images only from here
MISSING_LIFETIME = 7 * 86400
RETRY_AFTER = 15 * 60  # seconds a failed download waits, unless a game is added or a Build asks
# What a damaged list may cost, in characters: an entry that never ends would be read into memory
# with everything after it, and a few KB can unpack to gigabytes. The real list has 100 million.
ENTRY_LIMIT = 8 << 20
LIST_LIMIT = 500_000_000


class DownloadFailed(Exception):
    """A download didn't arrive. The message is why, in a few words: "HTTP 404"."""


def clean_name(name):
    """The eShop's name without its trademark signs: 'The Legend of Zelda™: Echoes of Wisdom'
    → 'The Legend of Zelda: Echoes of Wisdom'."""
    if not isinstance(name, str):
        return None
    name = re.sub(r"\s+", " ", re.sub(r"[™®©]", "", name)).strip()
    return name or None


def entries(stream, chunk=1 << 20):
    """(key, value) for each member of the JSON object in a binary stream, one at a time, so
    the whole list is never in memory. It reads on to the stream's end after the last one: a
    compressed list cut short or damaged there is only found out then. Raises ValueError for one
    that isn't such an object, or is over ENTRY_LIMIT or LIST_LIMIT."""
    decoder = json.JSONDecoder()
    blank = re.compile(r"[ \t\r\n]*")
    text = io.TextIOWrapper(stream, encoding="utf-8")
    buf, pos, eof, total = "", 0, False, 0

    def fill():
        nonlocal buf, pos, eof, total
        data = text.read(chunk)
        eof = not data
        total += len(data)
        if total > LIST_LIMIT:
            raise ValueError(f"it's over {LIST_LIMIT // 1_000_000} MB unpacked")
        buf, pos = buf[pos:] + data, 0

    def skip():  # whitespace, reading on at the end of the buffer
        nonlocal pos
        while True:
            pos = blank.match(buf, pos).end()
            if pos < len(buf) or eof:
                return
            fill()

    def value():
        nonlocal pos
        while True:
            try:
                v, pos = decoder.raw_decode(buf, pos)
                return v
            except json.JSONDecodeError:
                if eof:
                    raise
                if len(buf) - pos > ENTRY_LIMIT:
                    raise ValueError(f"an entry is damaged, or over {ENTRY_LIMIT >> 20} MB") from None
                fill()  # the value runs past the buffer

    def expect(chars):
        nonlocal pos
        skip()
        if pos >= len(buf) or buf[pos] not in chars:
            raise ValueError(f"expected one of {chars!r} in the title list")
        pos += 1
        return buf[pos - 1]

    fill()
    expect("{")
    skip()
    more = not buf.startswith("}", pos)
    while more:
        skip()
        key = value()
        expect(":")
        skip()
        yield key, value()
        more = expect(",}") == ","
    while not eof:
        pos = len(buf)
        fill()


def titles_in(stream, wanted):
    """{title ID: {"name", "icon"}} for the wanted titles. A title listed twice takes its lowest
    nsuId's entry (the original listing, not a later edition's), the same one every time."""
    found = {}
    for nsu_id, entry in entries(stream):
        if not isinstance(entry, dict):
            continue
        tid = str(entry.get("id") or "").upper()
        if tid not in wanted:
            continue
        key = (len(str(nsu_id)), str(nsu_id))  # nsuIds are numbers written as text
        if tid in found and found[tid][0] <= key:
            continue
        icon = entry.get("iconUrl")
        found[tid] = (key, {"name": clean_name(entry.get("name")),
                            "icon": icon if isinstance(icon, str) and icon.strip() else None})
    return {tid: info for tid, (_, info) in found.items()}


def allowed_image(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and parts.hostname == IMAGE_HOST


def curl(url, output, max_time):
    """Downloads `url` to `output`, or raises DownloadFailed. A server that doesn't answer in 15
    seconds, or sends next to nothing for 30, has failed: other lookups wait for this one."""
    try:
        result = subprocess.run(
            ["/usr/bin/curl", "--silent", "--show-error", "--location", "--compressed", "--proto", "=https", "--proto-redir", "=https",
             "--connect-timeout", "15", "--speed-limit", "1000", "--speed-time", "30",
             "--max-time", str(max_time), "--output", str(output), "--write-out", "%{http_code}", url],
            capture_output=True, text=True, timeout=max_time + 10)
    except subprocess.TimeoutExpired:
        raise DownloadFailed(f"it took longer than {max_time} seconds") from None
    except OSError as e:
        raise DownloadFailed(f"couldn't run curl: {e.strerror}") from None
    if result.returncode != 0:
        why = re.sub(r"^curl: \(\d+\) ", "", " ".join(result.stderr.split()))
        raise DownloadFailed(why or f"curl ended with exit code {result.returncode}")
    if result.stdout.strip() != "200":
        raise DownloadFailed(f"HTTP {result.stdout.strip()}")


def reason(error):
    """An exception in a few words, for the log: for one from macOS, without its file's path."""
    return (isinstance(error, OSError) and error.strerror) or str(error) or type(error).__name__


class TitleDB:
    """The names and art kept in `folder` (index.json, art/<title ID>.jpg). `download(url, output,
    max_time)` raises DownloadFailed when it can't."""

    def __init__(self, folder, list_url=LIST_URL, download=curl, clock=time.monotonic):
        self.folder = Path(folder)
        self.art_folder = self.folder / "art"
        self._list_url = list_url
        self._download = download
        self._clock = clock
        self._asked = set()  # title IDs this launch has asked about
        # The downloads whose last try failed, as (when, why): the list's, and each title's image.
        self._list_failed = None
        self._images_failed = {}
        self._lock = threading.Lock()

    def _load(self):
        try:
            with open(self.folder / "index.json", encoding="utf-8") as f:
                index = json.load(f)
        except (OSError, ValueError):
            index = None
        if not isinstance(index, dict):
            return {"fetched": 0, "titles": {}, "missing": [], "list": self._list_url}
        titles = index.get("titles") if isinstance(index.get("titles"), dict) else {}
        missing = index.get("missing") if isinstance(index.get("missing"), list) else []
        fetched = index.get("fetched") if isinstance(index.get("fetched"), (int, float)) else 0
        if index.get("list") != self._list_url:
            missing = []  # what another list lacked, this one may have: asked about again at once
        return {"fetched": fetched, "titles": {k: v for k, v in titles.items() if isinstance(v, dict)},
                "missing": [m for m in missing if isinstance(m, str)], "list": self._list_url}

    def _save(self, index):
        self.folder.mkdir(parents=True, exist_ok=True)
        part = self.folder / "index.json.partial"
        part.write_text(json.dumps(index, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(part, self.folder / "index.json")

    def name(self, tid):
        """The eShop's name for a title, if the saved index has one."""
        info = self._load()["titles"].get(tid)
        return info.get("name") if info else None

    def art(self, tid):
        """The title's art on disk, if it's been downloaded."""
        path = self.art_folder / f"{tid}.jpg"
        return path if tid and path.is_file() else None

    @staticmethod
    def _stale(index):
        return time.time() - index["fetched"] > MISSING_LIFETIME

    def _lacks(self, index, tid):
        """Why the downloaded list can't give a title's art, or None when it can or may."""
        info = index["titles"].get(tid)
        if self._stale(index) or (info and info.get("icon")):
            return None
        if info:
            return "the eShop title list has no image for this game"
        return "the eShop title list doesn't have this game" if tid in index["missing"] else None

    def _wants_list(self, index, tid):
        """Whether the list may have something the index doesn't: a title it hasn't asked about, or,
        once it's a week old, art for one without any that the list lacked, had without an image, or
        had with an address that fails."""
        info = index["titles"].get(tid)
        if not self._stale(index):
            return info is None and tid not in index["missing"]
        return info is None or (not self.art(tid) and (not info.get("icon") or tid in self._images_failed))

    def lacks_art(self, tid):
        """Whether the downloaded list is known to have no art for a title, so that looking it up
        again now would change nothing."""
        return self._lacks(self._load(), tid.upper()) is not None

    def no_art_reason(self, tid):
        """Why a title has no art, for the Build log: what the list lacks, or the download that failed."""
        tid = tid.upper()
        failed = self._images_failed.get(tid) or self._list_failed
        return self._lacks(self._load(), tid) or (failed[1] if failed else "it couldn't be looked up")

    def update(self, tids, at_once=False):
        """Looks up the titles the index doesn't know yet and downloads the art they lack. What
        failed within RETRY_AFTER is left alone, unless a title is new to this launch or the
        caller wants it `at_once` (a Build). Slow (the list, then each image): run it off the
        main thread. Returns the title IDs whose name or art is new."""
        tids = sorted({t.upper() for t in tids if library.is_title_id(t)})
        called = self._clock()
        with self._lock:
            added = not self._asked.issuperset(tids)
            self._asked.update(tids)

            def due(failed):
                """Whether to try a download now, by its last failure. One that failed while this
                call waited for its turn has just answered it, `at_once` or not."""
                return (failed is None or added or (at_once and failed[0] <= called)
                        or self._clock() - failed[0] >= RETRY_AFTER)

            index = self._load()
            changed = set()
            if any(self._wants_list(index, t) for t in tids) and due(self._list_failed):
                # Everything asked about so far, not only `tids`: a Build asks about its own game
                # alone, and the others shouldn't need the list again.
                fetched = self._fetch_list(self._asked | set(index["titles"]) | set(index["missing"]))
                if fetched is not None:
                    changed |= {t for t, info in fetched["titles"].items() if info != index["titles"].get(t)}
                    for tid in changed:
                        self._images_failed.pop(tid, None)  # what failed may be an address it no longer has
                    index = fetched
            for tid in tids:
                icon = (index["titles"].get(tid) or {}).get("icon")
                if icon and not self.art(tid) and due(self._images_failed.get(tid)) and self._fetch_image(icon, tid):
                    changed.add(tid)
            return changed

    def _fetch_list(self, wanted):
        """Downloads the list and saves the index of the `wanted` titles. Returns the index, or None
        after a failure of any kind, which is logged and remembered: one that got away would have
        every scan download the list again. (A .zst that's cut short raises EOFError, a damaged one
        zstd.ZstdError; neither is an OSError or ValueError.)"""
        download = self.folder / "US.en.json.zst.download"
        doing = "save"
        try:
            log.info("Downloading the eShop title list for %d games", len(wanted))
            self.folder.mkdir(parents=True, exist_ok=True)
            doing = "download"
            self._download(self._list_url, download, 600)
            doing = "read"
            with zstd.open(download, "rb") as f:
                found = titles_in(f, wanted)
            log.info("The title list has %d of them", len(found))
            doing = "save"
            index = {"fetched": time.time(), "titles": found, "missing": sorted(wanted - set(found)), "list": self._list_url}
            self._save(index)
        except Exception as e:
            why = f"couldn't {doing} the eShop title list ({reason(e)})"
            log.warning("Art: %s", why)
            self._list_failed = (self._clock(), why)
            return None
        finally:
            download.unlink(missing_ok=True)  # only the Library's titles are kept
        self._list_failed = None
        return index

    def _fetch_image(self, url, tid):
        """Downloads a title's art. False after a failure of any kind, logged and remembered as the
        list's are."""
        part = self.art_folder / f"{tid}.jpg.partial"
        try:
            if not allowed_image(url):
                raise DownloadFailed(f"it's outside Nintendo's CDN: {url}")
            self.art_folder.mkdir(parents=True, exist_ok=True)
            self._download(url, part, 60)
            with open(part, "rb") as f:
                if f.read(3) != b"\xff\xd8\xff":  # a JPEG, not an error page
                    raise DownloadFailed("what came isn't a JPEG")
            os.replace(part, self.art_folder / f"{tid}.jpg")
        except Exception as e:
            why = f"couldn't {'save' if isinstance(e, OSError) else 'download'} its image ({reason(e)})"
            log.warning("Art for %s: %s", tid, why)
            self._images_failed[tid] = (self._clock(), why)
            return False
        finally:
            part.unlink(missing_ok=True)
        self._images_failed.pop(tid, None)
        return True
