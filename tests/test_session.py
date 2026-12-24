"""OVERHAUL R4: the last-session view, digest health, pending count, status cache.

Invariants:
- a session is the newest play and every earlier one reachable with gaps under
  30 minutes; another player's plays neither join it nor split it;
- each run is ranked against *earlier* runs of its own mod family and star
  band; Relax and failed runs are listed but never scored;
- a digest whose ingest lost replays is the headline (render, feed, dashboard),
  never "Nothing new" and never hidden as empty;
- ``pending`` counts exports newer than the ingest watermark plus the retry queue;
- ``status`` reads the cache and makes no API call without ``--refresh``.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from osu_critique import dashboard, digest, index
from test_index import metrics, open_db, write_run

MAP = "m" * 32
T0 = datetime(2026, 12, 7, 18, 0, 0)


@pytest.fixture(autouse=True)
def no_lazer_scan(monkeypatch):
    monkeypatch.setattr(index._MapResolver, "_build", lambda self: {})


def at(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def run(out, n, minutes, player="me", **over):
    doc = metrics(tag=f"r{n:03d}", replay=f"{n:032d}", player=player,
                  played_at=at(minutes), **over)
    write_run(out, doc)


def corpus(tmp_path, extra=()):
    """Six earlier NM runs a day before (the band history), then tonight:
    18:00, 18:20, 18:45 (one session), and 17:00 an hour before (not in it)."""
    out = tmp_path / "out"
    (out).mkdir(parents=True)
    (out / "stars_by_md5.json").write_text(json.dumps({MAP: {"NM": 5.1, "DT": 7.0}}))
    for i in range(6):
        run(out, i, -24 * 60 + i * 10)          # history, a day earlier
    run(out, 10, -60)                           # 17:00: an hour before the session
    run(out, 11, 0)
    run(out, 12, 20)
    run(out, 13, 45)
    for args in extra:
        run(out, *args[:2], **(args[2] if len(args) > 2 else {}))
    index.sweep(out)
    return out


def test_session_is_the_newest_run_of_plays_under_thirty_minutes_apart(tmp_path):
    out = corpus(tmp_path, extra=[(20, 30, {"player": "other"})])
    s = dashboard.session(open_db(out), "me")
    assert [r["run_id"] for r in s["runs"]] == [f"{n:032d}" for n in (13, 12, 11)]
    assert s["n_runs"] == 3 and s["minutes"] == 45
    assert s["gap_minutes"] == dashboard.SESSION_GAP_MINUTES == 30


def test_a_gap_of_exactly_thirty_minutes_ends_the_session(tmp_path):
    out = corpus(tmp_path, extra=[(14, 75)])     # 18:45 -> 19:15 is 30 min
    s = dashboard.session(open_db(out), "me")
    assert [r["run_id"] for r in s["runs"]] == [f"{14:032d}"]


def test_each_run_is_ranked_against_its_earlier_band_and_relax_is_not(tmp_path):
    rx = {"mods": {**metrics()["mods"], "RX": True}, "mod_string": "RX",
          "aim_mode": {"is_relax": True}}
    out = corpus(tmp_path, extra=[(15, 50, rx)])
    s = dashboard.session(open_db(out), "me")
    by = {r["run_id"]: r for r in s["runs"]}
    relax = by[f"{15:032d}"]
    assert relax["unscored"] == "relax" and relax["timing"] is None
    first = by[f"{11:032d}"]
    # 18:00 sees the six history runs and the 17:00 one, never 18:20 or 18:45
    assert first["unscored"] is None
    assert first["timing"]["n"] == 7 and first["timing"]["pct"] is not None
    assert by[f"{13:032d}"]["timing"]["n"] == 9
    # three scored runs: fewer than a session needs for a figure
    assert s["n_scored"] == 3
    assert s["summary"]["timing"]["enough"] is False


def test_a_new_widget_lands_at_its_catalogue_position():
    stored = [{"id": w, "on": True, "window": None}
              for w in ("recommend", "weakspots", "trend")]
    order = [w["id"] for w in dashboard.normalise({"widgets": stored})["widgets"]]
    assert order[0] == "session"
    stored = [{"id": "trend", "on": True, "window": 26},
              {"id": "recommend", "on": False, "window": None}]
    order = [w["id"] for w in dashboard.normalise({"widgets": stored})["widgets"]]
    assert order == ["session", "goal", "queue", "trend", "recommend", "weakspots"]


# ----------------------------------------------------------- digest health --

FAILED_INGEST = {"candidates": 65, "analysed": 0, "known": 17, "failed": 48,
                 "seconds": 4.0, "errors": {"ValueError": 48},
                 "first_error": "ValueError: unsupported replay version"}


def write_digest(out, stem, n_runs=0, ingest=None):
    d = digest.digests_dir(out)
    d.mkdir(parents=True, exist_ok=True)
    doc = {"generated": "2026-12-07T23:02:00", "n_runs": n_runs, "n_maps": 0,
           "window_from": "2026-12-07T10:00:00", "window_label": "07 Dec 10:00",
           "runs": [], "maps": [], "history": {}, "ingest": ingest or {}}
    (d / f"{stem}.json").write_text(json.dumps(doc))
    (d / f"{stem}.md").write_text(digest.render(doc))


def test_health_line_names_the_count_the_kinds_and_the_retry():
    line = digest.health_line(FAILED_INGEST)
    assert line.startswith("48 of 65 replays failed to analyse")
    assert "ValueError ×48" in line and "retried" in line
    assert digest.health_line({"failed": 0, "candidates": 3}) is None
    assert digest.health_line(None) is None


def test_pending_counts_new_exports_and_the_retry_queue(tmp_path, monkeypatch):
    out = tmp_path / "out"
    write_digest(out, "2026-12-07_2302", ingest=FAILED_INGEST)
    digest._write_ingest_marker(out, 1000.0)
    digest.failed_path(out).write_text(json.dumps({"/a.osr": "ValueError: x",
                                                   "/b.osr": "OSError: y"}))
    monkeypatch.setattr(digest, "_export_mtimes", lambda: [900.0, 1000.0, 1001.0, 2e9])
    p = digest.pending(out)
    assert p["exported"] == 2 and p["failed"] == 2
    assert p["failed_kinds"] == ["OSError", "ValueError"]
    assert p["last"]["health"].startswith("48 of 65")
    digest.failed_path(out).unlink()
    assert digest.pending(out)["last"]["health"] is None


def test_a_failing_digest_is_shown_in_the_feed_and_on_the_dashboard(tmp_path, monkeypatch):
    pytest.importorskip("fastapi", reason="web extra not installed")
    from fastapi.testclient import TestClient
    from osu_critique.web.app import create_app

    monkeypatch.setattr(dashboard, "settings_path", lambda: tmp_path / "none.json")
    monkeypatch.setattr(digest, "_export_mtimes", lambda: [])
    out = corpus(tmp_path)
    write_digest(out, "2026-12-06_2000")                       # truly empty
    write_digest(out, "2026-12-07_2302", ingest=FAILED_INGEST)  # failed, 0 runs
    digest.failed_path(out).write_text(json.dumps({"/a.osr": "ValueError: x"}))
    client = TestClient(create_app(outdir=out, index_on_boot=False))
    feed = client.get("/feed?tab=digests").text
    assert "48 of 65 replays failed to analyse" in feed
    assert "unsupported replay version" in feed
    assert "1 empty one hidden" in feed
    home = client.get("/")
    assert home.status_code == 200
    assert 'id="digest-health"' in home.text and "48 of 65" in home.text
    assert 'id="w-session"' in home.text
    assert home.text.index('id="w-session"') < home.text.index('id="w-recommend"')


@pytest.mark.parametrize("ingest, queued, newer", [
    (FAILED_INGEST, False, False),                 # recovered: queue is empty
    ({"candidates": 65, "failed": 48}, True, False),   # predates the queue
    (FAILED_INGEST, True, True),                   # a later digest replaced it
])
def test_a_stale_failure_warning_is_not_shown(tmp_path, monkeypatch,
                                              ingest, queued, newer):
    pytest.importorskip("fastapi", reason="web extra not installed")
    from fastapi.testclient import TestClient
    from osu_critique.web.app import create_app

    monkeypatch.setattr(dashboard, "settings_path", lambda: tmp_path / "none.json")
    monkeypatch.setattr(digest, "_export_mtimes", lambda: [])
    out = corpus(tmp_path)
    write_digest(out, "2026-12-07_2302", ingest=ingest)
    if newer:
        write_digest(out, "2026-12-19_1856", ingest={"failed": 0, "errors": {}})
    if queued:
        digest.failed_path(out).write_text(json.dumps({"/a.osr": "ValueError: x"}))
    client = TestClient(create_app(outdir=out, index_on_boot=False))
    assert "replays failed to analyse" not in client.get("/feed?tab=digests").text
    assert 'id="digest-health"' not in client.get("/").text


def test_digest_now_from_the_dashboard_returns_there(tmp_path, monkeypatch):
    pytest.importorskip("fastapi", reason="web extra not installed")
    from fastapi.testclient import TestClient
    from osu_critique.web.app import create_app

    monkeypatch.setattr(digest, "build", lambda **kw: {"n_runs": 0, "path": "x"})
    out = corpus(tmp_path)
    client = TestClient(create_app(outdir=out, index_on_boot=False))
    r = client.post("/feed/digest", data={"next": "/"}, follow_redirects=False)
    assert r.headers["location"] == "/"
    r = client.post("/feed/digest", data={"next": "https://evil.example/"},
                    follow_redirects=False)
    assert r.headers["location"] == "/feed"


# ------------------------------------------------------------------ status --

def test_status_reads_the_cache_and_never_calls_the_api_by_default(tmp_path, monkeypatch, capsys):
    from osu_critique import cli
    from osu_critique.io import status as S

    out = tmp_path / "out"
    write_run(out, metrics(tag="a", replay="a" * 32, beatmap="a" * 32))
    write_run(out, metrics(tag="b", replay="b" * 32, beatmap="b" * 32))
    (out / "beatmap_status.json").write_text(json.dumps({"1": {"status": "ranked"}}))
    monkeypatch.setattr(S, "beatmap_ids", lambda idx, md5s: {"a" * 32: 1, "b" * 32: 2})

    def boom(*a, **k):
        raise AssertionError("the API was called")

    monkeypatch.setattr(S, "fetch_statuses", boom)
    monkeypatch.setattr("osu_critique.profile._get_token", boom)
    assert cli.main(["status", str(out)]) == 0
    text = capsys.readouterr().out
    assert "1 of them not in the cache yet" in text and "--refresh" in text
    assert "ranked" in text

    calls = []
    monkeypatch.setattr(S, "fetch_statuses",
                        lambda ids, token, log=print: calls.append(ids) or {})
    monkeypatch.setattr("osu_critique.profile._get_token", lambda c, s: "t")
    monkeypatch.setattr("osu_critique.config.osu_client_id", lambda: "id")
    monkeypatch.setattr("osu_critique.config.osu_client_secret", lambda: "secret")
    assert cli.main(["status", str(out), "--refresh"]) == 0
    assert calls == [[2]]
