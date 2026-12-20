"""The canonical play (``plays`` view + ``comparable``) and the two clocks.

Invariants from docs/OVERHAUL.md R1/R2:
- no aggregate counts a run id twice;
- a Relax run is never "best" for normal play;
- a pinned-player page never shows another player's run;
- the map's SR is its NM SR, a play's SR is mod-adjusted with the right key;
- ``played_at`` is naive UTC: compared in UTC, shown in local time.
"""

from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from osu_critique import index, recommend, scope, timeutil
from osu_critique.web import data
from test_index import metrics, open_db, write_run

MAP = "m" * 32
NO_MODS = {"DT": False, "HT": False, "HD": False, "HR": False, "NF": False,
           "FL": False, "EZ": False, "RX": False, "AP": False}


@pytest.fixture(autouse=True)
def no_lazer_scan(monkeypatch):
    monkeypatch.setattr(index._MapResolver, "_build", lambda self: {})


@contextmanager
def zone(tz: str):
    old = os.environ.get("TZ")
    os.environ["TZ"] = tz
    time.tzset()
    try:
        yield
    finally:
        os.environ["TZ"] = old if old is not None else "UTC"
        time.tzset()


def mods(**on):
    return {**NO_MODS, **on}


def corpus(tmp_path, stars=None):
    """me: NM 0.90, a duplicate export of NM 0.95, DT+HD 0.97, Relax 0.99,
    a failed 0.40; other: NM 0.995."""
    out = tmp_path / "out"
    write_run(out, metrics(tag="nm", replay="1" * 32, player="me", accuracy=0.90,
                           played_at="2026-10-01T10:00:00"))
    a = write_run(out, metrics(tag="dup_a", replay="2" * 32, player="me",
                               accuracy=0.95, played_at="2026-10-02T10:00:00"))
    b = write_run(out, metrics(tag="dup_b", replay="2" * 32, player="me",
                               accuracy=0.95, played_at="2026-10-02T10:00:00"))
    os.utime(a, (1_700_000_000, 1_700_000_000))
    os.utime(b, (1_700_000_100, 1_700_000_100))
    write_run(out, metrics(tag="dt", replay="3" * 32, player="me", accuracy=0.97,
                           mods=mods(DT=True, HD=True), mod_string="DTHD",
                           played_at="2026-10-03T10:00:00"))
    write_run(out, metrics(tag="rx", replay="4" * 32, player="me", accuracy=0.99,
                           mods=mods(RX=True), mod_string="RX",
                           aim_mode={"is_relax": True},
                           played_at="2026-10-04T10:00:00"))
    write_run(out, metrics(tag="fail", replay="5" * 32, player="me", accuracy=0.40,
                           failed_play=True, played_at="2026-10-05T10:00:00"))
    write_run(out, metrics(tag="haxor", replay="6" * 32, player="other",
                           accuracy=0.995, played_at="2026-10-06T10:00:00"))
    if stars is not None:
        (out / "stars_by_md5.json").write_text(json.dumps(stars))
    index.sweep(out)
    return out


# ------------------------------------------------------------------ plays ----

def test_plays_has_one_row_per_run_id_and_keeps_the_newest_artifact(tmp_path):
    conn = open_db(corpus(tmp_path))
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 7
    assert conn.execute("SELECT COUNT(*) FROM plays").fetchone()[0] == 6
    row = conn.execute("SELECT tag FROM plays WHERE run_id = ?", ("2" * 32,)).fetchone()
    assert row["tag"] == "dup_b" == index.get_run(conn, "2" * 32)["tag"]


def test_mod_family_ignores_hd_and_keeps_rate(tmp_path):
    conn = open_db(corpus(tmp_path))
    fam = dict(conn.execute("SELECT tag, mod_family FROM plays").fetchall())
    assert fam["dt"] == "DT" and fam["nm"] == "NM" and fam["rx"] == "NM"


def test_comparable_defaults_to_one_players_completed_nm_normal_play(tmp_path):
    conn = open_db(corpus(tmp_path))
    where, args = index.comparable(player="me")
    tags = {r["tag"] for r in conn.execute(
        "SELECT tag FROM plays WHERE 1" + where, args)}
    assert tags == {"nm", "dup_b"}
    where, args = index.comparable(player="me", mod_family=None, relax=None,
                                   failed=None, alias="p.")
    n = conn.execute("SELECT COUNT(*) FROM plays p WHERE 1" + where, args).fetchone()[0]
    assert n == 5


def test_readonly_handle_on_an_index_without_the_view_still_has_plays(tmp_path):
    out = corpus(tmp_path)
    conn = open_db(out)
    conn.execute("DROP VIEW plays")
    conn.commit()
    conn.close()
    ro = index.open_readonly(out)
    assert ro.execute("SELECT COUNT(*) FROM plays").fetchone()[0] == 6


# --------------------------------------------------------------- listings ----

def test_listing_counts_a_duplicate_once_and_never_crowns_relax_or_others(tmp_path):
    conn = open_db(corpus(tmp_path))
    card = data.list_maps(conn, player="me")["maps"][0]
    assert card["attempts"] == 5                     # dup counted once, other excluded
    assert card["best_acc"] == pytest.approx(0.97)   # DT counts, Relax and other do not
    assert card["relax_best_acc"] == pytest.approx(0.99)
    # mean over completed non-Relax plays, each run once: 0.90, 0.95, 0.97
    assert card["avg_acc"] == pytest.approx((0.90 + 0.95 + 0.97) / 3)


def test_map_page_shows_only_the_pinned_players_attempts(tmp_path):
    conn = open_db(corpus(tmp_path))
    page = data.map_page(conn, MAP, player="me")
    assert {a["player"] for a in page["attempts"]} == {"me"}
    assert page["n_attempts"] == 5
    assert page["other_players"] == 1
    assert page["best"]["tag"] == "dt"
    assert page["relax_best"]["tag"] == "rx"
    theirs = data.map_page(conn, MAP, player="other")
    assert theirs["best"]["tag"] == "haxor" and theirs["n_attempts"] == 1


# --------------------------------------------------------------------- SR ----

def test_dt_hd_play_finds_the_dt_star_rating_and_the_map_keeps_nm(tmp_path):
    out = corpus(tmp_path, stars={MAP: {"NM": 3.70, "DT": 5.12}})
    conn = open_db(out)
    sr = dict(conn.execute("SELECT tag, sr FROM plays").fetchall())
    assert sr["dt"] == pytest.approx(5.12)
    assert sr["nm"] == pytest.approx(3.70)
    assert index.map_sr(conn, MAP) == pytest.approx(3.70)
    assert data.list_maps(conn, player="me")["maps"][0]["sr"] == pytest.approx(3.70)
    assert data.map_page(conn, MAP, player="me")["sr"] == pytest.approx(3.70)


def test_a_missing_mod_key_is_null_not_the_nm_value(tmp_path):
    conn = open_db(corpus(tmp_path, stars={MAP: {"NM": 3.70}}))
    row = conn.execute("SELECT sr FROM plays WHERE tag = 'dt'").fetchone()
    assert row["sr"] is None


def test_sr_key_matches_the_cache_writer():
    assert index.sr_key("HDDT") == "DT"
    assert index.sr_key("NC") == "DT"
    assert index.sr_key("HD") == "NM"
    assert index.sr_key(None) == "NM"


# ------------------------------------------------------------------- time ----

def test_played_at_is_shown_in_local_time():
    with zone("Europe/Berlin"):
        # winter CET +1 (the replay tagged Insane_2026-11-16_1805)
        assert timeutil.play_label("2026-11-16T17:05:00") == "2026-11-16 18:05"
        # summer CEST +2
        assert timeutil.play_label("2026-06-20T12:11:00") == "2026-06-20 14:11"
        # late evening UTC is the next local day
        assert timeutil.play_label("2026-11-16T23:30:00", with_time=False) == "2026-11-17"
        # an explicit offset is honoured, not shifted twice
        assert timeutil.play_label("2026-11-16T17:05:00+00:00") == "2026-11-16 18:05"


def test_utc_now_is_the_played_at_clock():
    with zone("Europe/Berlin"):
        utc = datetime.now(timezone.utc).replace(tzinfo=None)
        drift = abs((timeutil.utc_now() - utc).total_seconds())
    assert drift < 5


def test_scope_window_days_are_local_days_in_utc():
    with zone("Europe/Berlin"):
        start, end = scope.window("2026-12-01", "2026-12-01")
    assert start == "2026-11-30T23:00:00"
    assert end == "2026-12-01T23:00:00"


def test_follow_up_reads_legacy_local_and_new_utc_stamps(tmp_path):
    out = corpus(tmp_path)
    log = out / recommend.LOG_NAME
    # a legacy stamp is naive local: 10:30 in Berlin (CEST) is 08:30Z, so the
    # 10:00Z play that day came after it. Read as UTC it would be missed.
    log.write_text(json.dumps({"player": "me", "maps": [MAP], "buckets": ["improver"],
                               "shown_at": "2026-10-02T10:30:00"}) + "\n")
    with zone("Europe/Berlin"):
        rec = recommend.shown_follow_up(open_db(out), out, player="me")[0]
    assert rec["first_shown"] == "2026-10-02T08:30:00"
    # the dup (10-02), dt, rx and fail, each once
    assert rec["plays_after"] == 4


def test_new_log_entries_carry_an_explicit_utc_offset(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    recommend.log_shown_recs(out, {"player": "me", "basis": "x", "stretch": 0,
                                   "recommendations": [{"beatmap_md5": MAP,
                                                        "bucket": "new"}]})
    entry = json.loads((out / recommend.LOG_NAME).read_text())
    assert entry["shown_at"].endswith("+00:00")
