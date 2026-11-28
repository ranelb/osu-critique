"""The aimslop taste tag: slop features, the model, the recommender filter.

Synthetic data only. The repository carries no collection and no model; every
verdict here is checked against numbers the test chose.
"""
from __future__ import annotations

import json
import math

import numpy as np
import pytest
from test_recommend import add_map, ago, add_run, bucket_corpus, map_row  # noqa: F401

from osu_critique import aimslop, cli, index, library, recommend
from osu_critique.metrics import slop


# ------------------------------------------------------------------ features --

def obj(i, x, y, dt=250, kind="Circle", **extra):
    o = {"t": i * dt, "end": i * dt, "x": x, "y": y, "kind": kind}
    o.update(extra)
    return o


def with_spacing(objs, radius=30.0):
    for i, o in enumerate(objs):
        if i == 0:
            o["spacing_r"] = None
            continue
        p = objs[i - 1]
        o["spacing_r"] = math.hypot(o["x"] - p.get("end_x", p["x"]),
                                    o["y"] - p.get("end_y", p["y"])) / radius
    return objs


def test_snap_chains_count_runs_of_wide_legs():
    assert slop.snap_chains([5, 5, 5, 5, 5, 1, 4.0, 4.0]) == (5, 5)
    assert slop.snap_chains([5, 5, 5, 1]) == (3, 0)        # too short to be a chain
    assert slop.snap_chains([]) == (0, 0)


def test_back_and_forth_wide_snaps_are_a_slop_shape():
    pts = [(60, 100), (460, 100)] * 10
    objs = with_spacing([obj(i, x, y) for i, (x, y) in enumerate(pts)])
    for i in range(2, len(objs)):
        objs[i]["angle_deg"] = 180.0
    f = slop.features(objs, 30.0)
    assert f["snap_chain_max"] == 19
    assert f["pingpong_share"] == 1.0
    assert f["axis_share"] == 1.0                         # purely horizontal
    assert f["gap_mode_share"] == 1.0 and f["gap_kinds"] == 1
    assert f["gap_cv"] == 0.0
    assert f["speed_p90"] == pytest.approx(400 / 250)
    assert f["speed_fast_share"] == 1.0


def test_stream_has_no_chain_and_slow_cursor():
    objs = with_spacing([obj(i, 100 + 20 * (i % 5), 100, dt=100) for i in range(40)])
    f = slop.features(objs, 30.0)
    assert f["snap_chain_max"] == 0
    assert f["speed_fast_share"] == 0.0
    assert f["pingpong_share"] is None                    # no angle data


def test_irregular_rhythm_is_not_monotone():
    gaps = [100, 250, 130, 400, 90, 310] * 6
    objs, t = [], 0
    for i, g in enumerate(gaps):
        t += g
        objs.append({"t": t, "end": t, "x": 100.0 + i, "y": 100.0, "kind": "Circle"})
    f = slop.features(with_spacing(objs), 30.0)
    assert f["gap_mode_share"] < 0.3 and f["gap_cv"] > 0.4


def test_slider_speed_uses_path_and_repeats():
    objs = [obj(0, 0, 0), obj(1, 100, 0, kind="Slider", end=250 + 500,
                              slider_path_px=100.0, repeats=2, end_x=100, end_y=0)]
    f = slop.features(with_spacing(objs), 30.0)
    assert f["slider_speed_med"] == pytest.approx(100 * 2 / 500)
    assert f["slider_len_r_med"] == pytest.approx(100 / 30, rel=1e-2)


# ------------------------------------------------------------------- model --

def slop_block(chain=0.0):
    return {"snap_chain_max": int(chain * 20), "snap_chain_share": chain,
            "speed_p90": 0.5 + chain, "speed_p95": 0.6 + chain,
            "speed_fast_share": chain, "gap_mode_share": 0.4 + 0.4 * chain,
            "gap_kinds": 3, "gap_cv": 0.5 - 0.3 * chain, "pingpong_share": chain / 2,
            "axis_share": chain / 2, "slider_speed_med": 0.5, "slider_len_r_med": 3.0}


def build_library(outdir, n_sets=60, with_slop=True):
    """Sets of two difficulties; every third set is "slop-like". Returns member md5s."""
    rng = np.random.default_rng(7)
    members = []
    for s in range(n_sets):
        is_slop = s % 3 == 0
        for d in range(2):
            md5 = f"{s:04x}{d:02x}".ljust(32, "0")
            jitter = float(rng.normal(0, 0.03))
            kw = dict(
                set_id=1000 + s, sr=5.0 + 0.1 * d,
                length_ms=int((80_000 if is_slop else 160_000) * (1 + jitter)),
                flow_share=(0.05 if is_slop else 0.30) + jitter,
                anti_flow_share=(0.6 if is_slop else 0.2) + jitter,
                jump_share=(0.5 if is_slop else 0.2) + jitter)
            if with_slop:
                kw["slop"] = slop_block(0.8 if is_slop else 0.1)
            add_map(outdir, md5, **kw)
            if is_slop:
                members.append(md5)
    return members


def test_train_separates_a_synthetic_collection(tmp_path):
    members = build_library(tmp_path)
    conn = index.open_readonly(tmp_path)
    try:
        model = aimslop.train(conn, {"name": "mine", "md5s": set(members)}, tmp_path)
        assert model["cv"]["auc"] > 0.95
        assert model["cv"]["recall_top20"] > 0.5
        assert model["cv"]["n_positive"] == len(members)
        rows = [dict(r) for r in conn.execute("SELECT * FROM library_beatmaps")]
    finally:
        conn.close()
    assert aimslop.model_path(tmp_path).exists()
    tags = aimslop.annotate(rows, aimslop.load_model(tmp_path))
    tagged = {m for m, t in tags.items() if t["tag"]}
    assert 0.15 < len(tagged) / len(tags) < 0.25            # ~ the top 20 %
    assert len(tagged & set(members)) / len(tagged) > 0.9
    top = next(t for m, t in tags.items() if t["tag"])
    assert top["why"] and 80 <= top["percentile"] <= 100


def test_annotate_is_deterministic_and_percentiles_are_ranks(tmp_path):
    members = build_library(tmp_path)
    conn = index.open_readonly(tmp_path)
    try:
        model = aimslop.train(conn, {"name": "m", "md5s": set(members)}, tmp_path)
        rows = [dict(r) for r in conn.execute("SELECT * FROM library_beatmaps")]
    finally:
        conn.close()
    a, b = aimslop.annotate(rows, model), aimslop.annotate(list(reversed(rows)), model)
    assert a == b
    pcts = sorted(t["percentile"] for t in a.values())
    assert 0 < pcts[0] < 5 and 95 < pcts[-1] <= 100


def test_too_few_collection_maps_in_the_library_is_refused(tmp_path):
    build_library(tmp_path, n_sets=10)
    conn = index.open_readonly(tmp_path)
    try:
        with pytest.raises(ValueError, match="collection maps"):
            aimslop.train(conn, {"name": "m", "md5s": {"f" * 32}}, tmp_path, write=False)
    finally:
        conn.close()


def test_old_feature_rows_are_not_trainable(tmp_path):
    build_library(tmp_path, with_slop=False)
    conn = index.open_readonly(tmp_path)
    try:
        with pytest.raises(ValueError, match="library scan --rebuild"):
            aimslop.train(conn, {"name": "m", "md5s": set()}, tmp_path, write=False)
    finally:
        conn.close()


def test_no_model_means_no_tag(tmp_path):
    assert aimslop.load_model(tmp_path) is None
    assert aimslop.annotate([], None) == {}
    assert aimslop.status(tmp_path) == {"available": False, "model": None}


def test_a_model_for_another_feature_version_is_ignored(tmp_path):
    members = build_library(tmp_path)
    conn = index.open_readonly(tmp_path)
    try:
        model = aimslop.train(conn, {"name": "m", "md5s": set(members)}, tmp_path)
    finally:
        conn.close()
    model["feature_version"] = library.FEATURE_VERSION - 1
    aimslop.model_path(tmp_path).write_text(json.dumps(model))
    assert aimslop.load_model(tmp_path) is None
    aimslop.model_path(tmp_path).write_text("not json")
    assert aimslop.load_model(tmp_path) is None


def test_collection_sidecar_shapes(tmp_path):
    (tmp_path / "collections").mkdir()
    (tmp_path / "collections" / "mine.json").write_text(
        json.dumps({"name": "mine", "md5s": ["AB" * 16, "", "ab" * 16]}))
    c = aimslop.load_collection("mine", tmp_path)
    assert c == {"name": "mine", "md5s": {"ab" * 16}}
    p = tmp_path / "bare.json"
    p.write_text(json.dumps(["cd" * 16]))
    assert aimslop.load_collection(str(p))["md5s"] == {"cd" * 16}
    p.write_text(json.dumps({"name": "x"}))
    with pytest.raises(ValueError):
        aimslop.load_collection(str(p))


def test_auc_and_recall_helpers():
    y = [1, 1, 0, 0, 0]
    assert aimslop.auc([5, 4, 3, 2, 1], y) == 1.0
    assert aimslop.auc([1, 1, 1, 1, 1], y) == 0.5
    assert aimslop.recall_at_top([5, 4, 3, 2, 1], y, 0.4) == 1.0
    assert aimslop.average_precision([5, 4, 3, 2, 1], y) == 1.0


# -------------------------------------------------------- recommender / UI --

def corpus_with_model(tmp_path):
    """The shared bucket corpus, plus slop-tagged and plain new maps and a model."""
    bucket_corpus(tmp_path)
    members = build_library(tmp_path)
    conn = index.open_readonly(tmp_path)
    try:
        aimslop.train(conn, {"name": "mine", "md5s": set(members)}, tmp_path)
    finally:
        conn.close()
    return set(members)


def test_default_pick_is_unchanged_by_the_tag(tmp_path):
    bucket_corpus(tmp_path)
    members = build_library(tmp_path)
    before = recommend.build(tmp_path, player="you", limit=50)
    conn = index.open_readonly(tmp_path)
    try:
        aimslop.train(conn, {"name": "mine", "md5s": set(members)}, tmp_path)
    finally:
        conn.close()
    after = recommend.build(tmp_path, player="you", limit=50)
    strip = lambda r: [{k: v for k, v in c.items() if k != "aimslop"}   # noqa: E731
                       for c in r["recommendations"]]
    assert strip(after) == strip(before)                 # tag only: same maps, same order
    assert any("aimslop" in c for c in after["recommendations"])
    assert not any("aimslop" in c for c in before["recommendations"])
    assert "slop" not in before


def test_filter_only_and_hide(tmp_path):
    corpus_with_model(tmp_path)
    allr = recommend.build(tmp_path, player="you", limit=200)["recommendations"]
    only = recommend.build(tmp_path, player="you", limit=200, slop="only")
    hide = recommend.build(tmp_path, player="you", limit=200, slop="hide")
    tagged = {c["beatmap_md5"] for c in allr if c.get("aimslop", {}).get("tag")}
    assert tagged
    flag = lambda c: bool((c.get("aimslop") or {}).get("tag"))   # noqa: E731
    assert only["recommendations"] and all(flag(c) for c in only["recommendations"])
    assert hide["recommendations"] and not any(flag(c) for c in hide["recommendations"])
    assert only["counts"]["slop_filtered"] > 0
    assert only["slop"]["filter"] == "only"
    # the PR #8/#10 rules still hold under the filter: status, packs, gates
    assert all(c["status"] in library.RECOMMENDABLE for c in only["recommendations"])


def test_filter_without_a_model_is_a_no_op(tmp_path):
    bucket_corpus(tmp_path)
    plain = recommend.build(tmp_path, player="you", limit=20)
    asked = recommend.build(tmp_path, player="you", limit=20, slop="only")
    assert plain == asked
    assert "slop_filtered" not in asked["counts"]


def test_cli_flags_and_commands(tmp_path, capsys):
    members = build_library(tmp_path)
    bucket_corpus(tmp_path)
    (tmp_path / "collections").mkdir()
    (tmp_path / "collections" / "mine.json").write_text(
        json.dumps({"name": "mine", "md5s": sorted(members)}))
    out = str(tmp_path)
    assert cli.main(["aimslop", "status", "--outdir", out]) == 1       # no model yet
    assert "Nothing is tagged" in capsys.readouterr().out
    assert cli.main(["aimslop", "train", "mine", "--outdir", out]) == 0
    assert "AUC" in capsys.readouterr().out
    assert cli.main(["aimslop", "status", "--outdir", out]) == 0
    assert "heaviest weights" in capsys.readouterr().out
    assert cli.main(["aimslop", "top", "mine", "--limit", "3", "--outdir", out]) == 0
    capsys.readouterr()
    assert cli.main(["recommend", "--json", "--only-tag", "aimslop",
                     "--player", "you", "--outdir", out]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["slop"]["filter"] == "only"
    assert cli.main(["recommend", "--exclude-tag", "aimslop", "--player", "you",
                     "--outdir", out]) == 0
    assert cli.main(["aimslop", "train", "missing", "--outdir", out]) == 2


def test_library_extract_writes_the_slop_block():
    from pathlib import Path
    maps = sorted(Path(__file__).parent.glob("fixtures/*.osu"))
    if not maps:
        pytest.skip("no .osu fixture")
    feats = library.extract(maps[0], want_sr=False)
    assert feats["feature_version"] == library.FEATURE_VERSION
    assert set(slop.features([], 30.0)) <= set(feats["slop"])
