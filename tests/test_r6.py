"""OVERHAUL R6: the page fixes.

Invariants:
- the dashboard's recommend build is cached per input stamp and hands out
  copies; a blacklist change is a new key;
- "open in osu!" answers an htmx request in place (no redirect), and a plain
  POST still redirects with the note before the fragment;
- hiding a map offers an undo on the next page;
- the feed's best/worst are band-corrected when the band has a median;
- /maps says when a search matched nothing, and pages by "previous/next" under
  any sort but "recent";
- the map page draws accuracy per attempt; the run page links its neighbours
  and says where this run ranks on its map;
- settings shows the address the server actually listens on.
"""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi", reason="web extra not installed")

from fastapi.testclient import TestClient  # noqa: E402

from osu_critique import dashboard, digest, index  # noqa: E402
from osu_critique.web import data  # noqa: E402
from osu_critique.web.app import _with_flag, create_app  # noqa: E402

import test_dashboard as td  # noqa: E402
import test_web as tw  # noqa: E402
from test_dashboard import settings_file  # noqa: E402,F401
from test_web import no_lazer_scan  # noqa: E402,F401


@pytest.fixture
def dash(tmp_path, settings_file):  # noqa: F811
    out = td.build_corpus(tmp_path)
    return TestClient(create_app(outdir=out, index_on_boot=False))


@pytest.fixture
def web(tmp_path):
    out = tw.build_corpus(tmp_path)
    return TestClient(create_app(outdir=out, index_on_boot=False))


def run_id(client, tag):
    conn = index.open_readonly(client.app.state.outdir)
    try:
        return conn.execute("SELECT run_id FROM runs WHERE tag = ?", (tag,)).fetchone()[0]
    finally:
        conn.close()


# --------------------------------------------------------------- dashboard --

def test_the_recommend_build_is_cached_and_handed_out_as_a_copy(dash, monkeypatch):
    from osu_critique import blacklist, recommend

    calls = []
    real = recommend.build
    monkeypatch.setattr(recommend, "build",
                        lambda *a, **k: calls.append(1) or real(*a, **k))
    out = dash.app.state.outdir
    conn = index.open_readonly(out)
    try:
        first = dashboard.cached_recommend(out, conn, player=None, limit=3)
        first["mutated"] = True
        second = dashboard.cached_recommend(out, conn, player=None, limit=3)
        assert len(calls) == 1 and "mutated" not in second
        blacklist.add_map(out, td.MAP_NEW)
        dashboard.cached_recommend(out, conn, player=None, limit=3)
        assert len(calls) == 2                     # the blacklist file is in the key
    finally:
        conn.close()


def test_open_answers_htmx_in_place_and_redirects_otherwise(dash, monkeypatch):
    from osu_critique.web import app as web_app

    monkeypatch.setattr(web_app, "_launch_uri", lambda uri, exec_line=None: (True, ""))
    conn = index.connect(index.db_path(dash.app.state.outdir))
    conn.execute("UPDATE library_beatmaps SET beatmap_id = 7 WHERE beatmap_md5 = ?",
                 (td.MAP_NEW,))
    conn.commit()
    conn.close()
    hx = dash.post("/open", data={"md5": td.MAP_NEW, "next": "/"},
                   headers={"HX-Request": "true"}, follow_redirects=False)
    assert hx.status_code == 200 and "<html" not in hx.text
    plain = dash.post("/open", data={"md5": td.MAP_NEW, "next": "/#w-recommend"},
                      follow_redirects=False)
    assert plain.headers["location"] == "/?open=ok#w-recommend"


def test_with_flag_puts_the_query_before_the_fragment():
    assert _with_flag("/#w", "open=ok") == "/?open=ok#w"
    assert _with_flag("/maps?q=x", "open=ok") == "/maps?q=x&open=ok"


def test_hiding_a_map_offers_an_undo(dash):
    r = dash.post("/blacklist", data={"md5": td.MAP_NEW, "scope": "map", "next": "/"},
                  follow_redirects=False)
    loc = r.headers["location"]
    assert f"hidden=map:{td.MAP_NEW}" in loc
    page = dash.get(loc.split("#")[0]).text
    assert 'class="undo-note' in page and 'action="/blacklist/remove"' in page
    # junk in the parameter is ignored, never echoed
    assert "undo-note" not in dash.get("/?hidden=map:<script>").text


# -------------------------------------------------------------------- feed --

def test_best_and_worst_are_band_corrected():
    runs = [{"accuracy": 0.99, "sr": 2.0, "map": "easy"},      # median 0.995 there
            {"accuracy": 0.93, "sr": 6.0, "map": "hard"},      # median 0.90 there
            {"accuracy": 0.97, "sr": 4.0, "map": "mid"}]       # median 0.98 there
    medians = {2.0: 0.995, 6.0: 0.90, 4.0: 0.98}
    best, worst = digest.best_worst(runs, medians)
    assert best["map"] == "hard" and best["vs_band_pp"] == pytest.approx(3.0)
    assert worst["map"] == "mid"           # raw accuracy would have said "hard"
    raw_best, raw_worst = digest.best_worst([dict(r) for r in runs], {})
    assert raw_best["map"] == "easy" and raw_best["vs_band_pp"] is None
    assert digest.best_worst([], {}) == (None, None)


# -------------------------------------------------------------------- maps --

def test_an_empty_search_says_so_and_offers_to_clear(web):
    page = web.get("/maps", params={"q": "zzznothing"}).text
    assert "No map you have played matches" in page and "zzznothing" in page
    assert "No played maps yet" not in page


def test_map_cards_carry_the_latest_attempt_and_its_change(web):
    page = web.get("/maps").text
    assert "last <b>95.00%</b>" in page
    assert "▲ +15.00 pp" in page                       # 80 % first, 95 % latest
    assert "played</span>" in page                     # the count says what it counts


def test_pager_words_follow_the_sort(web, monkeypatch):
    real = data.list_maps
    monkeypatch.setattr(data, "list_maps",
                        lambda conn, **k: real(conn, **{**k, "limit": 1}))
    # two played maps, one per page
    assert "older →" in web.get("/maps", params={"sort": "recent"}).text
    assert "← newer" in web.get("/maps", params={"sort": "recent", "offset": 1}).text
    assert "next →" in web.get("/maps", params={"sort": "accuracy"}).text
    other = web.get("/maps", params={"sort": "accuracy", "offset": 1}).text
    assert "← previous" in other and "newer" not in other


# ----------------------------------------------------------- map and run --

def test_progress_plot_needs_two_attempts_and_flags_the_best():
    assert data.progress_plot([]) is None
    attempts = [{"accuracy": a, "played_at": f"2026-01-0{i}", "run_id": str(i)}
                for i, a in enumerate((0.9, 0.97, 0.95), start=1)]
    pg = data.progress_plot(attempts)
    assert pg["n"] == 3 and [p["best"] for p in pg["points"]] == [False, True, False]
    assert pg["delta_pp"] == pytest.approx(5.0)
    assert all(t["label"].endswith("%") for t in pg["ticks"])   # the y-axis has units


def test_map_page_has_the_progress_chart_and_no_cli_pointer(web):
    page = web.get(f"/map/{tw.MAP_A}").text
    assert 'id="progress"' in page and 'class="progress-plot"' in page
    assert "osu-critique attempts" not in page
    assert "pts</td>" not in page and "pp</td>" in page
    assert 'aria-label="note text"' in page
    crumbs = page.split('class="crumbs"')[1].split("</div>")[0]
    assert "DEAFHEAVEN" in crumbs                      # the map, not the difficulty


def test_run_page_links_neighbours_and_ranks_the_run(web):
    a2 = run_id(web, "a2")
    page = web.get(f"/run/{a2}").text
    assert f'href="/run/{run_id(web, "a1")}" rel="prev"' in page
    assert f'href="/run/{run_id(web, "a3")}" rel="next"' in page
    assert "2nd best of 3 on this map" in page
    assert "retry in osu!" in page
    rail = page.split('class="rail')[1].split("</nav>")[0]
    for jargon in (">llm<", ">boards<", ">report<"):
        assert jargon not in rail
    first = web.get(f"/run/{run_id(web, 'b1')}").text
    assert 'rel="prev"' not in first


# ------------------------------------------------------------ contradictions --

def test_settings_shows_the_real_bind(dash):
    dash.app.state.bind = "127.0.0.1:8799"
    assert "<code>127.0.0.1:8799</code>" in dash.get("/settings").text
    del dash.app.state.bind
    assert "(configured)" in dash.get("/settings").text


def test_accuracy_is_labelled_as_the_stable_formula():
    from osu_critique.web import glossary

    long = glossary.BY_ID["accuracy"]["long"]
    assert "lazer" in long and "stable" in long


def test_a_digest_written_before_the_band_correction_still_renders(tmp_path):
    import json

    out = tw.build_corpus(tmp_path)
    digest.build(outdir=out, since="2026-09-01T00:00:00", ingest_first=False)
    for side in digest.digests_dir(out).glob("*.json"):
        doc = json.loads(side.read_text())
        for key in ("best", "worst"):
            (doc.get(key) or {}).pop("vs_band_pp", None)
        side.write_text(json.dumps(doc))
    r = TestClient(create_app(outdir=out, index_on_boot=False)).get("/feed")
    assert r.status_code == 200 and "vs your band" not in r.text.split("best")[1][:40]
