"""Tests for the recommender: skill profile, buckets, gates, blacklist.

Everything here builds a controlled corpus (library rows + runs) so each verdict
is checked against numbers the test chose, not against the owner's real plays.
Helpers open and close their own connections: holding a write connection open
while another write opens would just trade assertions for "database is locked".
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from osu_critique import blacklist, index, library, recommend


def ago(days: float) -> str:
    return (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")


def map_row(md5, *, sr=5.0, mode=0, length_ms=90_000, n_objects=300,
            set_id=None, title=None, speed=0.3, **feats):
    """A feature dict for ``library.upsert``: only the fields the scorer reads."""
    doc = {
        "beatmap_md5": md5, "map_path": f"/maps/{md5}.osu", "feature_version": library.FEATURE_VERSION,
        "set_id": set_id, "beatmap_id": None, "mode": mode,
        "title": title or md5, "artist": "artist", "creator": "mapper",
        "version": "Insane", "sr": sr, "bpm": 180.0, "length_ms": length_ms,
        "ar": 9.0, "od": 8.0, "cs": 4.0, "hp": 5.0,
        "n_objects": n_objects, "n_circles": n_objects, "n_sliders": 0,
        "n_spinners": 0, "slider_ratio": 0.2, "density": 3.0,
        "dense_share": 0.2, "stream_share": 0.2, "jump_share": 0.2,
        "bigjump_share": 0.2, "anti_flow_share": 0.2, "flow_share": 0.2,
        "kiai_share": 0.0, "strain_aim_max": 10.0, "strain_speed_max": 10.0,
        "sustained_share": 0.3, "sustained_max": 20, "sustained_nps": 6.0,
        "rank_status": "ranked",
        # the features the scorer reads: rosu-pp attributes and the class shares
        "rosu": {"stars": sr, "aim": 2.0, "speed": 2.0, "slider_factor": 0.95,
                 "speed_note_count": speed * n_objects,
                 "aim_difficult_strain_count": 40.0,
                 "speed_difficult_strain_count": 40.0},
        "classes": {"any_shape": 0.0, "any_walk": 0.05, "any_curve": 0.05,
                    "keys": {"leg:wide/snap": 0.1}},
    }
    doc.update(feats)
    return doc


def add_map(outdir, md5, **kwargs):
    conn = index.connect(index.db_path(outdir))
    try:
        library.upsert(conn, map_row(md5, **kwargs), mtime=1.0, size=1)
        conn.commit()
    finally:
        conn.close()


def add_run(outdir, md5, *, accuracy=0.95, miss=0, n_objects=300,
            played_at=None, player="you", tag=None, failed=False, relax=False):
    tag = tag or f"{md5[:6]}_{accuracy}_{played_at or 'now'}"
    doc = {
        "schema_version": 1, "tag": tag, "beatmap_md5": md5,
        "replay_md5": tag.ljust(32, "0")[:32],
        "played_at": played_at or ago(5), "player": player,
        "map": f"{md5} [Insane]", "mod_string": "RX" if relax else "NM",
        "mods": {"RX": relax}, "time_scale": 1.0,
        "difficulty": {"CS": 4.0, "AR": 9.0, "OD": 8.0, "HP": 5.0},
        "n_objects": n_objects, "n_objects_map": n_objects,
        "accuracy": accuracy, "max_combo": 100, "full_combo": False,
        "ur": 120.0, "ur_pct_of_300_window": 50.0,
        "hit_error_ms": {"mean": 0.0, "std": 20.0, "p10": -20.0, "p90": 20.0},
        "counts_recorded": {"300": n_objects - miss, "100": 0, "50": 0, "miss": miss},
        "counts_detected": {"300": n_objects - miss, "100": 0, "50": 0, "miss": miss},
        "trust": {"trustworthy": True, "abs_delta_total": 0, "judged": n_objects},
        "failed_play": failed, "time_base": {"overridden": False},
        "aim_mode": {"is_relax": relax},
    }
    path = Path(outdir) / f"{tag}_metrics.json"
    path.write_text(json.dumps(doc))
    conn = index.connect(index.db_path(outdir))
    try:
        index.upsert_run(doc, path, outdir=outdir, conn=conn)
    finally:
        conn.close()


# ------------------------------------------------------------ skill profile --

def test_default_player_is_the_most_run_one(tmp_path):
    for i in range(3):
        add_run(tmp_path, "a" * 32, player="you", tag=f"you{i}")
    add_run(tmp_path, "a" * 32, player="someone", tag="someone0")
    conn = index.open_readonly(tmp_path)
    try:
        assert recommend.default_player(conn) == "you"
    finally:
        conn.close()


def test_weakness_comes_from_the_worse_half_of_a_material(tmp_path):
    for i, nps in enumerate((12.0, 12.0, 12.0, 3.0, 3.0, 3.0)):
        md5 = f"{i:032x}"
        add_map(tmp_path, md5, sr=5.0, speed=nps / 15)
        miss = 24 if nps > 6 else 6          # 8% vs 2% of 300 objects
        for j in range(10):
            add_run(tmp_path, md5, accuracy=0.90, miss=miss,
                    played_at=ago(10 + j), tag=f"{i}-{j}")

    result = recommend.build(tmp_path, player="you", limit=5)
    skills = result["skills"]
    assert result["basis"] == "weakness"
    weakness = skills["weaknesses"][0]
    assert weakness["key"] == "speed_notes"
    assert weakness["bad_side"] == "high"
    assert weakness["gap_pp"] > 0.5
    assert weakness["n_bad"] >= recommend.MIN_SIDE
    assert weakness["n_good"] >= recommend.MIN_SIDE
    # the evidence is the miss rate, and both halves are quoted
    assert weakness["miss_bad_pct"] > weakness["miss_good_pct"]


def test_no_weakness_when_the_halves_behave_identically(tmp_path):
    for i, nps in enumerate((12.0, 12.0, 12.0, 3.0, 3.0, 3.0)):
        md5 = f"{i:032x}"
        add_map(tmp_path, md5, sr=5.0, speed=nps / 15)
        for j in range(10):
            add_run(tmp_path, md5, accuracy=0.90, miss=15,
                    played_at=ago(10 + j), tag=f"{i}-{j}")

    result = recommend.build(tmp_path, player="you", limit=5)
    assert result["basis"] == "difficulty-only"
    assert result["skills"]["weaknesses"] == []


def test_a_thin_side_is_not_a_weakness(tmp_path):
    """14 runs on one side is below MIN_SIDE and must not become a verdict."""
    for i, nps in enumerate((12.0, 3.0)):
        md5 = f"{i:032x}"
        add_map(tmp_path, md5, sr=5.0, speed=nps / 15)
        for j in range(14):
            add_run(tmp_path, md5, accuracy=0.90, miss=24 if nps > 6 else 2,
                    played_at=ago(10 + j), tag=f"{i}-{j}")
    result = recommend.build(tmp_path, player="you", limit=5)
    assert result["skills"]["weaknesses"] == []


def test_relax_runs_are_counted_and_excluded(tmp_path):
    for i in range(4):
        md5 = f"{i:032x}"
        add_map(tmp_path, md5, sr=5.0, speed=0.7)
        for j in range(6):
            add_run(tmp_path, md5, accuracy=0.9, miss=20, relax=True,
                    played_at=ago(10 + j), tag=f"rx{i}-{j}")
    result = recommend.build(tmp_path, player="you", limit=5)
    assert result["skills"]["n_runs"] == 0
    assert result["skills"]["excluded_relax"] == 24
    assert result["recommendations"] == []


def test_miss_rate_is_band_corrected(tmp_path):
    """Harder maps must not look like "wrong material".

    Two materials, both played in the *same* band, with identical excess miss
    rates: no weakness. The same corpus with one material shifted inside a
    harder band would otherwise show a fake difference.
    """
    for i in range(4):
        md5 = f"{i:032x}"
        add_map(tmp_path, md5, sr=5.0, speed=0.7 if i < 2 else 0.2)
        for j in range(10):
            add_run(tmp_path, md5, accuracy=0.90, miss=20,
                    played_at=ago(10 + j), tag=f"{i}-{j}")
    result = recommend.build(tmp_path, player="you", limit=5)
    assert result["skills"]["weaknesses"] == []


# ----------------------------------------------------------------- buckets --

def bucket_corpus(tmp_path):
    """Five eligible maps covering every bucket and every gate."""
    # good runs, last one 40 days ago: not an improver, and nothing else claims it
    add_map(tmp_path, "1" * 32, sr=5.0, set_id=101, title="stale-good")
    for j, days in enumerate((50, 45, 40)):
        add_run(tmp_path, "1" * 32, accuracy=0.96, played_at=ago(days), tag=f"m{j}")
    # improver: recent good runs, then a collapse
    add_map(tmp_path, "2" * 32, sr=5.0, set_id=102, title="improver")
    for j, acc in enumerate((0.96, 0.95, 0.94, 0.95, 0.94, 0.80)):
        add_run(tmp_path, "2" * 32, accuracy=acc, played_at=ago(20 - j), tag=f"i{j}")
    # new: never played
    add_map(tmp_path, "3" * 32, sr=5.0, set_id=103, title="new")
    # played, but well and recently: neither
    add_map(tmp_path, "4" * 32, sr=5.0, set_id=104, title="neutral")
    add_run(tmp_path, "4" * 32, accuracy=0.97, played_at=ago(2), tag="n0")
    add_run(tmp_path, "4" * 32, accuracy=0.97, played_at=ago(1), tag="n1")
    # gated: mania, too short, out of the band, too few objects
    add_map(tmp_path, "5" * 32, sr=5.0, mode=3, title="mania")
    add_map(tmp_path, "6" * 32, sr=5.0, length_ms=20_000, title="short")
    add_map(tmp_path, "7" * 32, sr=9.0, title="too hard")
    add_map(tmp_path, "8" * 32, sr=5.0, n_objects=80, title="too small")
    return tmp_path


def test_buckets_are_classified_by_evidence(tmp_path):
    bucket_corpus(tmp_path)
    result = recommend.build(tmp_path, player="you", limit=10)
    buckets = {c["title"]: c["bucket"] for c in result["recommendations"]}
    assert "stale-good" not in buckets
    assert buckets["improver"] == "improver"
    assert buckets["new"] == "new"
    assert "neutral" not in buckets
    for gated in ("mania", "short", "too hard", "too small"):
        assert gated not in buckets


def test_improver_card_carries_the_proof(tmp_path):
    bucket_corpus(tmp_path)
    result = recommend.build(tmp_path, player="you", limit=10)
    card = next(c for c in result["recommendations"] if c["bucket"] == "improver")
    assert card["best_accuracy"] == pytest.approx(96.0)
    assert card["latest_accuracy"] == pytest.approx(80.0)
    assert card["n_attempts"] == 6
    assert card["band_median_accuracy"] > 80.0
    assert "best 96.0%" in card["why"]
    assert "last attempt 80.0%" in card["why"]


def test_there_is_no_maintain_bucket(tmp_path):
    """Held-out runs show no decay with time away, so age alone recommends nothing."""
    add_map(tmp_path, "a" * 32, sr=5.0, title="old-good")
    for j, days in enumerate((300, 250, 200, 190, 180, 170)):
        add_run(tmp_path, "a" * 32, accuracy=0.96, played_at=ago(days), tag=f"f{j}")
    result = recommend.build(tmp_path, player="you", limit=5)
    assert all(c["bucket"] != "maintain" for c in result["recommendations"])
    assert "maintain" not in result["counts"]


def test_improver_has_no_gap_cutoff(tmp_path):
    """Any latest attempt below the band median counts; a bigger gap only ranks higher."""
    add_map(tmp_path, "d" * 32, sr=5.0, set_id=201, title="barely")
    add_map(tmp_path, "e" * 32, sr=5.0, set_id=202, title="far")
    for j, acc in enumerate((0.96, 0.96, 0.96, 0.955)):
        add_run(tmp_path, "d" * 32, accuracy=acc, played_at=ago(20 - j), tag=f"d{j}")
    for j, acc in enumerate((0.96, 0.96, 0.96, 0.85)):
        add_run(tmp_path, "e" * 32, accuracy=acc, played_at=ago(20 - j), tag=f"e{j}")
    cards = {c["title"]: c for c in recommend.build(
        tmp_path, player="you", limit=10)["recommendations"]}
    assert cards["barely"]["bucket"] == cards["far"]["bucket"] == "improver"
    assert cards["far"]["score"] > cards["barely"]["score"]


def test_bucket_filter_is_honoured(tmp_path):
    bucket_corpus(tmp_path)
    result = recommend.build(tmp_path, player="you", limit=10, buckets=["new"])
    assert result["recommendations"]
    assert {c["bucket"] for c in result["recommendations"]} == {"new"}


def test_one_difficulty_per_set(tmp_path):
    add_map(tmp_path, "b" * 32, sr=5.0, set_id=77, title="set-a")
    add_map(tmp_path, "c" * 32, sr=5.4, set_id=77, title="set-b")
    result = recommend.build(tmp_path, player="you", limit=10)
    titles = [c["title"] for c in result["recommendations"]]
    assert len(titles) == 1 and titles[0] in {"set-a", "set-b"}


def test_selection_interleaves_buckets(tmp_path):
    bucket_corpus(tmp_path)
    result = recommend.build(tmp_path, player="you", limit=3)
    assert [c["bucket"] for c in result["recommendations"]] == [
        "new", "improver"]


def test_build_is_deterministic(tmp_path):
    bucket_corpus(tmp_path)
    first = recommend.build(tmp_path, player="you", limit=10)
    second = recommend.build(tmp_path, player="you", limit=10)
    assert first == second


def test_build_is_stable_across_hash_seeds(tmp_path):
    """Set iteration order follows PYTHONHASHSEED; picks must not."""
    import os
    import subprocess
    import sys
    bucket_corpus(tmp_path)
    code = ("import json, sys; from osu_critique import recommend; "
            "r = recommend.build(sys.argv[1], player='you', limit=10); "
            "print(json.dumps(r['recommendations'], sort_keys=True))")
    outs = set()
    for seed in ("0", "1", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        done = subprocess.run([sys.executable, "-c", code, str(tmp_path)], env=env,
                              capture_output=True, text=True, check=True)
        outs.add(done.stdout)
    assert len(outs) == 1


def test_without_an_index_build_says_so(tmp_path):
    result = recommend.build(tmp_path)
    assert "error" in result and result["recommendations"] == []


# --------------------------------------------------------------- blacklist --

def test_blacklist_sidecar_roundtrip(tmp_path):
    assert blacklist.is_blocked(blacklist.load(tmp_path), "a" * 32) is False
    blacklist.add_map(tmp_path, "a" * 32)
    blacklist.add_set(tmp_path, 4242)
    doc = blacklist.load(tmp_path)
    assert doc["maps"] == ["a" * 32] and doc["sets"] == [4242]
    assert blacklist.is_blocked(doc, "a" * 32) is True
    assert blacklist.is_blocked(doc, "b" * 32, 4242) is True
    assert blacklist.is_blocked(doc, "b" * 32, 1) is False
    blacklist.remove_map(tmp_path, "a" * 32)
    blacklist.remove_set(tmp_path, 4242)
    doc = blacklist.load(tmp_path)
    assert doc["maps"] == [] and doc["sets"] == []


def test_blacklist_malformed_file_means_nothing_blocked(tmp_path):
    (tmp_path / "blacklist.json").write_text("{not json")
    assert blacklist.load(tmp_path)["maps"] == []


def test_recommendation_skips_a_blacklisted_map(tmp_path):
    bucket_corpus(tmp_path)
    blacklist.add_map(tmp_path, "3" * 32)
    result = recommend.build(tmp_path, player="you", limit=10)
    assert all(c["title"] != "new" for c in result["recommendations"])
    assert result["counts"]["blocked"] >= 1
    loose = recommend.build(tmp_path, player="you", limit=10, use_blacklist=False)
    assert any(c["title"] == "new" for c in loose["recommendations"])


def test_blacklist_set_blocks_every_difficulty(tmp_path):
    bucket_corpus(tmp_path)
    blacklist.add_set(tmp_path, 103)
    result = recommend.build(tmp_path, player="you", limit=10)
    assert all(c["title"] != "new" for c in result["recommendations"])


def test_blacklist_mirrors_into_the_index(tmp_path):
    bucket_corpus(tmp_path)
    blacklist.add_map(tmp_path, "3" * 32)
    conn = index.connect(index.db_path(tmp_path))
    try:
        blacklist.mirror(conn, tmp_path)
        keys = {r["key"] for r in conn.execute("SELECT key FROM blacklist")}
        assert "3" * 32 in keys
    finally:
        conn.close()


# --------------------------------------------------------------------- cli --

def test_cli_blacklist_and_recommend(tmp_path, capsys):
    from osu_critique import cli

    bucket_corpus(tmp_path)
    assert cli.main(["blacklist", "add", "--map", "3" * 32,
                     "--outdir", str(tmp_path)]) == 0
    conn = index.connect(index.db_path(tmp_path))
    try:
        assert conn.execute("SELECT COUNT(*) FROM blacklist").fetchone()[0] == 1
    finally:
        conn.close()
    capsys.readouterr()

    assert cli.main(["recommend", "--json", "--outdir", str(tmp_path),
                     "--player", "you"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["player"] == "you"
    assert all(c["title"] != "new" for c in payload["recommendations"])


def test_cli_blacklist_list(tmp_path, capsys):
    from osu_critique import cli

    blacklist.add_map(tmp_path, "d" * 32)
    assert cli.main(["blacklist", "list", "--outdir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "1 maps" in out and "d" * 32 in out


def test_an_unscanned_library_is_reported_not_silently_empty(tmp_path):
    add_run(tmp_path, "a" * 32)
    result = recommend.build(tmp_path, player="you")
    assert "library scan" in result["error"]
    assert result["recommendations"] == []


# ------------------------------------------- recommender fixes (review 2026-11) --

def _rosu(sr, speed_notes=60.0, slider_factor=0.95):
    return {"stars": sr, "aim": 2.0, "speed": 2.0, "slider_factor": slider_factor,
            "speed_note_count": speed_notes, "aim_difficult_strain_count": 40.0,
            "speed_difficult_strain_count": 40.0}


def _speed_corpus(tmp_path, slider_factors=None, classes=None, runs=10):
    """Six maps, the three fast ones missing 8% against 2%."""
    for i, nps in enumerate((12.0, 12.0, 12.0, 3.0, 3.0, 3.0)):
        md5 = f"{i:032x}"
        extra = {}
        if slider_factors is not None:
            extra["rosu"] = _rosu(5.0, speed_notes=300 * nps / 15,
                                  slider_factor=slider_factors[i])
        if classes is not None:
            extra["classes"] = classes[i]
        add_map(tmp_path, md5, sr=5.0, speed=nps / 15, set_id=500 + i, **extra)
        for j in range(runs):
            add_run(tmp_path, md5, accuracy=0.90, miss=24 if nps > 6 else 6,
                    played_at=ago(10 + j), tag=f"{i}-{j}")


def test_a_lopsided_split_is_rejected_not_reported(tmp_path):
    """A median that lands on a pile of zeros makes "has any" the worse half."""
    zero = {"any_shape": 0.0, "any_walk": 0.05, "any_curve": 0.0, "keys": {}}
    some = {"any_shape": 0.0, "any_walk": 0.05, "any_curve": 0.4, "keys": {}}
    # 4 of 6 maps have no curves: the median lands on the zeros and the "worse"
    # half is a third of the runs
    _speed_corpus(tmp_path, classes=[some, some, zero, zero, zero, zero])
    skills = recommend.build(tmp_path, player="you")["skills"]
    assert "curve" not in {w["key"] for w in skills["weaknesses"]}
    assert "curve" not in {d["key"] for d in skills["dimensions"]}
    assert [d["key"] for d in skills["degenerate_splits"]] == ["curve"]


def test_correlated_weaknesses_collapse_into_one(tmp_path):
    """Two measures of the same thing at |r| ~ 0.8 are one weakness, not two."""
    factors = [1.0, 1.1, 1.05, 0.85, 0.95, 0.9]         # r = 0.88 with speed
    _speed_corpus(tmp_path, slider_factors=factors)
    skills = recommend.build(tmp_path, player="you")["skills"]
    assert len(skills["weaknesses"]) == 1
    kept = skills["weaknesses"][0]["key"]
    dropped = {"speed_notes", "slider_factor"} - {kept}
    entries = {d["key"]: d for d in skills["dimensions"]}
    assert entries[dropped.pop()]["redundant_with"] == kept
    assert recommend.WEAKNESS_CORRELATION < 0.9


def test_a_short_cut_is_not_a_pick(tmp_path):
    add_map(tmp_path, "a" * 32, sr=5.0, length_ms=50_000, title="cut")
    add_map(tmp_path, "b" * 32, sr=5.0, length_ms=70_000, title="proper")
    titles = [c["title"] for c in recommend.build(tmp_path, player="you")["recommendations"]]
    assert titles == ["proper"]


def test_packs_are_never_recommended(tmp_path):
    add_map(tmp_path, "a" * 32, sr=5.0, set_id=1, title="Jump Pack 2")
    add_map(tmp_path, "b" * 32, sr=5.0, set_id=2, title="Songs", artist="Various Artists")
    add_map(tmp_path, "c" * 32, sr=5.0, set_id=3, title="Aimslop Vol.3")
    add_map(tmp_path, "d" * 32, sr=5.0, set_id=4, title="Packed Lunch")  # not a pack
    result = recommend.build(tmp_path, player="you")
    assert [c["title"] for c in result["recommendations"]] == ["Packed Lunch"]
    assert result["counts"]["pack"] == 3


def test_unknown_status_is_excluded_and_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "online_statuses", lambda path=None: ({}, {}))
    add_map(tmp_path, "a" * 32, sr=5.0, set_id=1, title="graveyard", rank_status=None)
    add_map(tmp_path, "b" * 32, sr=5.0, set_id=2, title="loved", rank_status="loved")
    add_map(tmp_path, "c" * 32, sr=5.0, set_id=3, title="pending", rank_status="pending")
    result = recommend.build(tmp_path, player="you")
    assert [c["title"] for c in result["recommendations"]] == ["loved"]
    assert result["recommendations"][0]["status"] == "loved"
    assert result["counts"]["no_status"] == 2


def test_status_falls_back_to_online_db(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "online_statuses",
                        lambda path=None: ({"a" * 32: "ranked"}, {}))
    add_map(tmp_path, "a" * 32, sr=5.0, set_id=1, title="known", rank_status=None)
    add_map(tmp_path, "b" * 32, sr=5.0, set_id=2, title="unknown", rank_status=None)
    result = recommend.build(tmp_path, player="you")
    assert [c["title"] for c in result["recommendations"]] == ["known"]


def test_nothing_known_says_why(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "online_statuses", lambda path=None: ({}, {}))
    add_map(tmp_path, "a" * 32, sr=5.0, rank_status=None)
    result = recommend.build(tmp_path, player="you")
    assert result["recommendations"] == []
    assert "rank status" in result["notice"]


def test_online_db_statuses_and_offline_fill(tmp_path):
    import sqlite3
    db = tmp_path / "online.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE osu_beatmaps (beatmap_id INT, beatmapset_id INT, "
                 "checksum TEXT, approved INT)")
    conn.executemany("INSERT INTO osu_beatmaps VALUES (?, ?, ?, ?)", [
        (10, 1, "a" * 32, 1), (11, 1, "b" * 32, 4), (12, 2, "c" * 32, 0)])
    conn.commit()
    conn.close()
    by_md5, by_id = library.online_statuses(db)
    assert by_md5 == {"a" * 32: "ranked", "b" * 32: "loved"}
    assert by_id[11] == "loved"
    assert library.online_statuses(tmp_path / "missing.db") == ({}, {})

    out = tmp_path / "out"
    out.mkdir()
    add_map(out, "a" * 32, rank_status=None)
    add_map(out, "c" * 32, rank_status=None)
    conn = index.connect(index.db_path(out))
    try:
        assert library.enrich_status_offline(conn, db)["known"] == 1
        got = dict(conn.execute("SELECT beatmap_md5, rank_status FROM library_beatmaps"))
    finally:
        conn.close()
    assert got == {"a" * 32: "ranked", "c" * 32: None}


def test_new_maps_from_a_set_you_play_are_skipped(tmp_path):
    add_map(tmp_path, "a" * 32, sr=5.0, set_id=7, title="played diff")
    add_run(tmp_path, "a" * 32, accuracy=0.97, played_at=ago(3), tag="p0")
    add_map(tmp_path, "b" * 32, sr=5.0, set_id=7, title="sibling")
    add_map(tmp_path, "c" * 32, sr=5.0, set_id=8, title="elsewhere")
    result = recommend.build(tmp_path, player="you")
    assert [c["title"] for c in result["recommendations"]] == ["elsewhere"]
    assert result["counts"]["played_set"] == 1


def _improver_map(tmp_path, md5, accs, title):
    add_map(tmp_path, md5, sr=5.0, set_id=int(md5[:3], 16), title=title)
    for j, acc in enumerate(accs):
        add_run(tmp_path, md5, accuracy=acc, played_at=ago(30 - j), tag=f"{title}{j}")


def _improver_titles(tmp_path):
    return {c["title"] for c in recommend.build(tmp_path, player="you", limit=20)
            ["recommendations"] if c["bucket"] == "improver"}


def _anchor_band(tmp_path, median=0.95):
    """A map nobody recommends that fixes the 5.0★ band median at ``median``."""
    add_map(tmp_path, "f" * 32, sr=5.0, set_id=999, title="anchor", length_ms=20_000)
    for j in range(40):
        add_run(tmp_path, "f" * 32, accuracy=median, played_at=ago(60 + j), tag=f"anc{j}")


def test_improver_drops_plateaus_and_unclearable_maps(tmp_path):
    _anchor_band(tmp_path)
    # a dip after a good best: replay it
    _improver_map(tmp_path, "111" + "0" * 29, [0.96, 0.95, 0.80], "dip")
    # best below the band median but close, few attempts: fresh and clearable
    _improver_map(tmp_path, "222" + "0" * 29, [0.92, 0.93, 0.90], "fresh")
    # eight attempts, best set early, nothing since: a plateau
    _improver_map(tmp_path, "333" + "0" * 29,
                  [0.93, 0.90, 0.91, 0.90, 0.91, 0.90, 0.91, 0.90], "plateau")
    # best 20 pp under the median: out of clear range
    _improver_map(tmp_path, "444" + "0" * 29, [0.74, 0.75, 0.72], "too-hard")
    # past three attempts and the last one a step down: sliding
    _improver_map(tmp_path, "555" + "0" * 29, [0.90, 0.92, 0.93, 0.90], "sliding")
    assert _improver_titles(tmp_path) == {"dip", "fresh"}


def test_a_stale_library_withholds_titles_and_says_rescan(tmp_path):
    conn = index.connect(index.db_path(tmp_path))
    try:
        for i in range(5):
            feats = map_row(f"{i:032x}", sr=5.0, set_id=i, feature_version=2)
            feats.pop("rosu"), feats.pop("classes")
            library.upsert(conn, feats, mtime=1.0, size=1)
        conn.commit()
    finally:
        conn.close()
    result = recommend.build(tmp_path, player="you")
    assert result["basis"] == "stale-library"
    assert result["recommendations"] == []
    assert result["stale_library"]["old"] == 5
    assert "library scan --rebuild" in result["notice"]
    assert "rescan" in result["notice"]
    assert "note:" in "\n".join(recommend.render_lines(result))


def test_difficulty_only_on_a_fresh_library_says_what_it_is(tmp_path):
    add_map(tmp_path, "a" * 32, sr=5.0, set_id=1)
    result = recommend.build(tmp_path, player="you")
    assert result["basis"] == "difficulty-only"
    assert result["recommendations"]
    assert "not maps that train" in result["notice"]


def test_default_stretch_is_a_quarter_star(tmp_path):
    add_map(tmp_path, "a" * 32, sr=5.0, set_id=1)
    assert recommend.build(tmp_path, player="you")["stretch"] == 0.25


def test_shown_recommendations_are_logged_once_and_followed_up(tmp_path):
    add_map(tmp_path, "a" * 32, sr=5.0, set_id=1, title="one")
    first = recommend.build(tmp_path, player="you", log_shown=True)
    recommend.build(tmp_path, player="you", log_shown=True)   # same list: no new line
    lines = (tmp_path / recommend.LOG_NAME).read_text().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["maps"] == ["a" * 32]
    # a log is a side effect, never part of the answer
    assert first == recommend.build(tmp_path, player="you")
    # a play after the recommendation shows up as a follow-up
    add_run(tmp_path, "a" * 32, accuracy=0.93, played_at=ago(-1), tag="after")
    conn = index.open_readonly(tmp_path)
    try:
        follow = recommend.shown_follow_up(conn, tmp_path, "you")
    finally:
        conn.close()
    assert follow[0]["plays_after"] == 1 and follow[0]["cleared_after"] == 1


def test_recommend_cli_defaults_the_outdir(tmp_path, monkeypatch, capsys):
    """Without --outdir the command used to pass None into blacklist.load."""
    from osu_critique import cli
    add_map(tmp_path, "a" * 32, sr=5.0, set_id=1)
    monkeypatch.setenv("OSU_OUTDIR", str(tmp_path))
    assert cli.main(["recommend", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["recommendations"]
    assert (tmp_path / recommend.LOG_NAME).exists()


# ------------------------------------------------------ difficulty target --

def _ratchet_corpus(tmp_path):
    """Ten maps replayed 5x at 5.0 long ago; ten one-off pushes at 6.5 lately."""
    for i in range(10):
        md5 = f"{i:x}" * 31 + "a"
        add_map(tmp_path, md5, sr=5.0, set_id=900 + i)
        for k in range(5):
            add_run(tmp_path, md5, played_at=ago(200 + k), tag=f"base{i}_{k}")
    for i in range(10):
        md5 = f"{i:x}" * 31 + "b"
        add_map(tmp_path, md5, sr=6.5, set_id=950 + i)
        add_run(tmp_path, md5, played_at=ago(2), tag=f"push{i}")


def test_comfort_is_replayed_maps_not_the_recent_window(tmp_path):
    """One-off pushes, however many, never move comfort (the anti-ratchet rule)."""
    _ratchet_corpus(tmp_path)
    for i in range(70):  # plenty of recent runs, every one on a different 6.5 map
        md5 = f"{i:02x}" * 15 + "cc"
        add_map(tmp_path, md5, sr=6.5, set_id=2000 + i)
        add_run(tmp_path, md5, played_at=ago(1), tag=f"more{i}")
    result = recommend.build(tmp_path, player="you")
    assert result["comfort_sr"] == pytest.approx(5.0 - recommend.COMFORT_OFFSET_SR)
    assert result["skills"]["window"] == "90d"
    assert result["skills"]["ceiling_sr"] >= 5.0
    assert "replayed" in result["skills"]["comfort_basis"]
    assert "all history" in result["skills"]["comfort_basis"]


def test_comfort_follows_maps_replayed_recently(tmp_path):
    """Maps replayed within the window outrank an older replayed set."""
    _ratchet_corpus(tmp_path)
    for i in range(70):  # the ten 6.5 maps become replayed inside the window
        add_run(tmp_path, f"{i % 10:x}" * 31 + "b", played_at=ago(1), tag=f"more{i}")
    result = recommend.build(tmp_path, player="you")
    assert result["comfort_sr"] == pytest.approx(6.5 - recommend.COMFORT_OFFSET_SR)
    assert "last 90 d" in result["skills"]["comfort_basis"]


def test_picks_stay_below_the_ceiling_with_a_small_stretch(tmp_path):
    _ratchet_corpus(tmp_path)
    add_map(tmp_path, "c" * 32, sr=5.0, set_id=1, title="near")
    add_map(tmp_path, "d" * 32, sr=5.9, set_id=2, title="reach")
    add_map(tmp_path, "e" * 32, sr=6.5, set_id=3, title="ceiling")
    result = recommend.build(tmp_path, player="you", limit=10)
    titles = {c["title"]: c for c in result["recommendations"]}
    assert "near" in titles and "reach" not in titles and "ceiling" not in titles
    assert titles["near"]["sr_vs_comfort"] == pytest.approx(0.25)
    assert max(c["sr"] for c in result["recommendations"]) <= \
        result["comfort_sr"] + recommend.MAX_STRETCH_SR


@pytest.mark.parametrize("played_only", [False, True])
def test_failed_miss_rate_keeps_whole_map_denominator(tmp_path, played_only):
    md5 = "f" * 32
    add_run(tmp_path, md5, tag="partial", failed=True, n_objects=50, miss=5)
    path = tmp_path / "partial_metrics.json"
    doc = json.loads(path.read_text())
    doc["n_objects_map"] = 200
    if played_only:
        doc["played_only"] = True
    else:
        doc["n_objects"] = 200
        doc["counts_detected"]["miss"] += 150
        doc["trust"]["trustworthy"] = False
    path.write_text(json.dumps(doc))
    index.upsert_run(doc, path, outdir=tmp_path)
    with index.readonly(tmp_path) as conn:
        plays, _ = recommend._play_evidence(conn, "you", {md5: {"sr": 4.0}})
    assert len(plays) == 1
    assert plays[0]["miss_rate"] == 5 / 200
