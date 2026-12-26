import io
import json
import os
import subprocess
import threading
import time

import pytest
from backports import zstd

import titledb

ZELDA, RHYTHM, MARIO = "01008CF01BAAC000", "0100D9F01D474000", "0100965017338000"
JPEG = b"\xff\xd8\xff\xe0 not really a picture"

# titledb's shape: {nsuId: entry}, pretty-printed, a title listed twice (a later edition has a
# higher nsuId), entries without an id, and a non-ASCII name.
LIST = {
    "70010000096825": {"id": MARIO, "name": "Super Mario Party™ Jamboree – Nintendo Switch™ 2 Edition + Jamboree TV",
                       "iconUrl": "https://img-eshop.cdn.nintendo.net/i/edition.jpg"},
    "70010000084608": {"id": MARIO, "name": "Super Mario Party™ Jamboree", "iconUrl": "https://img-eshop.cdn.nintendo.net/i/mario.jpg"},
    "70010000083001": {"id": ZELDA, "name": "The Legend of Zelda™: Echoes of Wisdom", "iconUrl": "https://img-eshop.cdn.nintendo.net/i/zelda.jpg",
                       "screenshots": ["a", "b"], "nested": {"deep": [1, {"x": "}{,:"}]}},
    "70010000000001": {"id": None, "name": "No ID"},
    "70010000000002": {"name": "ポケモン"},
    "70010000090000": {"id": RHYTHM.lower(), "name": "  Rhythm Heaven®  Groove ", "iconUrl": "http://img-eshop.cdn.nintendo.net/i/rhythm.jpg"},
}


def stream(obj, indent=4):
    return io.BytesIO(json.dumps(obj, indent=indent, ensure_ascii=False).encode("utf-8"))


@pytest.mark.parametrize("chunk", [1, 7, 64, 1 << 20])
@pytest.mark.parametrize("indent", [None, 4])
def test_reads_every_entry_across_buffer_boundaries(chunk, indent):
    got = list(titledb.entries(stream(LIST, indent), chunk=chunk))
    assert got == list(LIST.items())


def test_empty_and_broken_lists():
    assert list(titledb.entries(io.BytesIO(b" { } "))) == []
    with pytest.raises(ValueError):
        list(titledb.entries(io.BytesIO(b"[1, 2]")))
    with pytest.raises(ValueError):
        list(titledb.entries(io.BytesIO(b'{"a": {"id": "x"'), chunk=4))


def test_keeps_the_original_listing_and_cleans_names():
    found = titledb.titles_in(stream(LIST), {ZELDA, RHYTHM, MARIO, "0100000000010000"})
    assert found[MARIO] == {"name": "Super Mario Party Jamboree", "icon": "https://img-eshop.cdn.nintendo.net/i/mario.jpg"}
    assert found[ZELDA]["name"] == "The Legend of Zelda: Echoes of Wisdom"
    assert found[RHYTHM]["name"] == "Rhythm Heaven Groove"  # the list's lower-case id, matched
    assert "0100000000010000" not in found


def test_images_only_from_nintendos_cdn_over_https():
    assert titledb.allowed_image("https://img-eshop.cdn.nintendo.net/i/x.jpg")
    assert not titledb.allowed_image("http://img-eshop.cdn.nintendo.net/i/x.jpg")
    assert not titledb.allowed_image("https://img-eshop.cdn.nintendo.net.example.com/i/x.jpg")
    assert not titledb.allowed_image("https://example.com/i/x.jpg")
    assert not titledb.allowed_image("file:///etc/passwd")


class FakeNet:
    """Serves the list (compressed, as titledb's is) and images from memory, counting downloads."""

    def __init__(self, listing=LIST, images=None):
        self.listing, self.images, self.calls = listing, images or {}, []

    def __call__(self, url, output, max_time):
        self.calls.append(url)
        if url == titledb.LIST_URL:
            if self.listing is None:
                raise titledb.DownloadFailed("HTTP 404")
            output.write_bytes(self.listing if isinstance(self.listing, bytes) else compressed(self.listing))
        elif url in self.images:
            output.write_bytes(self.images[url])
        else:
            raise titledb.DownloadFailed("HTTP 403")

    @property
    def lists(self):
        """How many times the list was downloaded."""
        return self.calls.count(titledb.LIST_URL)


def aged(folder, seconds):
    """Makes the saved index this many seconds old."""
    index = json.loads((folder / "index.json").read_text())
    index["fetched"] = time.time() - seconds
    (folder / "index.json").write_text(json.dumps(index))


DAY = 86400


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def compressed(listing):
    return zstd.compress(json.dumps(listing, indent=4).encode(), options={zstd.CompressionParameter.checksum_flag: 1})


def test_downloads_names_and_art_once(tmp_path):
    net = FakeNet(images={"https://img-eshop.cdn.nintendo.net/i/mario.jpg": JPEG,
                          "https://img-eshop.cdn.nintendo.net/i/zelda.jpg": JPEG})
    db = titledb.TitleDB(tmp_path, download=net)
    assert db.update([MARIO, ZELDA]) == {MARIO, ZELDA}
    assert db.name(MARIO) == "Super Mario Party Jamboree"
    assert db.art(MARIO).read_bytes() == JPEG
    assert not list(tmp_path.glob("*.download"))  # only the Library's titles are kept
    assert net.calls.count(titledb.LIST_URL) == 1

    again = titledb.TitleDB(tmp_path, download=net)  # the next launch
    assert again.update([MARIO, ZELDA]) == set()
    assert net.calls.count(titledb.LIST_URL) == 1  # everything was known


def test_a_title_the_list_lacks_waits_a_week(tmp_path):
    net = FakeNet()
    titledb.TitleDB(tmp_path, download=net).update(["0100000000010000"])
    titledb.TitleDB(tmp_path, download=net).update(["0100000000010000"])
    assert net.calls.count(titledb.LIST_URL) == 1
    aged(tmp_path, 7 * DAY - 60)
    titledb.TitleDB(tmp_path, download=net).update(["0100000000010000"])
    assert net.calls.count(titledb.LIST_URL) == 1  # not a day, a whole week
    aged(tmp_path, 7 * DAY + 60)
    titledb.TitleDB(tmp_path, download=net).update(["0100000000010000"])
    assert net.calls.count(titledb.LIST_URL) == 2


@pytest.mark.parametrize("old_list", ["https://raw.githubusercontent.com/blawar/titledb/master/US.en.json",
                                      "https://raw.githubusercontent.com/borntohonk/titledb/master/US.en.json", None])
def test_titles_another_list_lacked_are_asked_about_again_at_once(tmp_path, old_list):
    """0.1.11 moved from blawar/titledb, which skips Switch 2 games, to borntohonk's fork: what the
    old list lacked isn't left waiting out its week. The fork's own list changed its name on
    2026-12-21, which counts as another list too."""
    switch2 = "0400486024DEC000"
    index = {"fetched": time.time(), "titles": {MARIO: {"name": "Super Mario Party Jamboree", "icon": "https://img-eshop.cdn.nintendo.net/i/mario.jpg"}},
             "missing": [switch2]}
    if old_list:
        index["list"] = old_list
    (tmp_path / "index.json").write_text(json.dumps(index))
    listing = {**LIST, "70010000130792": {"id": switch2, "name": "Ocarina of Time™", "nsuId": 70010000130792,
                                          "iconUrl": "https://img-eshop.cdn.nintendo.net/i/ocarina.jpg"}}
    net = FakeNet(listing=listing, images={"https://img-eshop.cdn.nintendo.net/i/ocarina.jpg": JPEG})
    assert titledb.TitleDB(tmp_path, download=net).update([switch2, MARIO]) == {switch2}
    assert net.calls.count(titledb.LIST_URL) == 1
    assert json.loads((tmp_path / "index.json").read_text())["list"] == titledb.LIST_URL
    db = titledb.TitleDB(tmp_path, download=net)
    assert db.name(switch2) == "Ocarina of Time" and db.art(switch2).read_bytes() == JPEG

    # Once: a title the new list lacks too waits its week as before.
    gone = "0400000000010000"
    titledb.TitleDB(tmp_path, download=net).update([gone])
    titledb.TitleDB(tmp_path, download=net).update([gone])
    assert net.calls.count(titledb.LIST_URL) == 2


OTHER = "0100000000010000"  # a title LIST lacks
MARIO_IMAGE, ZELDA_IMAGE = LIST["70010000084608"]["iconUrl"], LIST["70010000083001"]["iconUrl"]


def test_a_new_game_brings_the_list_back_at_once(tmp_path):
    net, clock = FakeNet(listing=None), Clock()  # offline
    db = titledb.TitleDB(tmp_path, download=net, clock=clock)
    assert db.update([MARIO]) == set()
    assert net.lists == 1
    assert db.update([MARIO, ZELDA]) == set()  # Zelda was added: at once, though the list has just failed
    assert net.lists == 2
    db.update([MARIO, ZELDA])
    assert net.lists == 2  # and only once for it
    assert db.name(MARIO) is None and db.art(MARIO) is None

    net.listing = LIST
    assert db.update([MARIO, ZELDA, RHYTHM]) == {MARIO, ZELDA, RHYTHM}
    assert net.lists == 3
    db.update([MARIO, ZELDA, RHYTHM, OTHER])  # after a successful download earlier in the launch too
    assert net.lists == 4


def test_a_failed_list_is_tried_every_15_minutes_not_at_every_scan(tmp_path):
    """Issue #23: failed downloads were tried again at every scan of the Library, every 2 seconds."""
    net, clock = FakeNet(listing=None), Clock()
    db = titledb.TitleDB(tmp_path, download=net, clock=clock)
    tries = []
    for _ in range(1000):  # a scan every 2 s for 33 minutes
        before = net.lists
        db.update([MARIO])
        if net.lists > before:
            tries.append(clock.now - 1000)
        clock.now += 2
    assert tries == [0, 900, 1800]

    net.listing, net.images = LIST, {MARIO_IMAGE: JPEG}
    clock.now += titledb.RETRY_AFTER
    assert db.update([MARIO]) == {MARIO}
    assert db.art(MARIO).read_bytes() == JPEG
    clock.now += titledb.RETRY_AFTER
    db.update([MARIO])
    assert net.lists == 4  # nothing left to ask


def test_a_failed_image_is_tried_every_15_minutes_not_at_every_scan(tmp_path):
    net, clock = FakeNet(images={}), Clock()  # the CDN answers with an error
    db = titledb.TitleDB(tmp_path, download=net, clock=clock)

    for _ in range(449):  # the Library scan runs every 2 s
        db.update([MARIO])
        clock.now += 2
    assert net.calls.count(MARIO_IMAGE) == 1
    clock.now += 2
    db.update([MARIO])
    assert net.calls.count(MARIO_IMAGE) == 2
    db.update([MARIO, ZELDA])  # a game was added: both at once
    assert net.calls.count(MARIO_IMAGE) == 3 and net.calls.count(ZELDA_IMAGE) == 1
    db.update([MARIO, ZELDA])
    assert net.calls.count(MARIO_IMAGE) == 3 and net.calls.count(ZELDA_IMAGE) == 1

    net.images = {MARIO_IMAGE: JPEG}  # the next launch tries again, and this time gets it
    again = titledb.TitleDB(tmp_path, download=net, clock=clock)
    assert again.update([MARIO]) == {MARIO}
    assert net.calls.count(MARIO_IMAGE) == 4
    assert again.art(MARIO).read_bytes() == JPEG


def test_a_build_tries_a_failed_list_or_image_at_once(tmp_path):
    net, clock = FakeNet(listing=None), Clock()
    db = titledb.TitleDB(tmp_path, download=net, clock=clock)
    db.update([MARIO, ZELDA])
    clock.now += 2
    net.listing = LIST
    db.update([MARIO], at_once=True)
    assert net.lists == 2 and net.calls.count(MARIO_IMAGE) == 1
    clock.now += 2
    net.images = {MARIO_IMAGE: JPEG}
    assert db.update([MARIO], at_once=True) == {MARIO}
    assert net.lists == 2 and net.calls.count(MARIO_IMAGE) == 2
    # The Build asked about its own game alone, and the list it brought serves the other one too.
    assert db.name(ZELDA) == "The Legend of Zelda: Echoes of Wisdom"
    db.update([ZELDA])
    assert net.lists == 2


def test_a_title_the_list_lacks_waits_its_week_for_a_build_too(tmp_path):
    net, clock = FakeNet(), Clock()
    db = titledb.TitleDB(tmp_path, download=net, clock=clock)
    assert not db.lacks_art(OTHER)  # nothing downloaded yet
    db.update([OTHER])
    assert db.lacks_art(OTHER)
    clock.now += 86400
    db.update([OTHER], at_once=True)
    assert net.lists == 1
    aged(tmp_path, 7 * DAY - 60)
    assert db.lacks_art(OTHER)
    aged(tmp_path, 7 * DAY + 60)
    assert not db.lacks_art(OTHER)
    db.update([OTHER], at_once=True)
    assert net.lists == 2


def scans(db, clock, tids, minutes):
    """The Library's scans, one every 2 s."""
    for _ in range(minutes * 30):
        db.update(tids)
        clock.now += 2


def test_a_title_without_an_image_is_asked_about_again_after_a_week(tmp_path):
    bare = {"1": {"id": MARIO, "name": "Super Mario Party Jamboree"}}
    net, clock = FakeNet(bare, images={MARIO_IMAGE: JPEG}), Clock()
    db = titledb.TitleDB(tmp_path, download=net, clock=clock)
    scans(db, clock, [MARIO], minutes=40)
    aged(tmp_path, 7 * DAY - 60)
    db.update([MARIO], at_once=True)
    assert net.lists == 1 and db.lacks_art(MARIO)

    aged(tmp_path, 7 * DAY + 60)
    assert not db.lacks_art(MARIO)  # so a Build looks it up, and waits
    scans(db, clock, [MARIO], minutes=40)
    assert net.lists == 2 and db.lacks_art(MARIO)  # still without one: another week

    aged(tmp_path, 7 * DAY + 60)
    net.listing = LIST
    assert db.update([MARIO], at_once=True) == {MARIO}
    assert net.lists == 3 and db.art(MARIO).read_bytes() == JPEG
    aged(tmp_path, 7 * DAY + 60)
    scans(db, clock, [MARIO], minutes=40)
    assert net.lists == 3  # it has its Art now


def test_an_image_whose_address_fails_gets_a_new_one_after_a_week(tmp_path):
    net, clock = FakeNet(images={}), Clock()
    db = titledb.TitleDB(tmp_path, download=net, clock=clock)
    aged_out = {**LIST, "70010000084608": {**LIST["70010000084608"], "iconUrl": "https://img-eshop.cdn.nintendo.net/i/new.jpg"}}
    scans(db, clock, [MARIO], minutes=40)
    assert net.lists == 1 and net.calls.count(MARIO_IMAGE) == 3  # the index is new: only the image is tried again

    aged(tmp_path, 7 * DAY + 60)
    scans(db, clock, [MARIO], minutes=40)
    assert net.lists == 2  # the same address: the list isn't brought back with the image's next tries

    aged(tmp_path, 7 * DAY + 60)
    net.listing, net.images = aged_out, {"https://img-eshop.cdn.nintendo.net/i/new.jpg": JPEG}
    assert db.update([MARIO]) == {MARIO}  # the new address at once, not 15 minutes after the old one failed
    assert net.lists == 3 and db.art(MARIO).read_bytes() == JPEG


def test_an_image_that_can_still_come_does_not_bring_the_list_back(tmp_path):
    """A week-old index alone isn't a reason: the list is 22 MB."""
    net = FakeNet(images={MARIO_IMAGE: JPEG})
    db = titledb.TitleDB(tmp_path, download=net)
    db.update([MARIO])
    db.art(MARIO).unlink()
    aged(tmp_path, 7 * DAY + 60)
    assert db.update([MARIO]) == {MARIO}
    assert net.lists == 1


def test_a_success_forgets_the_failure_before_it(tmp_path):
    net, clock = FakeNet(listing=None), Clock()
    db = titledb.TitleDB(tmp_path, download=net, clock=clock)
    db.update([MARIO])
    net.listing = LIST
    db.update([MARIO], at_once=True)  # the list came; the image failed
    aged(tmp_path, 7 * DAY + 60)
    (tmp_path / "index.json").unlink()
    db.update([MARIO])
    assert net.lists == 3
    net.images = {MARIO_IMAGE: JPEG}
    db.update([MARIO], at_once=True)
    db.art(MARIO).unlink()  # taken away by hand, say
    assert db.update([MARIO]) == {MARIO}


def test_a_missing_title_is_looked_for_whenever_the_list_is_downloaded(tmp_path):
    """Another game's download can't put a missing title off for one more week when the list has it now."""
    net = FakeNet(listing={"70010000084608": LIST["70010000084608"]})
    db = titledb.TitleDB(tmp_path, download=net)
    db.update([ZELDA])
    net.listing = LIST
    titledb.TitleDB(tmp_path, download=net).update([MARIO])
    assert db.name(ZELDA) == "The Legend of Zelda: Echoes of Wisdom"


def test_a_build_joins_the_download_already_running(tmp_path):
    """A list that fails while a Build waits for its turn has answered the Build as well."""
    clock, started, fail = Clock(), threading.Event(), threading.Event()
    lists = []

    def download(url, output, max_time):
        lists.append(url)
        started.set()
        fail.wait(5)
        raise titledb.DownloadFailed("HTTP 404")

    db = titledb.TitleDB(tmp_path, download=download, clock=clock)
    scan = threading.Thread(target=db.update, args=([MARIO],))
    scan.start()
    assert started.wait(5)
    asked = threading.Event()

    def build_clock():  # the Build's lookup reads the clock before it waits for the lock
        if threading.current_thread() is build:
            asked.set()
        return clock()

    db._clock = build_clock
    build = threading.Thread(target=db.update, args=([MARIO],), kwargs={"at_once": True})
    build.start()
    assert asked.wait(5)
    clock.now += 10
    fail.set()
    scan.join(5)
    build.join(5)
    assert len(lists) == 1
    assert db.no_art_reason(MARIO) == "couldn't download the eShop title list (HTTP 404)"


def test_a_list_damaged_after_its_last_entry_is_a_failed_download(tmp_path):
    """Its checksum comes last. A list whose text ends just where a read does (1 MB) shows no sign
    of the damage until it's read on past its closing brace."""
    text = json.dumps(LIST)
    text = text[:-1] + ', "pad": "' + "x" * ((2 << 20) - len(text) - 11) + '"}'
    assert len(text) == 2 << 20
    whole = zstd.compress(text.encode("ascii"), options={zstd.CompressionParameter.checksum_flag: 1})
    for listing in (whole[:-4], whole[:-1] + bytes([whole[-1] ^ 0xff])):
        db = titledb.TitleDB(tmp_path, download=FakeNet(listing))
        assert db.update([MARIO]) == set()
        assert db.no_art_reason(MARIO).startswith("couldn't read the eShop title list (")
    assert titledb.TitleDB(tmp_path, download=FakeNet(whole)).update([MARIO]) == {MARIO}


class Endless(io.RawIOBase):
    """`start`, then `filler` for far longer than any limit in the tests, counting what was read."""

    def __init__(self, start, filler):
        self.start, self.filler, self.served = start, filler, 0

    def readable(self):
        return True

    def readinto(self, buffer):
        if self.served > 20_000_000:
            pytest.fail("no limit stopped it")
        data = self.start[:len(buffer)] or self.filler * len(buffer)
        self.start = self.start[len(data):]
        buffer[:len(data)] = data
        self.served += len(data)
        return len(data)


@pytest.mark.parametrize("start, filler, limit, why", [
    (b'{"1": {"id": "x", ', b"1", "ENTRY_LIMIT", "an entry is damaged, or over 2 MB"),
    (b'{"1": ', b" ", "LIST_LIMIT", "it's over 4 MB unpacked"),
    (b'{"1": {}}', b" ", "LIST_LIMIT", "it's over 4 MB unpacked"),
])
def test_a_damaged_list_is_given_up_before_it_fills_the_memory(monkeypatch, start, filler, limit, why):
    monkeypatch.setattr(titledb, "ENTRY_LIMIT", 2 << 20)
    monkeypatch.setattr(titledb, "LIST_LIMIT", 100_000_000 if limit == "ENTRY_LIMIT" else 4_000_000)
    endless = Endless(start, filler)
    with pytest.raises(ValueError, match=why):
        list(titledb.entries(io.BufferedReader(endless)))
    assert endless.served < 6_000_000


def test_a_list_over_the_limit_is_a_failed_download(tmp_path, monkeypatch):
    monkeypatch.setattr(titledb, "LIST_LIMIT", 1_000_000)
    net, clock = FakeNet(zstd.compress(b"{" + b" " * 3_000_000 + b"}")), Clock()
    db = titledb.TitleDB(tmp_path, download=net, clock=clock)
    db.update([MARIO])
    db.update([MARIO])
    assert net.lists == 1
    assert db.no_art_reason(MARIO) == "couldn't read the eShop title list (it's over 1 MB unpacked)"


def test_the_real_limits_leave_the_list_room_to_grow():
    assert titledb.LIST_LIMIT >= 4 * 99_690_338  # its size on 2026-12-26


WHOLE = compressed(LIST)


@pytest.mark.parametrize("listing", [
    WHOLE[:len(WHOLE) // 2],  # cut short: EOFError
    WHOLE[:-4],  # by its checksum alone, after the last entry
    WHOLE[:-1] + bytes([WHOLE[-1] ^ 0xff]),  # damaged: zstd.ZstdError
    b"<html>not found</html>", b"", compressed([1, 2]),
])
def test_a_damaged_list_is_a_failed_download(tmp_path, caplog, listing):
    net, clock = FakeNet(listing=listing), Clock()
    db = titledb.TitleDB(tmp_path, download=net, clock=clock)
    assert db.update([MARIO]) == set()
    assert "couldn't read the eShop title list" in caplog.text
    assert db.no_art_reason(MARIO).startswith("couldn't read the eShop title list (")
    assert not list(tmp_path.iterdir())  # neither an index nor the download
    db.update([MARIO])
    assert net.lists == 1
    clock.now += titledb.RETRY_AFTER
    net.listing = LIST
    assert db.update([MARIO]) == {MARIO}


def test_a_failure_nobody_expected_waits_too(tmp_path, monkeypatch):
    """A full disk, say: the list arrives but its index can't be saved."""
    net, clock = FakeNet(images={MARIO_IMAGE: JPEG}), Clock()
    db = titledb.TitleDB(tmp_path, download=net, clock=clock)

    def full(source, target):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(titledb.os, "replace", full)
        for _ in range(3):
            assert db.update([MARIO]) == set()
    assert net.lists == 1
    assert db.no_art_reason(MARIO) == "couldn't save the eShop title list (No space left on device)"
    clock.now += titledb.RETRY_AFTER
    with monkeypatch.context() as patch:
        patch.setattr(titledb.os, "replace", lambda a, b: full(a, b) if str(b).endswith(".jpg") else os.rename(a, b))
        for _ in range(3):
            db.update([MARIO])
    assert net.lists == 2 and net.calls.count(MARIO_IMAGE) == 1
    assert db.no_art_reason(MARIO) == "couldn't save its image (No space left on device)"
    clock.now += titledb.RETRY_AFTER
    assert db.update([MARIO]) == {MARIO}


def test_why_a_title_has_no_art(tmp_path):
    listing = {**LIST, "70010000090001": {"id": "0100000000020000", "name": "No image"}}
    db = titledb.TitleDB(tmp_path, download=FakeNet(listing))
    assert db.no_art_reason(MARIO) == "it couldn't be looked up"
    db.update([MARIO, RHYTHM, OTHER, "0100000000020000"])
    assert db.no_art_reason(MARIO) == "couldn't download its image (HTTP 403)"
    assert db.no_art_reason(RHYTHM).startswith("couldn't download its image (it's outside Nintendo's CDN: http://")
    assert db.no_art_reason(OTHER) == "the eShop title list doesn't have this game"
    assert db.no_art_reason("0100000000020000") == "the eShop title list has no image for this game"
    assert db.lacks_art("0100000000020000") and not db.lacks_art(MARIO)


@pytest.mark.parametrize("code, status, stderr, why", [
    (0, "404", "", "HTTP 404"),
    (6, "000", "curl: (6) Could not resolve host: raw.githubusercontent.com\n",
     "Could not resolve host: raw.githubusercontent.com"),
    (28, "000", "curl: (28) Connection timed out after 15001 milliseconds\n", "Connection timed out after 15001 milliseconds"),
    (56, "200", "", "curl ended with exit code 56"),
])
def test_why_a_download_failed(tmp_path, monkeypatch, code, status, stderr, why):
    monkeypatch.setattr(titledb.subprocess, "run",
                        lambda argv, **kwargs: subprocess.CompletedProcess(argv, code, stdout=status, stderr=stderr))
    with pytest.raises(titledb.DownloadFailed) as failure:
        titledb.curl("https://example.invalid/x", tmp_path / "x", 5)
    assert str(failure.value) == why


def test_a_download_that_stalls_is_given_up(tmp_path, monkeypatch):
    """Other lookups, a Build's included, wait for the one that's running."""
    ran = []
    monkeypatch.setattr(titledb.subprocess, "run", lambda argv, **kwargs: ran.append(argv) or
                        subprocess.CompletedProcess(argv, 0, stdout="200", stderr=""))
    titledb.curl("https://example.invalid/x", tmp_path / "x", 600)
    options = dict(zip(ran[0], ran[0][1:]))
    assert (options["--connect-timeout"], options["--speed-limit"], options["--speed-time"], options["--max-time"]) \
        == ("15", "1000", "30", "600")


def test_a_download_that_takes_too_long_or_cannot_start(tmp_path, monkeypatch):
    def run(argv, **kwargs):
        raise error
    monkeypatch.setattr(titledb.subprocess, "run", run)
    for error, why in ((subprocess.TimeoutExpired("curl", 15), "it took longer than 5 seconds"),
                       (FileNotFoundError(2, "No such file or directory"), "couldn't run curl: No such file or directory")):
        with pytest.raises(titledb.DownloadFailed, match=why):
            titledb.curl("https://example.invalid/x", tmp_path / "x", 5)


def test_refuses_art_from_elsewhere_and_anything_not_a_jpeg(tmp_path):
    listing = {"1": {"id": RHYTHM, "name": "Rhythm", "iconUrl": "http://img-eshop.cdn.nintendo.net/i/rhythm.jpg"},
               "2": {"id": MARIO, "name": "Mario", "iconUrl": "https://img-eshop.cdn.nintendo.net/i/mario.jpg"}}
    net = FakeNet(listing, images={"http://img-eshop.cdn.nintendo.net/i/rhythm.jpg": JPEG,
                                   "https://img-eshop.cdn.nintendo.net/i/mario.jpg": b"<html>rate limited</html>"})
    db = titledb.TitleDB(tmp_path, download=net)
    assert db.update([RHYTHM, MARIO]) == {RHYTHM, MARIO}  # their names are new
    assert "http://img-eshop.cdn.nintendo.net/i/rhythm.jpg" not in net.calls
    assert db.art(RHYTHM) is None and db.art(MARIO) is None
    assert not list((tmp_path / "art").glob("*.partial"))


@pytest.mark.parametrize("damaged", ["{not json", "[]"])
def test_a_damaged_index_is_fetched_again(tmp_path, damaged):
    (tmp_path / "index.json").write_text(damaged)
    net = FakeNet()
    db = titledb.TitleDB(tmp_path, download=net)
    db.update([ZELDA])
    assert db.name(ZELDA) == "The Legend of Zelda: Echoes of Wisdom"


def test_clean_name():
    assert titledb.clean_name("Pokémon™ Legends: Z-A") == "Pokémon Legends: Z-A"
    assert titledb.clean_name(" ™ ") is None
    assert titledb.clean_name(None) is None


def test_switch_2_games_are_looked_up_too(tmp_path):
    bananza = "040074A01BF12000"
    listing = {"70010000095000": {"id": bananza, "name": "Donkey Kong™ Bananza",
                                  "iconUrl": "https://img-eshop.cdn.nintendo.net/i/bananza.jpg"}}
    net = FakeNet(listing, images={"https://img-eshop.cdn.nintendo.net/i/bananza.jpg": JPEG})
    db = titledb.TitleDB(tmp_path, download=net)
    assert db.update([bananza.lower(), "not a title ID"]) == {bananza}
    assert db.name(bananza) == "Donkey Kong Bananza"
    assert db.art(bananza).read_bytes() == JPEG
