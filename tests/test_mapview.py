"""The map page (web/mapview.py): what it says, and what it keeps.

Invariants:
- the rank is the game's own when the replay carries it, else an estimate that
  says so, by lazer's rule: accuracy cutoffs, a miss caps it at A, HD/FL make it
  silver, a fail is F;
- a section is named only when misses really pile up, in more than one play;
- the lead sentence always fits the state (never played, failed only, Relax
  only, one run, many);
- a run is compared with the first completed one of the same mods, never with a
  fail or a Relax play;
- every switch is a plain link that works without script (`?tab=`, `?run=`);
- every colour token sees the section's hue.
"""
from __future__ import annotations

import json
import re

import pytest

pytest.importorskip("fastapi", reason="web extra not installed")

from fastapi.testclient import TestClient  # noqa: E402

from osu_critique import index  # noqa: E402
from osu_critique.web import mapview  # noqa: E402
from osu_critique.web.app import create_app  # noqa: E402

import test_web as tw  # noqa: E402
from test_web import no_lazer_scan  # noqa: E402,F401

MAP = "c" * 32
NEVER = "d" * 32


def rid(i):
    return f"{i:032x}"


def write(out, i, acc, *, beatmap=MAP, mods="NM", failed=False, relax=False,
          miss=5, misses=None, score_meta=None, **kw):
    doc = tw.metrics(f"m{i}", rid(i), beatmap, acc, f"2026-09-{i:02d}T10:00:00",
                     mod_string=mods, misses=misses,
                     counts={"300": 80, "100": 10, "50": 1, "miss": miss}, **kw)
    doc["failed_play"] = failed
    if score_meta:
        doc["score_meta"] = score_meta
    if relax:
        doc["mods"]["RX"] = True
        doc["aim_mode"]["is_relax"] = True
    path = out / f"m{i}_metrics.json"
    path.write_text(json.dumps(doc))
    index.upsert_run(doc, path, outdir=out, map_path=tw.DEAF)


@pytest.fixture
def out(tmp_path):
    d = tmp_path / "out"
    d.mkdir()
    return d


def page_of(out, md5=MAP, query=""):
    client = TestClient(create_app(outdir=out, index_on_boot=False))
    r = client.get(f"/map/{md5}{query}")
    assert r.status_code == 200
    return r.text


def text(html):
    return " ".join(re.sub(r"<[^>]+>", "", html).split())


def panel(html, id_):
    return text(html.split(f'id="{id_}"', 1)[1].split("</section>")[0])


def shown_tabs(html):
    """ids of the tab panels that are not hidden"""
    return {re.search(r'id="([^"]+)"', tag)[1]
            for tag in re.findall(r"<[a-z]+ [^>]*data-tab-in=[^>]*>", html)
            if not re.search(r"\shidden\b", tag)}


# ------------------------------------------------------------------- grade --

@pytest.mark.parametrize("acc,miss,mods,failed,want", [
    (1.0, 0, "NM", False, ("SS", False)),
    (0.95, 0, "NM", False, ("S", False)),
    (0.95, 1, "NM", False, ("A", False)),      # a miss caps it
    (0.97, 0, "DT+HD", False, ("S", True)),
    (0.92, 0, "HD", False, ("A", False)),      # silver is for S and SS only
    (0.8, 9, "NM", False, ("B", False)),
    (0.7, 9, "NM", False, ("C", False)),
    (0.699, 9, "NM", False, ("D", False)),
    (0.99, 0, "NM", True, ("F", False)),
    (None, 0, "NM", False, (None, False)),
])
def test_grade_follows_lazers_rule(acc, miss, mods, failed, want):
    g = mapview.grade({"accuracy": acc, "miss": miss, "mod_string": mods, "failed": failed})
    assert (g["key"], g["silver"]) == want


def score_block(rank, **got):
    """lazer's score info for a map of 90 circles and 10 sliders with a tick each"""
    top = {"great": 100, "slider_tail_hit": 10, "large_tick_hit": 10}
    return {"rank": rank, "statistics": {**top, **got}, "maximum_statistics": top}


@pytest.mark.parametrize("rank,want", [
    ("XH", ("SS", True)), ("X", ("SS", False)), ("SH", ("S", True)), ("S", ("S", False)),
    ("A", ("A", False)), ("D", ("D", False)),
])
def test_the_games_own_rank_wins_over_the_estimate(rank, want):
    g = mapview.grade({"accuracy": 0.85, "miss": 3}, {"score_meta": score_block(rank)})
    assert (g["key"], g["silver"]) == want and not g["est"]


def test_a_failed_run_is_f_whatever_the_block_says():
    g = mapview.grade({"accuracy": 0.99, "failed": True}, {"score_meta": score_block("S")})
    assert (g["key"], g["est"]) == ("F", False)


def test_lazers_accuracy_weighs_ticks_and_ends():
    # 100 objects, 10 tails, 10 ticks: 30000 + 1500 + 300
    meta = score_block("A", great=94, ok=5, miss=1, slider_tail_hit=8, large_tick_hit=9,
                       small_bonus=40, ignore_hit=3)
    assert mapview.lazer_accuracy(meta) == pytest.approx((28200 + 500 + 1200 + 270) / 31800)
    assert mapview.lazer_accuracy(score_block("X")) == 1.0


@pytest.mark.parametrize("meta", [
    None, {}, {"rank": None}, {"rank": "?"}, {"statistics": None, "maximum_statistics": None},
    {"statistics": {"great": 1}},
])
def test_without_the_block_the_rank_is_an_estimate(meta):
    g = mapview.grade({"accuracy": 0.92, "miss": 1}, {"score_meta": meta})
    assert (g["key"], g["est"], g["lazer"]) == ("A", True, None)


def test_the_page_says_which_accuracy_and_whose_rank(out):
    write(out, 1, 0.93, miss=2)
    write(out, 2, 0.94, miss=0, score_meta=score_block("S", ok=2, great=98))
    html = page_of(out, query=f"?run={rid(2)}&tab=attempts")
    assert "classic accuracy" in panel(html, "result")
    assert "lazer 98.74% · rank from the game" in text(html)
    assert "rank estimated from it" in text(html)
    assert 'class="rank rk-A est"' in html and 'class="rank rk-S"' in html
    assert "An outlined rank is estimated" in html
    # sorting answers with the same table
    client = TestClient(create_app(outdir=out, index_on_boot=False))
    assert 'class="rank rk-S"' in client.get(f"/map/{MAP}/attempts").text


# ------------------------------------------------------------ miss section --

def doc(*idx, step=1.0, scale=1.0):
    return {"time_base": {"rows_scale": scale},
            "autopsy": {"misses": {"rows": [{"i": i, "t": i * 1000.0 * step * scale}
                                            for i in idx]}}}


def test_a_section_is_named_when_misses_pile_up_in_several_plays():
    hot = mapview.hot_section([doc(60, 61, 62, 63, 10), doc(61, 62, 64, 65), doc(60, 63, 90)],
                              n_objects=120)
    assert (hot["first"], hot["last"]) == (60, 65)
    assert (hot["misses"], hot["pooled"], hot["plays"]) == (10, 12, 3)
    assert hot["start"] == "1:00"


def test_section_times_are_map_time_whatever_the_rate():
    plays = [(60, 61, 62, 63, 10), (61, 62, 64, 65), (60, 63, 90)]
    a = mapview.hot_section([doc(*p) for p in plays], 120)
    b = mapview.hot_section([doc(*p, scale=1 / 1.5) for p in plays], 120)
    assert a == b


@pytest.mark.parametrize("docs", [
    [],
    [doc(1, 2, 3)],                                        # too few misses
    [doc(*range(0, 120, 12)), doc(*range(6, 120, 12))],    # spread out
    [doc(*range(60, 72)), doc(), doc()],                   # one bad play
    [{}, {"autopsy": None}],                               # old artifacts
])
def test_no_section_without_evidence(docs):
    assert mapview.hot_section(docs, 120) is None


# --------------------------------------------------------- states of a page --

def test_many_runs_get_a_short_list_and_a_way_to_all_of_them(out):
    for i in range(1, 15):
        write(out, i, 0.80 + i / 100)
    html = page_of(out)
    assert 'class="lb long"' in html
    assert 'data-tab-go="attempts">all 14 attempts' in html
    assert len(re.findall(r"data-ss-item=", html)) == 14   # nothing is dropped


def test_one_run_is_not_compared(out):
    write(out, 1, 0.955, miss=1)
    html = page_of(out)
    assert "One completed run: 95.50% with 1 miss." in panel(html, "todo")
    assert "nothing to compare it with yet" in panel(html, "result")
    assert 'id="progress"' not in html
    assert "1 attempt<" in html and 'class="r-dock"' not in html


def add_library(out, md5=NEVER):
    conn = index.connect(index.db_path(out))
    try:
        conn.execute(
            "INSERT INTO library_beatmaps (beatmap_md5, map_path, set_id, beatmap_id, mode, "
            "title, artist, version, creator, sr, bpm, length_ms, n_objects, cs, ar, od, hp, "
            "jump_share, stream_share) VALUES (?, '/x.osu', 77, 78, 0, 'Unplayed', 'Nobody', "
            "'Hard', 'mapper', 4.2, 180, 61000, 300, 4, 9, 8, 5, 0.1, 0.6)", (md5,))
        conn.commit()
    finally:
        conn.close()


def test_a_map_never_played_has_a_page_from_the_library(out):
    write(out, 1, 0.9)
    add_library(out)
    html = page_of(out, NEVER)
    assert "You have no run on this map yet." in panel(html, "todo")
    assert "60% of the objects" in panel(html, "todo")
    assert 'id="result"' not in html and "No analysed attempts" in html
    assert ">Unplayed</h1>" in html and "1:01" in panel(html, "facts")
    assert 'action="/queue/add"' in html and 'action="/open"' in html


def test_a_map_nobody_knows_is_still_a_404(out):
    write(out, 1, 0.9)
    client = TestClient(create_app(outdir=out, index_on_boot=False))
    assert client.get("/map/" + "e" * 32).status_code == 404


def test_failed_only(out):
    write(out, 1, 0.7, failed=True)
    write(out, 2, 0.6, failed=True)
    html = page_of(out)
    assert "All 2 runs failed" in panel(html, "todo")
    assert ">F</b>" in html.split('id="result"')[1].split("</section>")[0]
    assert "not compared with completed ones" in panel(html, "result")


def test_relax_only(out):
    write(out, 1, 0.99, relax=True, mods="RX")
    assert "Only Relax or Autopilot runs" in panel(page_of(out), "todo")


def test_mixed_mods_compare_within_their_own_family(out):
    write(out, 1, 0.80, miss=9)
    write(out, 2, 0.70, mods="DT", miss=20)
    write(out, 3, 0.75, mods="DT", miss=12)
    write(out, 4, 0.99, relax=True, mods="RX", miss=0)
    html = page_of(out, query=f"?run={rid(3)}")
    pane = text(html.split('class="r-delta"')[1]
                .split(f'data-ss-for="{rid(3)}"')[1].split('data-ss-for="')[0])
    assert "70.00 → 75.00" in pane and "20 → 12" in pane
    assert "never counts as your best" in panel(html, "result")
    assert "Relax best 99.0" in panel(html, "attempts")


def test_a_very_long_title_steps_down(out):
    write(out, 1, 0.9)
    conn = index.connect(index.db_path(out))
    conn.execute("UPDATE beatmaps SET title = ?, title_unicode = NULL", ("Long title " * 12,))
    conn.commit()
    conn.close()
    assert '<h1 class="mtitle long">' in page_of(out)


def test_misses_nearly_gone(out):
    write(out, 1, 0.90, miss=4)
    write(out, 2, 0.97, miss=0)
    assert "Misses are nearly gone: none in your best run." in panel(page_of(out), "todo")


# ------------------------------------------------------ switching in place --

@pytest.fixture
def three(out):
    for i, acc in ((1, 0.80), (2, 0.95), (3, 0.90)):
        write(out, i, acc)
    return out


def picked(html):
    return re.search(r'class="row exp"[^>]*data-ss-item="(\w+)"', html)[1]


def test_the_best_run_is_shown_first_and_run_picks_another(three):
    assert picked(page_of(three)) == rid(2)
    html = page_of(three, query=f"?run={rid(1)}")
    assert picked(html) == rid(1)
    assert 'data-digits="2">80.00' in html
    assert picked(page_of(three, query="?run=nope")) == rid(2)


@pytest.mark.parametrize("tab,has,lacks", [
    ("overview", {"result", "todo", "progress", "attempts"}, {"cross", "annotations"}),
    ("attempts", {"result", "attempts"}, {"todo", "progress", "cross", "annotations"}),
    ("patterns", {"cross"}, {"result", "attempts", "annotations"}),
    ("notes", {"annotations"}, {"result", "attempts", "cross"}),
    ("nonsense", {"todo"}, {"annotations"}),
])
def test_each_tab_works_without_script(three, tab, has, lacks):
    shown = shown_tabs(page_of(three, query=f"?tab={tab}"))
    assert has <= shown and not lacks & shown


def test_every_attempt_carries_what_the_panel_rolls_to(three):
    import html as h
    rows = [json.loads(h.unescape(r)) for r in re.findall(r'data-run="([^"]+)"', page_of(three))]
    assert [r["no"] for r in rows] == [3, 2, 1]
    assert {"acc", "300", "100", "50", "miss", "combo", "letter", "cls"} <= set(rows[0])


def test_the_picked_run_dock_starts_out_of_the_way(three):
    dock = page_of(three).split('<div class="r-dock"')[1]
    assert dock.startswith(" inert>") and f'href="/run/{rid(2)}"' in dock


def test_the_chart_is_never_stretched(three):
    svg = page_of(three).split('class="progress-plot"')[1].split("</svg>")[0]
    assert "viewBox" not in svg and "preserveAspectRatio" not in svg
    assert 'cx="50.0%"' in svg                 # x in percent, radius in px
    assert "ellipse" not in svg


def test_the_forms_and_links_of_the_page_stay(three):
    html = page_of(three)
    for action in ("/open", "/queue/add", "/blacklist", f"/map/{MAP}/annotations"):
        assert f'action="{action}"' in html, action
    assert "osu:// link" in html
    assert f'hx-get="/map/{MAP}/attempts?sort=accuracy"' in html
    for i in (1, 2, 3):
        assert f'href="/run/{rid(i)}"' in html


def test_the_hue_sits_where_the_ramp_is_declared(three):
    """The ramp is computed on :root. A hue set lower down changes nothing."""
    html = page_of(three)
    assert '<html lang="en" style="--hue: 200">' in html
    assert "--hue:" not in re.search(r"<body[^>]*>", html)[0]
