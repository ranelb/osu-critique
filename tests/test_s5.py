"""OVERHAUL Part 1 §5: the play-next queue and the weekly goal.

Invariants:
- the queue is an authored sidecar: invalid md5s and duplicates never get in,
  junk in the file is dropped on load, order changes are explicit;
- an entry counts as played once a play of its map is newer than ``added``;
  "retry" restarts that clock, "clear played" drops only played entries;
- the routes validate the md5 and only redirect on-site;
- weeks start at local Monday 00:00 and are compared with ``played_at`` in UTC;
- a focus attempt is a non-Relax play on a map on the bad side of the top weak
  spot's split, the same side rule the trend uses.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

pytest.importorskip("fastapi", reason="web extra not installed")

from fastapi.testclient import TestClient  # noqa: E402

from osu_critique import dashboard, index, playqueue, recommend  # noqa: E402
from osu_critique.web.app import create_app  # noqa: E402

import test_dashboard as td  # noqa: E402
from test_dashboard import settings_file  # noqa: E402,F401
from test_web import no_lazer_scan  # noqa: E402,F401


@pytest.fixture
def out(tmp_path, settings_file):  # noqa: F811
    return td.build_corpus(tmp_path)


@pytest.fixture
def client(out):
    return TestClient(create_app(outdir=out, index_on_boot=False))


def backdate(out, md5, added="2000-01-01T00:00:00"):
    doc = json.loads(playqueue.path(out).read_text())
    for item in doc["items"]:
        if item["md5"] == md5:
            item["added"] = added
    playqueue.path(out).write_text(json.dumps(doc))


# ------------------------------------------------------------------ queue --

def test_add_refuses_junk_and_duplicates(out):
    assert playqueue.add(out, td.MAP_NEW, "new")
    assert not playqueue.add(out, td.MAP_NEW)              # already queued
    assert not playqueue.add(out, "not-an-md5")
    assert not playqueue.add(out, td.MAP_NEW.upper())      # md5s are lower hex
    assert [i["md5"] for i in playqueue.load(out)] == [td.MAP_NEW]


def test_load_drops_junk_in_the_file(out):
    playqueue.path(out).write_text(json.dumps({"items": [
        {"md5": td.MAP_NEW, "added": "x"}, {"md5": td.MAP_NEW}, "junk",
        {"md5": "<script>"}, {"md5": td.MAP_HARD, "why": "y" * 1000}]}))
    items = playqueue.load(out)
    assert [i["md5"] for i in items] == [td.MAP_NEW, td.MAP_HARD]
    assert len(items[1]["why"]) == 300
    playqueue.path(out).write_text("{not json")
    assert playqueue.load(out) == []


def test_full_queue_refuses(out, monkeypatch):
    monkeypatch.setattr(playqueue, "MAX_ITEMS", 2)
    assert playqueue.add(out, td.MAP_NEW) and playqueue.add(out, td.MAP_HARD)
    assert not playqueue.add(out, td.MAP_PLAYED)


def test_move_and_remove(out):
    for md5 in (td.MAP_NEW, td.MAP_HARD, td.MAP_PLAYED):
        playqueue.add(out, md5)
    playqueue.move(out, td.MAP_PLAYED, "up")
    assert [i["md5"] for i in playqueue.load(out)] == [td.MAP_NEW, td.MAP_PLAYED, td.MAP_HARD]
    playqueue.move(out, td.MAP_HARD, "top")
    assert [i["md5"] for i in playqueue.load(out)] == [td.MAP_HARD, td.MAP_NEW, td.MAP_PLAYED]
    playqueue.remove(out, td.MAP_NEW)
    assert [i["md5"] for i in playqueue.load(out)] == [td.MAP_HARD, td.MAP_PLAYED]


def test_view_tracks_plays_since_queued(out):
    playqueue.add(out, td.MAP_PLAYED, "replay")
    playqueue.add(out, td.MAP_NEW, "new")
    conn = index.open_readonly(out)
    try:
        fresh = playqueue.view(out, conn, "ran27")
        assert not fresh["items"][0]["played"]           # the plays are older
        assert fresh["next"]["md5"] == td.MAP_PLAYED
        backdate(out, td.MAP_PLAYED)
        v = playqueue.view(out, conn, "ran27")
        first = v["items"][0]
        assert first["played"] and first["n_since"] == 3
        assert first["best"] == pytest.approx(0.92) and first["before"] is None
        assert v["next"]["md5"] == td.MAP_NEW and v["n_played"] == 1
        assert first["name"].startswith("Artist — Played Map")
        assert playqueue.clear_played(out, conn, "ran27") == 1
    finally:
        conn.close()
    assert [i["md5"] for i in playqueue.load(out)] == [td.MAP_NEW]


# ----------------------------------------------------------------- routes --

def test_add_route_validates_and_the_dashboard_shows_it(client):
    assert client.post("/queue/add", data={"md5": "../etc"},
                       follow_redirects=False).status_code == 400
    r = client.post("/queue/add", data={"md5": td.MAP_NEW, "next": "/#w-recommend"},
                    follow_redirects=False)
    assert r.headers["location"] == "/?queued=added#w-recommend"
    again = client.post("/queue/add", data={"md5": td.MAP_NEW, "next": "https://evil.example/"},
                        follow_redirects=False)
    assert again.headers["location"] == "/?queued=already#w-queue"   # never off-site
    page = client.get("/?queued=added").text
    assert 'id="w-queue"' in page and "New Map" in page and "Queued." in page
    assert "<script>" not in client.get("/?queued=<script>").text.split("<main")[1]


def test_edit_routes(client):
    out = client.app.state.outdir
    for md5 in (td.MAP_NEW, td.MAP_HARD):
        client.post("/queue/add", data={"md5": md5})
    client.post("/queue/up", data={"md5": td.MAP_HARD})
    assert [i["md5"] for i in playqueue.load(out)] == [td.MAP_HARD, td.MAP_NEW]
    client.post("/queue/remove", data={"md5": td.MAP_HARD})
    assert [i["md5"] for i in playqueue.load(out)] == [td.MAP_NEW]
    assert client.post("/queue/explode", data={"md5": td.MAP_NEW}).status_code == 404
    assert client.post("/queue/remove", data={"md5": "x"}).status_code == 400


def test_retry_through_open_restarts_the_clock(client, monkeypatch):
    from osu_critique.web import app as web_app

    monkeypatch.setattr(web_app, "_launch_uri", lambda uri, exec_line=None: (True, ""))
    out = client.app.state.outdir
    client.post("/queue/add", data={"md5": td.MAP_PLAYED})
    backdate(out, td.MAP_PLAYED)
    assert "clear the 1 played" in client.get("/").text
    client.post("/open", data={"md5": td.MAP_PLAYED, "requeue": "1", "next": "/#w-queue"},
                follow_redirects=False)
    assert playqueue.load(out)[0]["added"] > "2000-01-01T00:00:00"
    assert "clear the 1 played" not in client.get("/").text


def test_map_page_offers_queue_then_says_queued(client):
    page = client.get(f"/map/{td.MAP_PLAYED}").text
    assert 'action="/queue/add"' in page
    client.post("/queue/add", data={"md5": td.MAP_PLAYED})
    assert 'action="/queue/add"' not in client.get(f"/map/{td.MAP_PLAYED}").text


# ------------------------------------------------------------ weekly goal --

def test_week_starts_are_local_mondays():
    starts = dashboard.week_starts(datetime(2026, 12, 9, 14, 30), weeks=3)
    assert starts == [datetime(2026, 12, 7), datetime(2026, 11, 30), datetime(2026, 11, 23)]
    # a Monday is its own week's start, Sunday night belongs to the week before
    assert dashboard.week_starts(datetime(2026, 12, 7, 0, 0), weeks=1) == [datetime(2026, 12, 7)]
    assert dashboard.week_starts(datetime(2026, 12, 6, 23, 59), weeks=1) == [datetime(2026, 11, 30)]


def add_play(out, tag, md5, local_time, relax=False, failed=False):
    doc = td.metrics_doc(tag, md5, 0.9, dashboard._to_utc(local_time))
    doc["aim_mode"] = {"is_relax": relax}
    doc["failed_play"] = failed
    path = out / f"{tag}_metrics.json"
    path.write_text(json.dumps(doc))
    index.upsert_run(doc, path, outdir=out)


def weak_spot_on(conn, md5):
    """A weakness whose bad (high) side holds ``md5``."""
    row = conn.execute(recommend.LIBRARY_SQL + " AND beatmap_md5 = ?", (md5,)).fetchone()
    key, value = next((k, v) for k, v in recommend._dimension_values(dict(row)).items()
                      if v is not None)
    return {"key": key, "label": "test spot", "split": value - 1e-6, "bad_side": "high"}


def test_weekly_goal_counts_this_week_and_the_weak_spot(out):
    now = datetime(2027, 3, 10, 12, 0)                     # a Wednesday, past the fixture
    add_play(out, "w1", td.MAP_PLAYED, datetime(2027, 3, 8, 0, 30))   # Monday, this week
    add_play(out, "w2", td.MAP_NEW, datetime(2027, 3, 9, 21, 0), failed=True)
    add_play(out, "w3", td.MAP_PLAYED, datetime(2027, 3, 9, 22, 0), relax=True)
    add_play(out, "w4", td.MAP_PLAYED, datetime(2027, 3, 7, 23, 30))  # Sunday, last week
    conn = index.open_readonly(out)
    try:
        weak = weak_spot_on(conn, td.MAP_PLAYED)
        # the fixture's maps share features, so MAP_NEW is on the weak side too
        skills = {"weaknesses": [weak], "trends": [{"key": weak["key"], "verdict": "closing"}]}
        g = dashboard.weekly_goal(conn, "ran27", {"goal_plays": 2, "goal_focus": 1},
                                  skills, now_local=now)
    finally:
        conn.close()
    assert g["attempts"] == 2                       # Relax out, the fail in
    assert g["completed"] == 1 and g["days"] == 2
    assert g["focus"] == 2 and g["met"]
    assert g["days_left"] == 4
    assert g["weakness"]["verdict"] == "closing"
    last = g["history"][0]
    assert last["start"] == "2027-03-01" and last["attempts"] == 1 and not last["met"]


def test_weekly_goal_without_a_weak_spot_counts_attempts_only(out):
    conn = index.open_readonly(out)
    try:
        g = dashboard.weekly_goal(conn, "ran27", {"goal_plays": 0, "goal_focus": 5}, {},
                                  now_local=datetime(2026, 12, 9))
    finally:
        conn.close()
    assert g["weakness"] is None and g["met"]       # nothing to focus on is not a miss


def test_goal_settings_are_normalised_and_saved(client, settings_file):  # noqa: F811
    s = dashboard.normalise({"goal_plays": "35", "goal_focus": 999})
    assert s["goal_plays"] == 35 and s["goal_focus"] == dashboard.defaults()["goal_focus"]
    assert dashboard.normalise({"goal_plays": "x"})["goal_plays"] == 20
    client.post("/settings", data={"player": "", "stretch": "0.5", "cards": "6",
                                   "bucket": ["new", "improver"], "goal_plays": "50",
                                   "goal_focus": "0", "w:goal": "on"})
    doc = json.loads(settings_file.read_text())
    assert doc["goal_plays"] == 50 and doc["goal_focus"] == 0
    page = client.get("/").text
    assert 'id="w-goal"' in page and "/ 50" in page
