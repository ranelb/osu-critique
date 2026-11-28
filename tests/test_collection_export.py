"""Tests for the collection export: binary writers, versioned folders, diff, CLI.

Corpus and filters come from ``test_filters`` (20 synthetic maps, sr 3.0..12.5).
Nothing here reads a real game file: the byte layouts are asserted against
hand-assembled expectations from the format descriptions in the module docs, and
the writers are round-tripped through the readers.
"""
from __future__ import annotations

import gzip
import json
import shutil
import struct
from datetime import date

import pytest
from test_filters import md5, out, sr, write_collection  # noqa: F401 (fixture)

from osu_critique import cli, collection_export as ce, index

D1, D2 = date(2026, 11, 28), date(2026, 12, 1)


def export(out, ids, **kw):
    conn = index.open_readonly(out)
    try:
        return ce.run(conn, out, ids, **kw)
    finally:
        conn.close()


@pytest.fixture
def two(out):
    write_collection(out, "mid", {"name": "Mid stars", "filter": sr(5, 6)})
    write_collection(out, "high", {"name": "High ★ stars", "filter": sr(10, 12)})
    return out


# ------------------------------------------------------------ binary format --

def test_collection_db_bytes_match_the_documented_layout():
    got = ce.write_collection_db([("ab", ["0" * 32])])
    want = (struct.pack("<ii", ce.COLLECTION_DB_VERSION, 1)
            + b"\x0b\x02ab" + struct.pack("<i", 1) + b"\x0b\x20" + b"0" * 32)
    assert got == want


def test_collection_db_long_and_unicode_names_round_trip():
    cols = [("x" * 300, [md5(1), md5(2)]), ("テスト ★", []),
            ("plain", [md5(3)])]
    assert ce.read_collection_db(ce.write_collection_db(cols)) == cols


def test_osdb_round_trip_and_header():
    maps = [{"md5": md5(1), "map_id": 11, "set_id": 22, "artist": "Aé",
             "title": "T", "version": "Hard", "mode": 0, "sr": 5.25},
            {"md5": md5(2)}]
    data = ce.write_osdb([("Name ★", maps)], D1)
    assert data.startswith(b"\x05o!dm8\x1f\x8b")           # string, then gzip magic
    doc = ce.read_osdb(data)
    assert doc["version"] == "o!dm8" and doc["editor"] == ce.OSDB_EDITOR
    assert doc["saved"] == (D1 - date(1899, 12, 30)).days
    (c,) = doc["collections"]
    assert c["name"] == "Name ★" and c["online_id"] == -1 and c["hash_only"] == []
    assert c["maps"][0] == {"map_id": 11, "set_id": 22, "artist": "Aé",
                            "title": "T", "version": "Hard", "md5": md5(1),
                            "comment": "", "mode": 0, "sr": 5.25}
    assert c["maps"][1]["map_id"] == -1 and c["maps"][1]["sr"] == 0.0


def test_osdb_is_deterministic_and_gzip_carries_no_time():
    a = ce.write_osdb([("n", [{"md5": md5(1)}])], D1)
    assert a == ce.write_osdb([("n", [{"md5": md5(1)}])], D1)
    gz = a[1 + len("o!dm8"):]
    assert gz[4:8] == b"\x00\x00\x00\x00"                   # gzip MTIME field
    gzip.decompress(gz)


@pytest.mark.parametrize("cut", [1, 10])
def test_readers_reject_truncated_files(cut):
    with pytest.raises(Exception):
        ce.read_collection_db(ce.write_collection_db([("n", [md5(1)])])[:-cut])
    with pytest.raises(Exception):
        ce.read_osdb(ce.write_osdb([("n", [{"md5": md5(1)}])], D1)[:-cut])


# ----------------------------------------------------------------- folders --

def test_first_export_layout_manifest_and_latest(two):
    pl, folder = export(two, ["mid", "high"], when=D1)
    assert folder.name == "v0001_2026-11-28" == pl["folder"]
    base = ce.exports_dir(two)
    assert (base / "LATEST").read_text() == "v0001_2026-11-28\n"
    assert sorted(p.name for p in folder.iterdir()) == [
        "Songs", "collection.db", "collections.osdb", "manifest.json", "members"]
    assert list((folder / "Songs").iterdir()) == []         # wizard needs the dir

    # exact names, in the order given; members in evaluation order
    cols = ce.read_collection_db((folder / "collection.db").read_bytes())
    assert [n for n, _ in cols] == ["Mid stars", "High ★ stars"]
    mid = (folder / "members" / "mid.txt").read_text().split()
    assert cols[0][1] == mid and len(mid) == 3
    osdb = ce.read_osdb((folder / "collections.osdb").read_bytes())
    assert [m["md5"] for m in osdb["collections"][0]["maps"]] == mid
    assert osdb["collections"][0]["maps"][0]["artist"] == "artist"

    man = json.loads((folder / "manifest.json").read_text())
    assert man["previous"] is None and man["version"] == 1
    c = man["collections"][0]
    assert (c["id"], c["name"], c["n"], c["new"]) == ("mid", "Mid stars", 3, True)
    assert c["added"] == mid and c["dropped"] == [] and len(c["filter_hash"]) == 16
    assert man["files"]["collection.db"] == ce._sha((folder / "collection.db").read_bytes())


def test_export_is_byte_deterministic(two, tmp_path):
    _, a = export(two, ["mid", "high"], when=D1)
    copy = tmp_path / "copy"
    shutil.copytree(two, copy, ignore=shutil.ignore_patterns("collections"))
    _, b = export(copy, ["mid", "high"], when=D1)
    for rel in ("collection.db", "collections.osdb", "manifest.json",
                "members/mid.txt"):
        assert (a / rel).read_bytes() == (b / rel).read_bytes(), rel


def test_unchanged_export_writes_nothing_force_writes_a_new_version(two):
    export(two, ["mid"], when=D1)
    pl, folder = export(two, ["mid"], when=D2)
    assert folder is None and pl["changed"] is False and pl["previous"] == "v0001_2026-11-28"
    assert [n for _, n in ce.list_versions(two)] == ["v0001_2026-11-28"]
    pl, folder = export(two, ["mid"], when=D2, force=True)
    assert folder.name == "v0002_2026-12-01"
    assert ce.latest(two) == folder.name
    assert json.loads((folder / "manifest.json").read_text())["previous"] == "v0001_2026-11-28"


def test_diff_lists_added_and_dropped_with_labels(two):
    export(two, ["mid"], when=D1)
    before = (ce.exports_dir(two) / "v0001_2026-11-28" / "members" / "mid.txt").read_bytes()
    write_collection(two, "mid", {"name": "Mid stars", "filter": sr(5.5, 7)})
    pl, folder = export(two, ["mid"], when=D2)
    c = json.loads((folder / "manifest.json").read_text())["collections"][0]
    # sr 5.0 dropped; 6.5 and 7.0 are new (5.5 and 6.0 stay)
    assert [d["md5"] for d in c["dropped"]] == [md5(4)]
    assert c["dropped"][0]["label"] == "artist - " + md5(4) + " [Insane]"
    assert c["added"] == [m for m in (folder / "members" / "mid.txt").read_text().split()
                          if m in (md5(7), md5(8))]
    assert (c["n_added"], c["n_dropped"], c["new"]) == (2, 1, False)
    # the old folder is untouched
    old = ce.exports_dir(two) / "v0001_2026-11-28" / "members" / "mid.txt"
    assert old.read_bytes() == before


def test_new_collection_in_a_later_version_counts_as_all_added(two):
    export(two, ["mid"], when=D1)
    pl, folder = export(two, ["mid", "high"], when=D2)
    assert pl["changed"]
    man = json.loads((folder / "manifest.json").read_text())
    high = man["collections"][1]
    assert high["new"] and high["n_added"] == high["n"] and not high["dropped"]
    assert not man["collections"][0]["new"]


def test_version_folder_is_immutable(two):
    pl, folder = export(two, ["mid"], when=D1)
    with pytest.raises(ce.ExportError, match="immutable"):
        ce.write_export(two, pl)
    assert not [p for p in ce.exports_dir(two).iterdir() if p.name.startswith(".tmp")]


@pytest.mark.parametrize("doc, msg", [
    ({"name": "", "filter": sr(5, 6)}, "non-empty name"),
    ({"filter": sr(5, 6)}, "non-empty name"),            # never auto-named
    ({"name": " pad", "filter": sr(5, 6)}, "leading or trailing"),
    ({"name": "a\nb", "filter": sr(5, 6)}, "control character"),
    ({"name": "None", "filter": sr(99, 100)}, "selects no maps"),
    ({"name": "Mid stars", "filter": sr(7, 8)}, "both name"),
    ({"name": "Bad", "filter": {"tag": "nope", "gte": 1}}, "unknown tag"),
])
def test_unsafe_collections_are_refused_and_nothing_is_written(two, doc, msg):
    write_collection(two, "bad", doc)
    with pytest.raises(ce.ExportError, match=msg):
        export(two, ["mid", "bad"], when=D1)
    assert not ce.exports_dir(two).exists() or not ce.list_versions(two)


def test_a_path_is_not_a_collection_id(two, tmp_path):
    p = tmp_path / "f.json"
    p.write_text(json.dumps({"name": "x", "filter": sr(5, 6)}))
    with pytest.raises(ce.ExportError, match="not a saved filter id"):
        export(two, [str(p)], when=D1)


def test_a_broken_previous_export_stops_the_diff(two):
    _, folder = export(two, ["mid"], when=D1)
    (folder / "manifest.json").write_text("{nope")
    with pytest.raises(ce.ExportError, match="previous export"):
        export(two, ["mid"], when=D2, force=True)


# --------------------------------------------------------------------- CLI --

def test_cli_export_dry_run_write_and_nothing_changed(two, capsys):
    base = ["collections", "export", "--outdir", str(two), "--date", "2026-11-28"]
    assert cli.main(base + ["mid", "--dry-run"]) == 0
    assert "dry run" in capsys.readouterr().out and not ce.exports_dir(two).exists()
    assert cli.main(base + ["mid"]) == 0
    txt = capsys.readouterr().out
    assert "v0001_2026-11-28" in txt and "'Mid stars': 3 maps (new)" in txt
    assert "removed in game by hand" not in txt           # nothing dropped yet
    assert cli.main(base + ["mid"]) == 0
    assert "nothing changed" in capsys.readouterr().out
    assert cli.main(base + ["--all", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["changed"] and [c["id"] for c in doc["collections"]] == ["high", "mid"]
    assert doc["written"].endswith("v0002_2026-11-28")


@pytest.mark.parametrize("argv, msg", [
    (["nope"], "not a saved filter id"),
    ([], "no collections given"),
    (["mid", "--date", "yesterday"], "YYYY-MM-DD"),
])
def test_cli_export_errors_exit_2(two, capsys, argv, msg):
    write_collection(two, "mid", {"name": "Mid stars", "filter": sr(5, 6)})
    assert cli.main(["collections", "export", "--outdir", str(two), *argv]) == 2
    assert msg in capsys.readouterr().err


def test_cli_export_without_an_index(tmp_path, capsys):
    assert cli.main(["collections", "export", "mid", "--outdir", str(tmp_path)]) == 2
    assert "no index" in capsys.readouterr().err
