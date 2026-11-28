"""Tests for the saved-filter language: validation, SQL compilation, the CLI.

The corpus is 20 synthetic std maps with chosen numbers (sr 3.0..12.5 in steps
of 0.5, two difficulties per set) plus a few runs, so every expectation is a
number the test picked, not a property of anyone's real plays.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from test_recommend import add_run, ago, map_row

from osu_critique import blacklist, cli, filters, index, library, tags

FIXTURES = Path(__file__).parent / "fixtures" / "library"


def md5(i):
    return f"{i:032x}"


@pytest.fixture
def out(tmp_path):
    conn = index.connect(index.db_path(tmp_path))
    try:
        for i in range(20):
            feats = map_row(
                md5(i), sr=3.0 + 0.5 * i, length_ms=30_000 + 5_000 * i,
                set_id=100 + i // 2, sustained_share=i / 20, bpm=100.0 + 5 * i,
                rank_status="loved" if i % 5 == 0 else "ranked")
            library.upsert(conn, feats, mtime=1.0, size=1)
        library.upsert(conn, map_row(md5(90), mode=3, sr=5.0), mtime=1.0, size=1)
        library.upsert(conn, map_row(md5(91), sr=None, rosu=None), mtime=1.0, size=1)
        conn.commit()
        tags.refresh(conn, tmp_path)
    finally:
        conn.close()
    return tmp_path


def run(out, flt, **kw):
    conn = index.open_readonly(out)
    try:
        return filters.evaluate(conn, out, flt, **kw)
    finally:
        conn.close()


def ids(res):
    return [m["beatmap_md5"] for m in res["maps"]]


def sr(lo=None, hi=None, **kw):
    node = {"stat": "sr"}
    if lo is not None:
        node["gte"] = lo
    if hi is not None:
        node["lte"] = hi
    return node


# -------------------------------------------------------------- validation --

@pytest.mark.parametrize("flt, msg", [
    ({}, "non-empty object"),
    ({"all": []}, "non-empty list"),
    ({"all": [], "any": []}, "only key"),
    ({"tag": "nope", "gte": 0.5}, "unknown tag 'nope'"),
    ({"tag": "streamy", "gte": 1.5}, "0..1"),
    ({"tag": "bpm_band", "gte": 0.5}, "label tag"),
    ({"tag": "bpm_band", "is": True}, "label string"),
    ({"tag": "streamy", "is": "yes"}, "true or false"),
    ({"stat": "nope", "gte": 1}, "unknown stat 'nope'"),
    ({"stat": "sr"}, "needs one of"),
    ({"stat": "sr", "gte": "3"}, "must be a number"),
    ({"stat": "sr", "between": [5, 3]}, "lo <= hi"),
    ({"stat": "bpm", "around_comfort": [0, 1]}, "only applies to stat 'sr'"),
    ({"stat": "sr", "gte": 1, "bogus": 1}, "unexpected key"),
    ({"status": []}, "non-empty list"),
    ({"status": ["nope"]}, "non-empty list"),
    ({"played": "yes"}, "true or false"),
    ({"mode": 7}, "'mode' must be"),
    ({"mode": True}, "'mode' must be"),
    ({"set_dedupe": "some"}, "best"),
    ({"all": [{"played": True}, {"any": [{"set_dedupe": "best"}]}]}, "directly under the root"),
    ({"played": True, "mode": 0}, "exactly one of"),
])
def test_invalid_filters_are_rejected_with_a_path(flt, msg):
    with pytest.raises(filters.FilterError, match=msg):
        filters.validate(flt)


def test_error_path_points_at_the_leaf():
    with pytest.raises(filters.FilterError, match=r"filter\.all\[1\]\.not"):
        filters.validate({"all": [{"played": True},
                                  {"not": {"stat": "zzz", "gte": 1}}]})


def test_validate_reports_what_the_filter_needs():
    info = filters.validate({"all": [
        {"tag": "streamy", "gte": 0.5}, {"tag": "streamy", "is": True},
        {"stat": "sr", "around_comfort": [-1, 1]}, {"mode": 0},
        {"set_dedupe": "best"}]})
    assert info == {"tags": ["streamy"], "has_mode": True, "has_blacklisted": False,
                    "needs_comfort": True, "set_dedupe": "best"}


@pytest.mark.parametrize("spec, want", [
    (None, ("sr", "desc")), ("sr:asc", ("sr", "asc")),
    ("length_ms", ("length_ms", "asc")), ("tag:streamy", ("tag:streamy", "desc")),
    ("tag:streamy:asc", ("tag:streamy", "asc"))])
def test_parse_sort(spec, want):
    assert filters.parse_sort(spec) == want


@pytest.mark.parametrize("spec", ["nope", "tag:nope", "tag:bpm_band", 5,
                                  "sr; DROP TABLE runs"])
def test_bad_sort_is_rejected(spec):
    with pytest.raises(filters.FilterError):
        filters.parse_sort(spec)


# ------------------------------------------------------------------ leaves --

def test_stat_ops(out):
    assert len(run(out, sr(5.0, 6.0))["maps"]) == 3
    assert len(run(out, {"stat": "sr", "between": [5.0, 6.0]})["maps"]) == 3
    got = run(out, {"stat": "n_objects", "in": [300]})
    assert got["n"] == 21                     # 20 scored maps + the one with no sr


def test_default_scope_is_std_with_a_star_rating(out):
    res = run(out, {"stat": "sr", "gte": 0})
    assert md5(90) not in ids(res)            # mania
    assert res["n"] == 20
    assert md5(91) not in ids(run(out, {"not": {"stat": "sr", "gte": 100}}))  # NULL never matches


def test_mode_leaf_replaces_the_default(out):
    assert ids(run(out, {"mode": 3})) == [md5(90)]


def test_status_leaf(out):
    got = run(out, {"status": ["loved"]})
    assert sorted(ids(got)) == [md5(i) for i in (0, 5, 10, 15)]


def test_tag_leaves(out):
    hot = run(out, {"tag": "streamy", "is": True})
    assert hot["n"] == 5 and all(m["tags"]["streamy"]["flag"] == 1 for m in hot["maps"])
    assert run(out, {"tag": "streamy", "gte": 0.9})["n"] == 2
    assert run(out, {"tag": "streamy", "lte": 0.1})["n"] == 2
    assert run(out, {"tag": "streamy", "is": False})["n"] == 16
    band = run(out, {"tag": "bpm_band", "is": "120-149"})
    assert band["n"] == 6
    assert all(m["tags"]["bpm_band"]["label"] == "120-149" for m in band["maps"])


def test_not_any_all(out):
    both = {"all": [sr(3.0, 6.0), {"status": ["ranked"]}]}
    either = {"any": [sr(None, 3.5), sr(12.0, None)]}
    assert sorted(ids(run(out, either))) == [md5(i) for i in (0, 1, 18, 19)]
    inv = run(out, {"all": [sr(3.0, 6.0), {"not": {"status": ["loved"]}}]})
    assert run(out, both)["n"] == 5 and inv["n"] == 5
    assert not set(ids(run(out, both))) & {md5(0), md5(5)}


# --------------------------------------------------------- history leaves --

def test_played_and_relax_only(out):
    add_run(out, md5(4), played_at=ago(2))
    add_run(out, md5(5), played_at=ago(3), relax=True)
    assert ids(run(out, {"played": True}, player="you")) == [md5(5), md5(4)]
    assert md5(4) not in ids(run(out, {"played": False}, player="you"))
    assert ids(run(out, {"relax_only": True}, player="you")) == [md5(5)]
    assert ids(run(out, {"all": [{"played": True}, {"relax_only": False}]},
                   player="you")) == [md5(4)]


def test_around_comfort_matches_the_recommender(out):
    for i in (6, 7, 8):
        for d in (2, 3):
            add_run(out, md5(i), played_at=ago(d))
    conn = index.open_readonly(out)
    try:
        from osu_critique import recommend
        comfort = recommend.comfort_for(conn, "you")["comfort_sr"]
    finally:
        conn.close()
    assert comfort is not None
    res = run(out, {"stat": "sr", "around_comfort": [-0.6, 0.6]}, player="you")
    assert res["comfort_sr"] == comfort
    assert res["n"] >= 1
    assert all(abs(m["sr"] - comfort) <= 0.6 + 1e-9 for m in res["maps"])


def test_around_comfort_without_history_is_an_error_not_an_empty_list(out):
    with pytest.raises(filters.FilterError, match="comfort"):
        run(out, {"stat": "sr", "around_comfort": [-1, 1]})


# ----------------------------------------------------- blacklist, dedupe --

def test_blacklist_is_excluded_by_default_and_selectable(out):
    blacklist.add_map(out, md5(7))
    blacklist.add_set(out, 109)               # maps 18 and 19
    res = run(out, {"stat": "sr", "gte": 0})
    assert md5(7) not in ids(res) and md5(18) not in ids(res) \
        and md5(19) not in ids(res) and res["n"] == 17
    only = run(out, {"blacklisted": True})
    assert sorted(ids(only)) == sorted([md5(7), md5(18), md5(19)])
    assert run(out, {"blacklisted": False})["n"] == 17


def test_set_dedupe_best_keeps_the_top_of_each_set(out):
    res = run(out, {"all": [{"stat": "sr", "gte": 0}, {"set_dedupe": "best"}]})
    assert res["n"] == 10 and res["set_dedupe"] == "best"
    assert ids(res)[0] == md5(19)             # sr:desc, best of set 109
    low = run(out, {"all": [{"stat": "sr", "gte": 0}, {"set_dedupe": "best"}]},
              sort="sr:asc")
    assert ids(low)[0] == md5(0)              # the *lowest* of each set under asc


def test_set_dedupe_treats_unset_maps_as_their_own_set(out):
    conn = index.connect(index.db_path(out))
    try:
        for k in (80, 81):
            library.upsert(conn, map_row(md5(k), sr=4.0), mtime=1.0, size=1)
        conn.commit()
    finally:
        conn.close()
    res = run(out, {"all": [{"stat": "sr", "between": [4.0, 4.0]},
                            {"set_dedupe": "best"}]})
    assert md5(80) in ids(res) and md5(81) in ids(res)


# ------------------------------------------------- order and determinism --

def test_sorting_and_limit(out):
    f = {"stat": "sr", "gte": 0}
    assert ids(run(out, f))[:2] == [md5(19), md5(18)]
    assert ids(run(out, f, sort="length_ms:asc"))[:2] == [md5(0), md5(1)]
    top = run(out, f, sort="tag:streamy", limit=3)
    assert top["n"] == 3 and ids(top) == [md5(19), md5(18), md5(17)]
    assert run(out, f, limit=0)["n"] == 0


def test_ties_break_on_md5(out):
    conn = index.connect(index.db_path(out))
    try:
        for k in (70, 71, 72):
            library.upsert(conn, map_row(md5(k), sr=20.0), mtime=1.0, size=1)
        conn.commit()
    finally:
        conn.close()
    assert ids(run(out, {"stat": "sr", "gte": 20}, sort="sr:desc")) == \
        [md5(70), md5(71), md5(72)]
    assert ids(run(out, {"stat": "sr", "gte": 20}, sort="sr:asc")) == \
        [md5(70), md5(71), md5(72)]


def test_json_is_byte_equal_between_calls(out):
    flt = {"all": [{"tag": "streamy", "gte": 0.3}, sr(4, 11), {"set_dedupe": "best"}]}
    a = json.dumps(run(out, flt), sort_keys=True)
    b = json.dumps(run(out, flt), sort_keys=True)
    assert a == b


def test_values_never_reach_the_sql_text():
    sql, params, _ = filters.compile_query(
        {"all": [{"tag": "streamy", "gte": 0.5}, {"stat": "sr", "between": [4, 5]}]},
        player="x'; DROP TABLE runs; --", blocked_maps=["a'b"])
    assert "DROP" not in sql and "a'b" not in sql and "streamy" not in sql
    assert "x'; DROP TABLE runs; --" in params and "streamy" in params


def test_evaluate_leaves_the_index_alone(out):
    before = Path(index.db_path(out)).read_bytes()
    run(out, {"stat": "sr", "gte": 0})
    assert Path(index.db_path(out)).read_bytes() == before
    conn = index.open_readonly(out)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM map_tags")
    finally:
        conn.close()


def test_tag_filter_without_a_refresh_warns(tmp_path):
    conn = index.connect(index.db_path(tmp_path))
    try:
        library.upsert(conn, map_row(md5(1)), mtime=1.0, size=1)
        conn.commit()
    finally:
        conn.close()
    res = run(tmp_path, {"tag": "streamy", "gte": 0.1})
    assert res["n"] == 0 and any("tags refresh" in w for w in res["warnings"])


def test_aimslop_filter_without_a_model_says_why(out):
    res = run(out, {"tag": "aimslop", "is": False})
    assert res["n"] == 0 and any("no model" in w for w in res["warnings"])


# ------------------------------------------------------------ sidecars/CLI --

def write_collection(out, cid, doc):
    d = filters.filters_dir(out)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{cid}.json").write_text(json.dumps(doc))


def test_collection_loads_by_id_or_path(out, tmp_path_factory):
    doc = {"name": "Mid stars", "filter": sr(5, 6), "sort": "sr:asc"}
    write_collection(out, "mid", doc)
    by_id = filters.load_collection("mid", out)
    assert by_id == {"id": "mid", "name": "Mid stars", "filter": sr(5, 6),
                     "sort": "sr:asc"}
    p = tmp_path_factory.mktemp("elsewhere") / "x.json"
    p.write_text(json.dumps(doc))
    assert filters.load_collection(str(p), out)["id"] == "x"
    with pytest.raises(filters.FilterError, match="cannot read"):
        filters.load_collection("missing", out)


def test_list_skips_tag_overrides_and_reports_bad_files(out):
    write_collection(out, "good", {"filter": sr(5, 6)})
    write_collection(out, "tags", {"thresholds": {"streamy": 0.5}})
    (filters.filters_dir(out) / "bad.json").write_text("{nope")
    got = {c["id"]: c for c in filters.list_collections(out)}
    assert set(got) == {"good", "bad"} and "error" in got["bad"]


def test_cli_eval_text_json_and_list(out, capsys):
    write_collection(out, "mid", {"name": "Mid stars", "filter": sr(5, 6)})
    assert cli.main(["collections", "list", "--outdir", str(out)]) == 0
    assert "mid" in capsys.readouterr().out

    assert cli.main(["collections", "eval", "mid", "--outdir", str(out)]) == 0
    text = capsys.readouterr().out
    assert "collection Mid stars: 3 maps" in text

    argv = ["collections", "eval", "--outdir", str(out), "--json", "--limit", "2",
            "--filter", json.dumps(sr(5, 6))]
    assert cli.main(argv) == 0
    first = capsys.readouterr().out
    assert cli.main(argv) == 0 and capsys.readouterr().out == first
    assert json.loads(first)["n"] == 2


@pytest.mark.parametrize("argv, msg", [
    (["--filter", "{nope"], "not valid JSON"),
    (["--filter", '{"tag": "nope", "gte": 1}'], "unknown tag"),
    (["nope"], "cannot read"),
    ([], "give a collection"),
])
def test_cli_eval_errors_exit_2(out, capsys, argv, msg):
    assert cli.main(["collections", "eval", "--outdir", str(out), *argv]) == 2
    assert msg in capsys.readouterr().err


def test_cli_eval_without_an_index(tmp_path, capsys):
    assert cli.main(["collections", "eval", "--outdir", str(tmp_path),
                     "--filter", '{"played": true}']) == 2
    assert "no index" in capsys.readouterr().err


# ------------------------------------------------------ real fixture maps --

def test_filters_over_the_fixture_library(tmp_path):
    conn = index.connect(index.db_path(tmp_path))
    try:
        for path in sorted(FIXTURES.glob("*.osu")):
            library.upsert(conn, library.extract(path, want_sr=False),
                           mtime=1.0, size=1)
        conn.commit()
        tags.refresh(conn, tmp_path)
    finally:
        conn.close()
    res = run(tmp_path, {"tag": "short", "is": True}, sort="length_ms")
    assert res["n"] == 1 and res["maps"][0]["title"] == "lib_short"
    everything = run(tmp_path, {"stat": "n_objects", "gte": 0}, sort="length_ms")
    assert everything["n"] == 5               # mania excluded by default
    assert run(tmp_path, {"mode": 3})["n"] == 1
