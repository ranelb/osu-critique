"""Tests for the tag registry: rule tags, ``map_tags`` storage, the /tags page.

Two corpora: the real library fixtures (six deliberately-shaped maps, no
replays) for "does this read the actual extractor output", and synthetic rows
with chosen numbers for the percentile arithmetic.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_recommend import map_row

from osu_critique import index, library, tags

FIXTURES = Path(__file__).parent / "fixtures" / "library"


def synth(tmp_path, n=40, per_map=None):
    per_map = per_map or {}
    """``n`` std maps whose ``sustained_share`` rises with the index."""
    conn = index.connect(index.db_path(tmp_path))
    try:
        for i in range(n):
            feats = map_row(f"{i:032x}", length_ms=30_000 + 1000 * i,
                            sustained_share=i / n, jump_share=(n - i) / (2 * n),
                            bigjump_share=0.0, flow_share=0.1, anti_flow_share=0.1,
                            bpm=100.0 + 5 * i)
            feats.update(per_map.get(i, {}))
            library.upsert(conn, feats, mtime=1.0, size=1)
        conn.commit()
    finally:
        conn.close()


def refresh(tmp_path):
    conn = index.connect(index.db_path(tmp_path))
    try:
        return tags.refresh(conn, tmp_path)
    finally:
        conn.close()


def rows(tmp_path, tag_id):
    conn = index.open_readonly(tmp_path)
    try:
        return {r["beatmap_md5"]: dict(r) for r in conn.execute(
            "SELECT * FROM map_tags WHERE tag_id = ?", (tag_id,))}
    finally:
        conn.close()


def fixture_library(tmp_path):
    conn = index.connect(index.db_path(tmp_path))
    try:
        for path in sorted(FIXTURES.glob("*.osu")):
            library.upsert(conn, library.extract(path, want_sr=False),
                           mtime=1.0, size=1)
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------- registry --

def test_registry_ids_are_stable_slugs_with_a_rule_each():
    import re
    for tag_id, tag in tags.REGISTRY.items():
        assert re.fullmatch(r"[a-z0-9_]+", tag_id)
        assert tag.id == tag_id and tag.rule and tag.version >= 1
    assert {"streamy", "jumpy", "flowy", "snappy", "short", "marathon",
            "aim_heavy", "speed_heavy", "bpm_band"} <= set(tags.REGISTRY)


def test_percentiles_share_the_midrank_on_ties():
    assert tags.percentiles([]) == []
    assert tags.percentiles([5.0]) == [0.5]
    assert tags.percentiles([1, 2, 3, 4]) == pytest.approx([0.125, 0.375, 0.625, 0.875])
    assert tags.percentiles([0, 0, 1, 1]) == pytest.approx([0.25, 0.25, 0.75, 0.75])


def test_unknown_tag_lookup_names_the_known_ones():
    with pytest.raises(KeyError, match="streamy"):
        tags.get("nope")


# ----------------------------------------------------------------- refresh --

def test_fixture_library_scores_std_maps_only(tmp_path):
    fixture_library(tmp_path)
    res = refresh(tmp_path)
    assert res["maps"] == 5                       # lib_mania is mode 3
    assert res["tags"]["streamy"] == 5 and res["tags"]["bpm_band"] == 5
    assert res["tags"]["aim_heavy"] == 0          # no rosu features in this scan
    assert res["tags"]["aimslop"] == 0            # no model, no rows
    assert any("only 5" in w for w in res["warnings"])
    conn = index.open_readonly(tmp_path)
    try:
        mania = conn.execute("SELECT beatmap_md5 FROM library_beatmaps WHERE mode = 3"
                             ).fetchone()[0]
        assert conn.execute("SELECT COUNT(*) FROM map_tags WHERE beatmap_md5 = ?",
                            (mania,)).fetchone()[0] == 0
    finally:
        conn.close()


def test_fixture_extremes_get_the_expected_tags(tmp_path):
    fixture_library(tmp_path)
    refresh(tmp_path)
    conn = index.open_readonly(tmp_path)
    try:
        by_title = {r["title"]: r["beatmap_md5"] for r in conn.execute(
            "SELECT title, beatmap_md5 FROM library_beatmaps WHERE mode = 0")}
    finally:
        conn.close()
    short = rows(tmp_path, "short")[by_title["lib_short"]]
    marathon = rows(tmp_path, "marathon")[by_title["lib_sliders"]]
    assert short["flag"] == 1 and short["value"] > 0.85
    assert marathon["flag"] == 1 and marathon["value"] > 0.85
    # the shortest map is the opposite of a marathon
    assert rows(tmp_path, "marathon")[by_title["lib_short"]]["flag"] == 0
    assert rows(tmp_path, "snappy")[by_title["lib_antiflow"]]["value"] >= \
        rows(tmp_path, "snappy")[by_title["lib_jumps"]]["value"]


def test_bool_tag_is_a_percentile_threshold_not_a_raw_cut(tmp_path):
    synth(tmp_path, n=40)
    refresh(tmp_path)
    got = rows(tmp_path, "streamy")
    flagged = sorted(v["value"] for v in got.values() if v["flag"])
    assert len(flagged) == 10                      # the top quarter of 40
    assert min(flagged) >= tags.DEFAULT_THRESHOLD
    assert all(v["value"] < tags.DEFAULT_THRESHOLD for v in got.values()
               if not v["flag"])
    ex = json.loads(next(iter(got.values()))["explain_json"])
    assert ex["threshold"] == tags.DEFAULT_THRESHOLD and ex["text"]


def test_short_is_the_inverse_of_marathon(tmp_path):
    synth(tmp_path, n=40)
    refresh(tmp_path)
    short, marathon = rows(tmp_path, "short"), rows(tmp_path, "marathon")
    for md5 in short:
        assert short[md5]["value"] + marathon[md5]["value"] == pytest.approx(1.0, abs=1e-3)
    assert not any(short[m]["flag"] and marathon[m]["flag"] for m in short)


def test_bpm_band_is_a_label_not_a_score(tmp_path):
    synth(tmp_path, n=4)                           # bpm 100, 105, 110, 115
    synth_row = rows(tmp_path, "bpm_band")
    assert synth_row == {}                         # nothing before the refresh
    refresh(tmp_path)
    got = rows(tmp_path, "bpm_band")
    assert {v["label"] for v in got.values()} == {"<120"}
    assert all(v["value"] is None and v["flag"] == 1 for v in got.values())
    assert tags.bpm_band(150) == "150-179" and tags.bpm_band(250) == "220+"
    assert tags.bpm_band(None) is None


def test_a_map_without_the_input_is_unscored_not_zero(tmp_path):
    synth(tmp_path, n=10, per_map={3: {"rosu": None}})
    refresh(tmp_path)
    aim = rows(tmp_path, "aim_heavy")
    assert len(aim) == 9 and f"{3:032x}" not in aim


def test_refresh_is_deterministic_and_replaces_rows(tmp_path):
    synth(tmp_path, n=30)
    refresh(tmp_path)
    first = rows(tmp_path, "jumpy")
    refresh(tmp_path)
    assert rows(tmp_path, "jumpy") == first
    conn = index.connect(index.db_path(tmp_path))
    try:
        n = conn.execute("SELECT COUNT(*) FROM map_tags").fetchone()[0]
    finally:
        conn.close()
    refresh(tmp_path)
    conn = index.connect(index.db_path(tmp_path))
    try:
        assert conn.execute("SELECT COUNT(*) FROM map_tags").fetchone()[0] == n
    finally:
        conn.close()


def test_threshold_override_moves_the_flag_only(tmp_path):
    synth(tmp_path, n=40)
    refresh(tmp_path)
    before = rows(tmp_path, "streamy")
    (tmp_path / "filters").mkdir()
    (tmp_path / "filters" / "tags.json").write_text(
        json.dumps({"thresholds": {"streamy": 0.5}}))
    refresh(tmp_path)
    after = rows(tmp_path, "streamy")
    assert {m: v["value"] for m, v in after.items()} == \
        {m: v["value"] for m, v in before.items()}
    assert sum(v["flag"] for v in after.values()) == 20


@pytest.mark.parametrize("doc", [
    {"thresholds": {"streamy": 1.5}}, {"thresholds": {"nope": 0.5}},
    {"thresholds": {"bpm_band": 0.5}}, {"thresholds": {"streamy": True}},
    {"thresholds": []}])
def test_bad_override_is_an_error_not_a_default(tmp_path, doc):
    (tmp_path / "filters").mkdir()
    (tmp_path / "filters" / "tags.json").write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="tags.json"):
        tags.load_overrides(tmp_path)


def test_status_goes_stale_when_the_library_moves(tmp_path):
    synth(tmp_path, n=25)
    conn = index.connect(index.db_path(tmp_path))
    try:
        assert tags.status(conn, tmp_path)["stale"]            # never refreshed
        tags.refresh(conn, tmp_path)
        st = tags.status(conn, tmp_path)
        assert not st["stale"] and st["library_maps"] == 25
        assert next(t for t in st["tags"] if t["id"] == "streamy")["n_scored"] == 25
        library.upsert(conn, map_row("f" * 32), mtime=1.0, size=1)
        conn.commit()
        assert tags.status(conn, tmp_path)["stale"]
        conn.execute("UPDATE map_tags SET version = 0 WHERE tag_id = 'jumpy'")
        tags.refresh(conn, tmp_path)
        assert not tags.status(conn, tmp_path)["stale"]        # refresh heals it
    finally:
        conn.close()


def test_a_trained_model_fills_the_learned_tag(tmp_path, monkeypatch):
    synth(tmp_path, n=10)
    monkeypatch.setattr(tags.aimslop, "load_model", lambda out: {"fake": 1})
    monkeypatch.setattr(tags.aimslop, "annotate", lambda rows, model: {
        f"{i:032x}": {"percentile": 10.0 * i + 5, "tag": i >= 8, "why": "stub"}
        for i in range(10)})
    refresh(tmp_path)
    got = rows(tmp_path, "aimslop")
    assert len(got) == 10
    assert got[f"{9:032x}"]["flag"] == 1 and got[f"{0:032x}"]["flag"] == 0
    assert got[f"{9:032x}"]["value"] == pytest.approx(0.95)


# ----------------------------------------------------------------- the page --

fastapi = pytest.importorskip("fastapi", reason="web extra not installed")
from fastapi.testclient import TestClient  # noqa: E402

from osu_critique.web.app import create_app  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(index._MapResolver, "_build", lambda self: {})
    synth(tmp_path, n=30)
    refresh(tmp_path)
    return TestClient(create_app(outdir=tmp_path, index_on_boot=False))


def test_tags_page_lists_every_tag_with_counts(client):
    page = client.get("/tags")
    assert page.status_code == 200
    for tag_id in tags.REGISTRY:
        assert f'href="/tags/{tag_id}"' in page.text
    assert "30 osu!standard difficulties" in page.text
    assert 'href="/tags" aria-current="page"' in page.text


def test_tag_page_shows_the_rule_distribution_and_why(client):
    page = client.get("/tags/streamy")
    assert page.status_code == 200
    assert "sustained run" in page.text and "strongest maps" in page.text
    assert "of objects in sustained runs" in page.text
    assert "75%" in page.text


def test_label_tag_page_has_bucket_counts(client):
    page = client.get("/tags/bpm_band")
    assert page.status_code == 200 and "180-199" in page.text


def test_unknown_tag_is_a_404_page(client):
    assert client.get("/tags/nope").status_code == 404


def test_tags_page_without_a_refresh_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(index._MapResolver, "_build", lambda self: {})
    synth(tmp_path, n=5)
    page = TestClient(create_app(outdir=tmp_path, index_on_boot=False)).get("/tags")
    assert page.status_code == 200 and "tags refresh" in page.text

