"""The run page (web/runview.py): what it says, and what it keeps.

Invariants:
- the lead names what went wrong in this run, and never more than the data
  supports (failed, Relax, untrusted and changed maps each say so);
- a run is compared with the best other completed one of the same mods;
- every state renders: old sidecars, no metrics, no objects, no map row;
- every tab and every other attempt is a plain link that works without script;
- the page never contacts a model, it only links to the ask page.
"""
from __future__ import annotations

import html as h
import json
import re

import pytest

pytest.importorskip("fastapi", reason="web extra not installed")

from fastapi.testclient import TestClient  # noqa: E402

from osu_critique import index  # noqa: E402
from osu_critique.web import runview  # noqa: E402
from osu_critique.web.app import create_app  # noqa: E402

import test_web as tw  # noqa: E402
from test_mapview import (MAP, out, panel, rid, score_block, shown_tabs,  # noqa: E402,F401
                          text, write)
from test_web import no_lazer_scan  # noqa: E402,F401


def get(out, i=1, query="", **app):
    client = TestClient(create_app(outdir=out, index_on_boot=False), **app)
    r = client.get(f"/run/{rid(i)}{query}")
    assert r.status_code == 200
    return r.text


def edit(out, i, change):
    """Rewrite a stored sidecar, the way an older version would have left it."""
    path = out / f"m{i}_metrics.json"
    doc = json.loads(path.read_text())
    change(doc)
    path.write_text(json.dumps(doc))


def objects(out, i, n=12, missed=(3,)):
    path = out / f"m{i}_objects.json"
    rows = [{**o, "result": "miss" if o["i"] in missed else "300"} for o in tw.obj_rows(n)]
    path.write_text(json.dumps({"schema_version": 1, "objects": rows}))
    doc = out / f"m{i}_metrics.json"
    index.upsert_run(json.loads(doc.read_text()), doc, objects_path=path, outdir=out,
                     map_path=tw.DEAF)


def miss_row(i, t):
    return {"i": i, "t": t, "kind": "Circle", "d_r": 1.5, "closest_r": 0.5,
            "aim_at_press_r": 1.2, "press_ms": -8.0, "key": "A", "gap_r": 3.0,
            "turn_deg": 90.0, "speed": 0.4}


# -------------------------------------------------------------------- lead --

def run_(**kw):
    return {"n_objects_map": 100, "miss": 5, "trust_ok": True, "accuracy": 0.9,
            "mod_string": "NM", **kw}


def said(run, metrics):
    lead = runview.lead(run, metrics)
    assert lead["todo"]
    return "".join(t for t, _ in lead["parts"])


def test_a_place_is_named_when_the_misses_pile_up():
    rows = [miss_row(i, i * 1000.0) for i in range(60, 72)] + [miss_row(5, 5000.0)]
    lead = runview.lead(run_(miss=13), {"autopsy": {"misses": {"rows": rows}},
                                        "trust": {"trustworthy": True}, "n_objects": 120,
                                        "time_base": {"rows_scale": 1.0}})
    assert "one place" in "".join(t for t, _ in lead["parts"])
    assert (lead["hot"]["misses"], lead["hot"]["pooled"]) == (11, 13)
    assert "Play 1:00" in lead["todo"]


@pytest.mark.parametrize("run,metrics,want", [
    (run_(), {}, "The metrics file of this run is missing"),
    (run_(failed=True), {"counts_recorded": {"300": 30, "miss": 10}},
     "This run failed after 40 of 100 objects"),
    (run_(failed=True), {"trust": {}}, "count objects you never reached as misses"),
    (run_(is_relax=True, mod_string="RX"), {"aim_px": {"mean_norm": 0.41}},
     "The game tapped for you (Relax)"),
    (run_(is_relax=True, mod_string="AP"), {"trust": {}}, "The game aimed for you (Autopilot)"),
    (run_(), {"map_version_mismatch": True}, "The map has changed since this run"),
    (run_(trust_ok=False), {"trust": {"judged": 100, "abs_delta_total": 15}},
     "The places below are approximate"),
    (run_(miss=0), {"counts_recorded": {"300": 100}}, "No misses, and every hit a 300."),
    (run_(miss=0, full_combo=True), {"counts_recorded": {"300": 90, "100": 10}},
     "Full combo, and 10 hits worth less than 300."),
    (run_(miss=1), {"hit_error_ms": {"mean": -9.0, "std": 12.0}},
     "Only 1 miss. What is left is timing: you hit 9 ms early on average."),
    (run_(), {"hit_error_ms": {"mean": 8.0}}, "you hit 8 ms late on average"),
    (run_(), {"hit_error_ms": {"mean": 2.0}}, "No single place or pattern stands out"),
    (run_(miss=None), {"trust": {}}, "No single place or pattern stands out."),
])
def test_the_lead_fits_the_state(run, metrics, want):
    assert want in said(run, metrics)


def test_early_and_late_are_told_apart():
    early = runview.lead(run_(), {"hit_error_ms": {"mean": -8.0}})["todo"]
    late = runview.lead(run_(), {"hit_error_ms": {"mean": 8.0}})["todo"]
    assert "a little later" in early and "a little earlier" in late


# ------------------------------------------------------------------ versus --

def test_the_only_run_on_a_map(out):
    write(out, 1, 0.9)
    html = get(out)
    assert "Your only run on this map" in panel(html, "result")
    assert "only attempt" in panel(html, "result")
    assert 'id="strip"' not in html


def test_a_run_is_compared_with_the_best_other_of_the_same_mods(out):
    write(out, 1, 0.80, miss=9)
    write(out, 2, 0.90, miss=3)
    write(out, 3, 0.99, mods="DT", miss=0)
    write(out, 4, 0.99, relax=True, mods="RX", miss=0)
    write(out, 5, 0.98, failed=True)
    first, best, dt = (panel(get(out, i), "result") for i in (1, 2, 3))
    assert "your best (attempt 2) → this run" in first and "90.00 → 80.00" in first
    assert "next best (attempt 1) → this run" in best and "80.00 → 90.00" in best
    assert "Your only completed DT run here" in dt
    assert "A failed run is not compared" in panel(get(out, 5), "result")
    assert "not compared with the others" in panel(get(out, 4), "result")


# ------------------------------------------------------------------- states --

def test_failed_run(out):
    write(out, 1, 0.7, failed=True)
    html = get(out)
    assert "This run failed" in panel(html, "todo")
    assert "failed play" in panel(html, "result") and ">F</b>" in html


@pytest.mark.parametrize("mods,name", [("RX", "Relax"), ("AP", "Autopilot")])
def test_relax_and_autopilot(out, mods, name):
    write(out, 1, 0.99, relax=True, mods=mods)
    html = get(out)
    assert f"{name}, not ranked with the rest" in panel(html, "result")
    assert "not yours" in panel(html, "stats")


def test_untrusted_run_says_so_on_every_tab(out):
    write(out, 1, 0.9, trustworthy=False, delta=15)
    for tab in runview.TABS:
        html = get(out, query=f"?tab={tab}")
        wrap = re.search(r'<div class="under mp"[^>]*>', html)[0]
        assert "hidden" not in wrap
        assert "Judgement differs from the game." in html
        assert "Judgement matches the game" not in html


def test_a_trusted_run_has_no_warning(out):
    write(out, 1, 0.9)
    html = get(out)
    assert "Judgement differs" not in html and "Judgement matches" in panel(html, "stats")


def test_a_run_without_an_answer(out):
    write(out, 1, 0.9)
    pane = panel(get(out, query="?tab=answer"), "critique")
    assert "Nothing stored for this run." in pane and "ask page" in pane
    assert f'href="/ask?runs={rid(1)}"' in get(out)


def test_no_model_configured_is_said_once_and_the_page_still_works(out, monkeypatch):
    from osu_critique import config
    monkeypatch.setattr(config, "llm_key", lambda: None)
    write(out, 1, 0.9)
    assert get(out).count("No model is configured") == 1
    monkeypatch.setattr(config, "llm_key", lambda: "stub")
    assert "No model is configured" not in get(out)


OLD = ("trust", "hit_error_ms", "aim_px", "windows_ms", "profile", "autopsy", "streams",
       "quarters", "time_base", "counts_detected", "whiffed_presses", "ur", "difficulty")


@pytest.mark.parametrize("drop", [*((k,) for k in OLD), OLD])
def test_old_sidecar_with_missing_fields(out, drop):
    write(out, 1, 0.9)
    objects(out, 1)
    edit(out, 1, lambda d: [d.pop(k, None) for k in drop])
    assert 'id="todo"' in get(out)


@pytest.mark.parametrize("key", ["trust", "hit_error_ms", "aim_px", "autopsy", "profile"])
def test_old_sidecar_with_null_blocks(out, key):
    write(out, 1, 0.9)
    edit(out, 1, lambda d: d.update({key: None}))
    assert 'id="todo"' in get(out)


def test_the_metrics_file_is_gone(out):
    write(out, 1, 0.9)
    (out / "m1_metrics.json").unlink()
    html = get(out)
    assert "metrics file of this run is missing" in panel(html, "todo")
    assert "No report" in panel(html, "report")


def test_without_per_object_records(out):
    write(out, 1, 0.9)
    html = get(out)
    assert "nothing to draw" in panel(html, "chart") and "<canvas" not in html
    assert 'id="object-table"' not in html


def test_a_very_long_title_steps_down(out):
    write(out, 1, 0.9)
    conn = index.connect(index.db_path(out))
    conn.execute("UPDATE beatmaps SET title = ?, title_unicode = NULL", ("Long title " * 12,))
    conn.commit()
    conn.close()
    assert '<h1 class="mtitle long">' in get(out)


def test_a_run_whose_map_is_not_indexed(out):
    write(out, 1, 0.9)
    conn = index.connect(index.db_path(out))
    conn.execute("DELETE FROM beatmaps")
    conn.commit()
    conn.close()
    assert "Artist - Title [Insane]" in get(out)


def test_a_count_the_model_does_not_share_is_explained(out):
    rows = [miss_row(i, 1000.0 + i * 100) for i in (3, 5)]
    write(out, 1, 0.9, miss=3, misses=rows)
    objects(out, 1, missed=(3, 5))
    assert "The game counted 3 misses. The replay model finds 2" in panel(get(out), "boards")
    write(out, 2, 0.9, miss=2, misses=rows)
    objects(out, 2, missed=(3, 5))
    assert "The game counted" not in panel(get(out, 2), "boards")


# ------------------------------------------- failed runs and the miss list --

def failed(out, known=True):
    """The game recorded 96 of 120 objects and 5 misses. The analysis judged all
    120, so it holds 29, and the sidecar details the 24 at the end and one real."""
    real, never = (10, 30, 50, 70, 90), tuple(range(96, 120))
    write(out, 1, 0.7, failed=True, miss=5,
          misses=[miss_row(i, 1000.0 + i * 100) for i in never + real[:1]])

    def change(doc):
        doc["n_objects"] = 120 if known else None
        doc["patterns"] = {"stream": {"n": 60, "miss": 27, "miss_rate": 0.45, "acc": 0.5},
                           "flow": {"n": 60, "miss": 2, "miss_rate": 0.03, "acc": 0.95}}
    edit(out, 1, change)
    objects(out, 1, 120, missed=real + never)
    return get(out)


def test_a_failed_run_says_which_numbers_count_objects_never_reached(out):
    html = failed(out)
    todo = panel(html, "todo")
    assert "The counts above cover the part you played" in todo
    assert "also count the 24 objects you never reached as misses" in todo
    assert "cover only the part you played" not in html
    assert "The last 24 objects were never reached" in panel(html, "chart")
    assert "The tables count the 24 objects you never reached" in panel(html, "report")


def test_a_failed_run_names_no_worst_pattern(out):
    html = failed(out)
    target = text(html.split('id="target"', 1)[1].split("</details>")[0])
    assert "By pattern" in target and "What to work on" not in target
    assert "No pattern is named for a failed run: the 24 objects" in target
    assert "27" in target                       # the table itself stays


def test_the_misses_tab_of_a_failed_run_holds_the_part_played(out):
    html = failed(out)
    boards = panel(html, "boards")
    assert "see all 5 misses" in panel(html, "todo")
    assert "every miss on the playfield (5)" in boards and "1 near-miss" in boards
    assert "leaves out the 24 objects you never reached" in boards
    assert "The game counted" not in boards
    assert "5 of 120 objects" in html and "every non-300 you got to" in html


def test_a_failed_run_without_a_known_number_gives_none(out):
    html = failed(out, known=False)
    assert "also count objects you never reached as misses" in panel(html, "todo")
    assert "Objects after the fail were never reached" in panel(html, "chart")
    assert "Objects you never reached count as misses here" in panel(html, "boards")
    assert "None" not in text(html.split("<main", 1)[1])


def test_the_miss_count_is_the_list_not_the_details_kept(out):
    missed = tuple(range(0, 120, 4))
    write(out, 1, 0.8, miss=30, misses=[miss_row(i, 1000.0 + i * 100) for i in missed[:25]])
    objects(out, 1, 120, missed=missed)
    html = get(out)
    boards = panel(html, "boards")
    assert "see all 30 misses" in panel(html, "todo")
    assert "every miss on the playfield (30)" in boards
    assert "Picked from the 25 of 30 misses the file keeps details of" in boards
    assert "never reached" not in text(html.split("<main", 1)[1])
    write(out, 2, 0.8, miss=1, misses=[miss_row(3, 1300.0)])
    objects(out, 2)
    assert "Picked from" not in panel(get(out, 2), "boards")


# -------------------------------------------------------------------- rank --

def test_the_rank_says_where_it_comes_from(out):
    write(out, 1, 0.93, miss=2)
    write(out, 2, 0.94, miss=0, score_meta=score_block("S", ok=2, great=98))
    assert "rank estimated from it" in panel(get(out, 1), "result")
    own = panel(get(out, 2), "result")
    assert "classic accuracy" in own and "lazer 98.74% · rank from the game" in own


# ------------------------------------------------------ switching in place --

@pytest.fixture
def three(out):
    for i, acc in ((1, 0.80), (2, 0.95), (3, 0.90)):
        write(out, i, acc)
    return out


def strip(html):
    return html.split('id="strip"')[1].split("</nav>")[0]


def test_the_strip_lists_every_attempt_in_the_order_played(three):
    s = strip(get(three, 2))
    assert re.findall(r'data-attempt="(\w+)"', s) == [rid(1), rid(2), rid(3)]
    assert re.findall(r'href="/run/(\w+)"', s) == [rid(1), rid(2), rid(3)]
    assert s.count('aria-current="true"') == 1
    current = [a for a in s.split("<li>") if 'aria-current="true"' in a]
    assert rid(2) in current[0] and "best" in current[0]


def test_another_attempt_opens_on_the_same_tab(three):
    s = strip(get(three, 2, "?tab=misses"))
    assert f'href="/run/{rid(1)}?tab=misses"' in s


def test_every_attempt_carries_what_the_panel_rolls_to(three):
    rows = [json.loads(h.unescape(r)) for r in
            re.findall(r"data-run='([^']+)'", strip(get(three)))]
    assert [r["acc"] for r in rows] == [80.0, 95.0, 90.0]
    assert {"300", "100", "50", "miss", "combo", "letter", "cls", "est", "ur", "mean", "std",
            "aim"} <= set(rows[0])


def test_the_strip_holds_only_this_players_runs(three):
    edit(three, 3, lambda d: d.update(player="someone else"))
    path = three / "m3_metrics.json"
    index.upsert_run(json.loads(path.read_text()), path, outdir=three, map_path=tw.DEAF)
    assert re.findall(r'data-attempt="(\w+)"', strip(get(three))) == [rid(1), rid(2)]


@pytest.mark.parametrize("tab,has,lacks", [
    ("overview", {"result"}, {"boards", "objects", "critique", "report", "annotations"}),
    ("misses", {"boards", "objects"}, {"result", "critique", "report", "annotations"}),
    ("answer", {"critique"}, {"result", "boards", "report", "annotations"}),
    ("report", {"report"}, {"result", "boards", "critique", "annotations"}),
    ("notes", {"annotations"}, {"result", "boards", "critique", "report"}),
    ("nonsense", {"result"}, {"annotations"}),
])
def test_each_tab_works_without_script(three, tab, has, lacks):
    html = get(three, query=f"?tab={tab}")
    html = re.sub(r'<div [^>]*data-tab-in=[^>]*>', "", html)   # wrappers without an id
    shown = shown_tabs(html)
    assert has <= shown and not lacks & shown


def test_every_block_the_script_exchanges_is_on_every_run_page(three):
    """app.js pairs `data-live` blocks by name, so names must be unique"""
    write(three, 4, 0.7, failed=True, trustworthy=False, delta=9)
    for i in (1, 4):
        names = re.findall(r'data-live="([^"]+)"', get(three, i))
        assert len(names) == len(set(names))
        assert {"crumb", "nav", "todo", "boards", "report", "annotations"} <= set(names)


def test_canvases_are_sized_by_the_script_not_stretched(three):
    objects(three, 1)
    tag = re.search(r'<canvas id="hiterror"[^>]*>', get(three))[0]
    assert " width=" not in tag
    js = TestClient(create_app(outdir=three, index_on_boot=False)).get("/static/app.js").text
    assert "devicePixelRatio" in js


def test_the_note_form_comes_back_to_the_notes_tab(three):
    client = TestClient(create_app(outdir=three, index_on_boot=False))
    r = client.post(f"/run/{rid(1)}/annotations", data={"body": "late here", "tag": ""},
                    follow_redirects=False)
    assert r.status_code == 303
    page = client.get(r.headers["location"]).text
    assert "late here" in panel(page, "annotations")
    assert r.headers["location"].endswith("?tab=notes")
    assert "1 on this run" in panel(page, "annotations")


def test_played_only_failure_needs_no_whole_map_warning(out):
    write(out, 1, 0.7, failed=True, miss=5)
    edit(out, 1, lambda m: m.update(
        played_only=True, n_objects=96, n_objects_map=120,
        patterns={"flow": {"n": 96, "miss": 5, "miss_rate": 5 / 96}}))
    objects(out, 1, 96, missed=(10, 30, 50, 70, 90))
    html = get(out)
    assert "covers only the part you played" in panel(html, "todo")
    assert "never reached" not in text(html.split("<main", 1)[1])
    assert "No primary target" in panel(html, "report")
    assert "every miss on the playfield (5)" in panel(html, "boards")
