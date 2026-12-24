"""Partial plays built from synthetic replays, including post-fail frames."""
import json
from pathlib import Path

import pytest

from osu_critique import coach, report
from osu_critique.cli import _aggregate, render_report

FIX = Path(__file__).parent / "fixtures"


def play(monkeypatch, tmp_path, name="synth_clean", rank="F", counts=None, **changes):
    path = FIX / f"{name}.osr"
    replay = report.load_replay(path)
    if counts is not None:
        replay.count_300, replay.count_100, replay.count_50, replay.count_miss = counts
    for key, value in changes.items():
        setattr(replay, key, value)
    monkeypatch.setattr(report, "load_replay", lambda _: replay)
    monkeypatch.setattr(report, "read_score_meta", lambda _: {"rank": rank} if rank else None)
    return report.analyze(path, path.with_suffix(".osu"), outdir=tmp_path)


def test_failed_prefix_reaches_all_readers(monkeypatch, tmp_path):
    m = play(monkeypatch, tmp_path, "synth_mismatch", life_bar_graph=[])
    assert m["played_only"] and m["failed_play"] and not m["map_version_mismatch"]
    assert m["n_objects"] == m["aim_mode"]["n"] == 20
    assert m["n_objects_map"] == 40
    assert m["counts_detected"] == m["counts_recorded"]
    assert m["trust"]["trustworthy"] and not m["trust"]["abs_delta_total"]
    assert sum(p["n"] for p in m["patterns"].values()) == 20
    assert sum(p["n"] for p in m["profile"]["composition"]) == 20
    assert not m["autopsy"]["misses"]["rows"]
    assert len(json.loads((tmp_path / "run_objects.json").read_text())["objects"]) == 20
    text = render_report(m)
    assert "Only the played part" in text and "Primary target:" not in text
    assert "judgement differs" not in text


@pytest.mark.parametrize("name,scale", [("synth_dt", 2/3), ("synth_htm", 4/3)])
def test_rate_and_post_fail_presses(monkeypatch, tmp_path, name, scale):
    m = play(monkeypatch, tmp_path, name, counts=(12, 0, 0, 0))
    assert m["time_scale"] == scale
    assert m["n_objects"] == 12
    assert m["whiffed_presses"] == 0
    assert m["counts_detected"]["miss"] == 0


def test_failed_prefix_still_has_to_pass_trust(monkeypatch, tmp_path):
    m = play(monkeypatch, tmp_path, counts=(6, 0, 0, 6))
    assert m["n_objects"] == 12
    assert not m["trust"]["within_tolerance"]
    assert not m["trust"]["trustworthy"]
    assert "judgement differs" in render_report(m)


def test_final_object_fail_and_wrong_map(monkeypatch, tmp_path):
    m = play(monkeypatch, tmp_path, beatmap_md5="f" * 32)
    assert m["failed_play"] and m["n_objects"] == m["n_objects_map"]
    assert m["map_version_mismatch"] and not m["trust"]["trustworthy"]


def test_no_judgements(monkeypatch, tmp_path):
    m = play(monkeypatch, tmp_path, counts=(0, 0, 0, 0), actions=[])
    assert m["n_objects"] == 0 and not m["patterns"]
    assert m["accuracy"] is None and not m["trust"]["trustworthy"]
    assert "Accuracy n/a" in render_report(m)
    assert "FAILED" in coach.build_multi_user_message([("empty", m)])
    _aggregate([m])


@pytest.mark.parametrize("rank,nf", [("A", False), (None, True)])
def test_early_replay_without_fail(monkeypatch, tmp_path, rank, nf):
    m = play(monkeypatch, tmp_path, "synth_mismatch", rank=rank, no_fail=nf)
    assert not m["failed_play"] and "played_only" not in m
    assert m["map_version_mismatch"] and not m["trust"]["trustworthy"]
    assert m["n_objects"] == m["n_objects_map"]


def test_relax_aim_stops_at_fail(monkeypatch, tmp_path):
    m = play(monkeypatch, tmp_path, "synth_rx", counts=(15, 0, 0, 0))
    assert m["aim_mode"]["is_relax"] and m["aim_mode"]["n"] == 15
    assert m["n_objects_map"] == 60


def test_real_miss_at_boundary_and_unreached_slider(monkeypatch, tmp_path):
    import hashlib

    replay_path = FIX / "synth_clean.osr"
    path = tmp_path / "short.osu"
    text = replay_path.with_suffix(".osu").read_text()
    text = text.replace("400.0,192.0,1500,1,0", "400,192,1500,2,0,L|320:192,1,80")
    text = text.replace("100.0,192.0,2000,1,0", "100,192,2000,2,0,L|180:192,1,80")
    path.write_text(text)
    r = report.load_replay(replay_path)
    r.beatmap_md5 = hashlib.md5(path.read_bytes()).hexdigest()
    r.count_300, r.count_100, r.count_50, r.count_miss = 1, 0, 0, 1
    r.actions = [a for a in r.actions if a.offset.total_seconds() < 1.4]
    monkeypatch.setattr(report, "load_replay", lambda _: r)
    meta = {"rank": "F", "statistics": {"slider_tail_hit": 0},
            "maximum_statistics": {"slider_tail_hit": 2}}
    monkeypatch.setattr(report, "read_score_meta", lambda _: meta)
    m = report.analyze(replay_path, path, outdir=tmp_path)
    assert m["sliders"]["n"] == m["profile"]["sliders"]["n"] == 1
    assert m["slider_truth"] is None and m["score_meta"] == meta
    assert sum(q["miss"] for q in m["quarters"]) == 1
    assert m["counts_detected"]["miss"] == 1
    assert [row["i"] for row in m["autopsy"]["misses"]["rows"]] == [1]


def test_short_legacy_deficit_requires_evidence(monkeypatch, tmp_path):
    from datetime import timedelta

    m = play(monkeypatch, tmp_path, rank=None, counts=(16, 2, 1, 0),
             life_bar_graph=[(timedelta(seconds=10), 0.0)])
    assert m["failed_play"] and m["n_objects"] == 19


@pytest.mark.parametrize("graph", [None, "", "nan|0", "bad|offset", "1|1,broken"])
def test_missing_or_malformed_life_graph(monkeypatch, graph):
    from osu_critique.io import replay

    monkeypatch.setattr(replay, "_consume_string", lambda _: graph)
    assert replay._consume_life_bar_graph(b"") == []
