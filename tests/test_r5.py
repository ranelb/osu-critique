"""OVERHAUL R5: one label table, weak-spot trends, the player-side tag pages.

Invariants:
- ``labels.name`` is total and never prints a raw family/bucket id; every
  anchor it hands out is a ``/learn`` entry;
- the weak spots widget lists every weakness the cards can target;
- ``weekly_gap`` anchors weeks on the newest run, counts a map once per side,
  gives no interval below three maps, and calls a direction only when the
  change's 95 % interval excludes zero;
- ``recommend.build`` without ``trends`` has no ``trends`` key (the JSON stays
  what it was);
- tag map lists honour an SR floor/ceiling, and ``/tags`` leads with your side.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from osu_critique import labels, recommend, tags
from osu_critique.web import glossary


# ------------------------------------------------------------------ labels --

FAMILY_IDS = [f"{k}_{g}_{s}" for k in ("circle", "slider")
              for g in ("1/2", "1/4", "1/3", "free")
              for s in ("dense", "spaced", "jump", "unknown")]
CLASS_IDS = ["shape:triangle", "walk:star", "curve:arc", "dist:wide",
             "leg:wide/snap", "leg:close/flow", "leg:medium/angle",
             "leg:touching/none"]


@pytest.mark.parametrize("raw", [*labels.DIMENSIONS, *labels.BUCKETS,
                                 *FAMILY_IDS, *CLASS_IDS, "spinner", "start"])
def test_every_known_id_has_a_name_and_an_anchor_that_learn_defines(raw):
    shown = labels.name(raw)
    assert shown and shown != raw
    assert "_" not in shown
    assert labels.anchor(raw) in labels.anchors()


def test_family_names_carry_their_range_and_differ_from_bucket_names():
    assert labels.name("circle_1/2_jump") == "circles at 1/2, far (>4 r)"
    assert labels.name("jump") == "jump (4–7 r)"
    # the two "jump"s were the same word for different spacings
    assert labels.name("circle_1/2_jump").split(", ")[1] != labels.name("jump")
    assert labels.name("leg:wide/snap") == "wide (>6 r) leg, snap (>120°)"


def test_unknown_ids_fall_back_and_none_is_a_dash():
    assert labels.name("odd_thing") == "odd thing"
    assert labels.anchor("odd_thing") is None
    assert labels.name(None) == "—" and labels.anchor(None) is None


def test_the_glossary_defines_every_label_anchor():
    assert glossary.missing(labels.anchors()) == []


def test_recommend_dimensions_take_their_labels_from_the_table():
    for key, label, _fn in recommend.DIMENSIONS:
        assert label == labels.DIMENSIONS[key][0]


# ---------------------------------------------------------------- weekly gap --

MON = date(2026, 11, 30)


def play(md5):
    return {"beatmap_md5": md5}


def week_of(n_back, md5, residual, side):
    return (MON - timedelta(weeks=n_back), {**play(md5), "side": side}, residual)


def side(p):
    return p["side"]


def block(n_back_range, gap):
    """Four maps per side per week; the flagged side ``gap`` above the rest."""
    out = []
    for w in n_back_range:
        for i in range(4):
            jitter = 0.002 * (i - 1.5)
            out.append(week_of(w, f"b{i}", gap + jitter, 0))
            out.append(week_of(w, f"g{i}", jitter, 1))
    return out


def test_weeks_are_anchored_on_the_newest_run_not_today():
    g = recommend.weekly_gap(block(range(0, 3), 0.02), side, weeks=5)
    assert [w["week"] for w in g["weeks"]][-1] == MON.isoformat()
    assert len(g["weeks"]) == 5
    assert g["weeks"][0]["n_bad"] == 0           # before the first run: empty


def test_a_map_counts_once_per_side_however_often_it_was_played():
    scored = [week_of(0, "b0", 0.05, 0)] * 10 + [week_of(0, "g0", 0.0, 1)]
    g = recommend.weekly_gap(scored, side, weeks=1)
    assert g["total"]["n_bad"] == 10 and g["total"]["maps_bad"] == 1
    # one map per side: no interval, so no gap is claimed
    assert g["total"]["gap_pp"] is None and g["direction"] is None


def test_a_gap_needs_three_maps_on_each_side():
    two = [week_of(0, f"b{i}", 0.05, 0) for i in range(2)] + \
          [week_of(0, f"g{i}", 0.0, 1) for i in range(5)]
    assert recommend.weekly_gap(two, side, weeks=1)["total"]["gap_pp"] is None
    three = two + [week_of(0, "b2", 0.05, 0)]
    assert recommend.weekly_gap(three, side, weeks=1)["total"]["gap_pp"] == \
        pytest.approx(5.0, abs=0.01)


def test_a_closing_gap_is_down_and_a_widening_one_is_up():
    closing = block(range(4, 12), 0.05) + block(range(0, 4), 0.0)
    g = recommend.weekly_gap(closing, side)
    assert g["direction"] == "down" and g["change_pp"] < 0
    assert g["recent_weeks"] == recommend.TREND_RECENT_WEEKS
    widening = block(range(4, 12), 0.0) + block(range(0, 4), 0.05)
    assert recommend.weekly_gap(widening, side)["direction"] == "up"


def test_a_flat_gap_has_no_direction():
    g = recommend.weekly_gap(block(range(0, 12), 0.03), side)
    assert g["change_pp"] == pytest.approx(0.0, abs=0.01)
    assert g["direction"] is None


def test_weakness_trends_split_each_weakness_at_its_own_median(monkeypatch):
    scored = []
    for w in range(12):
        recent = w < 4
        for i in range(4):
            j = 0.002 * (i - 1.5)
            # aim_weight high is the bad side; the gap closes in the last weeks
            scored.append((MON - timedelta(weeks=w),
                           {"beatmap_md5": f"h{i}", "values": {"aim_weight": 0.9}},
                           (0.0 if recent else 0.05) + j))
            scored.append((MON - timedelta(weeks=w),
                           {"beatmap_md5": f"l{i}", "values": {"aim_weight": 0.1}}, j))
    monkeypatch.setattr(recommend, "_scored_weeks", lambda plays: scored)
    weak = [{"key": "aim_weight", "label": "aim weight", "split": 0.5,
             "bad_side": "high"},
            {"key": "curve", "label": "curvy paths", "split": 0.5,
             "bad_side": "high"}]
    got = {t["key"]: t for t in recommend.weakness_trends([], weak)}
    assert got["aim_weight"]["verdict"] == "closing"
    # no run has a value for curve: nothing to compare, said so
    assert got["curve"]["verdict"].startswith("not enough runs")


# ------------------------------------------------------- the weak spots widget --

def test_weak_spots_list_every_weakness_not_just_two(tmp_path):
    pytest.importorskip("fastapi", reason="web extra not installed")
    from osu_critique.web.app import create_app

    app = create_app(outdir=tmp_path, index_on_boot=False)
    tpl = app.state.templates.env.get_template("partials/dash/weakspots.html")
    weak = [{"key": k, "label": labels.DIMENSIONS[k][0], "bad_side": "high",
             "miss_bad_pct": 3.0, "miss_good_pct": 2.0, "n_bad": 10, "n_good": 10,
             "split": 0.5}
            for k in ("wide_snap", "polygon", "curve")]
    html = tpl.render(data={"skills": {"n_runs": 30, "weaknesses": weak,
                                       "dimensions": []}})
    for k in ("wide-snaps", "polygon-walks", "curvy-paths"):
        assert f"/learn#{k}" in html


# ------------------------------------------------------- recommend --json --

def test_build_without_trends_has_no_trends_key(tmp_path, monkeypatch):
    import json
    from osu_critique import index
    from osu_critique import library
    from test_recommend import map_row
    from test_session import MAP, corpus

    monkeypatch.setattr(index._MapResolver, "_build", lambda self: {})
    out = corpus(tmp_path)
    conn = index.connect(index.db_path(out))
    library.upsert(conn, map_row(MAP), mtime=1.0, size=1)
    conn.commit()
    conn.close()
    plain = recommend.build(out, player="me")
    again = recommend.build(out, player="me")
    assert json.dumps(plain, sort_keys=True) == json.dumps(again, sort_keys=True)
    assert "trends" not in json.dumps(plain)
    assert "error" not in plain and "trends" not in plain["skills"]
    assert "trends" in recommend.build(out, player="me", trends=True)["skills"]


# ------------------------------------------------------------- tag pages --

from test_tags import refresh, synth  # noqa: E402


def test_top_maps_honours_the_sr_window(tmp_path, monkeypatch):
    from osu_critique import index
    synth(tmp_path, n=20)
    conn = index.connect(index.db_path(tmp_path))
    try:
        conn.execute("UPDATE library_beatmaps SET sr = 0.5 + CAST("
                     "substr(beatmap_md5, 31, 2) AS INTEGER) * 0.4")
        conn.commit()
        tags.refresh(conn, tmp_path)
        every = tags.top_maps(conn, "streamy", limit=50)
        inside = tags.top_maps(conn, "streamy", limit=50, sr_min=2.0, sr_max=4.0)
    finally:
        conn.close()
    assert inside and len(inside) < len(every)
    assert all(2.0 <= m["sr"] <= 4.0 for m in inside)


def test_tags_page_leads_with_your_side_and_tag_page_takes_an_sr_window(tmp_path, monkeypatch):
    pytest.importorskip("fastapi", reason="web extra not installed")
    from fastapi.testclient import TestClient
    from osu_critique import index
    from osu_critique.web.app import create_app

    monkeypatch.setattr(index._MapResolver, "_build", lambda self: {})
    synth(tmp_path, n=30)
    refresh(tmp_path)
    client = TestClient(create_app(outdir=tmp_path, index_on_boot=False))
    page = client.get("/tags").text
    # the whole page is the base layout: nothing printed before <!DOCTYPE>
    assert page.lstrip().lower().startswith("<!doctype html")
    assert page.count('id="tags-mine"') == 1 and page.count("<table") == 1
    assert page.index('id="tags-mine"') < page.index("The library side")
    one = client.get("/tags/streamy?sr_min=99&sr_max=100")
    assert one.status_code == 200
    assert "carries this tag" in one.text          # empty window, said so
    assert 'name="sr_min"' in one.text and 'value="99' in one.text
    bad = client.get("/tags/streamy?sr_min=nope")
    assert bad.status_code == 200                   # junk falls back to defaults
