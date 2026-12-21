"""Route tests for the dashboard and its settings (needs the ``[web]`` extra).

The dashboard is settings-driven, so most of these check the round trip:
a POST changes the file, the next GET obeys it. A malformed settings file must
never blank the page — that is the failure mode a config UI always ships with.
"""
from __future__ import annotations

import json
from html.parser import HTMLParser
from datetime import datetime, timedelta
from pathlib import Path

import pytest

pytest.importorskip("fastapi", reason="web extra not installed")

from fastapi.testclient import TestClient  # noqa: E402

from osu_critique import blacklist, dashboard, index, library  # noqa: E402
from osu_critique.web.app import create_app  # noqa: E402

MAP_PLAYED = "a" * 32
MAP_NEW = "b" * 32
MAP_HARD = "c" * 32
MAP_MANIA = "d" * 32
ALL_WIDGETS = [w["id"] for w in dashboard.WIDGETS]


def ago(days: float) -> str:
    return (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")


def metrics_doc(tag, beatmap, accuracy, played_at, player="ran27"):
    return {
        "schema_version": 1, "tag": tag, "beatmap_md5": beatmap,
        "replay_md5": tag.ljust(32, "0")[:32], "played_at": played_at,
        "player": player, "map": f"Map {beatmap[0].upper()} [Insane]",
        "mods": {}, "mod_string": "NM", "time_scale": 1.0,
        "difficulty": {"CS": 4.0, "AR": 9.0, "OD": 8.0, "HP": 5.0},
        "n_objects": 300, "n_objects_map": 300, "accuracy": accuracy,
        "max_combo": 100, "full_combo": False, "ur": 120.0,
        "ur_pct_of_300_window": 50.0,
        "hit_error_ms": {"mean": 0.0, "std": 20.0, "p10": -20.0, "p90": 20.0},
        "counts_recorded": {"300": 290, "100": 8, "50": 0, "miss": 2},
        "counts_detected": {"300": 290, "100": 8, "50": 0, "miss": 2},
        "trust": {"trustworthy": True, "abs_delta_total": 0, "judged": 300},
        "failed_play": False, "time_base": {"overridden": False},
        "aim_mode": {"is_relax": False},
    }


def map_feats(md5, title, *, sr=5.0, mode=0, length_ms=90_000, set_id=None):
    return {
        "beatmap_md5": md5, "map_path": f"/maps/{md5}.osu", "feature_version": library.FEATURE_VERSION,
        "set_id": set_id, "beatmap_id": None, "mode": mode, "title": title,
        "artist": "Artist", "creator": "Mapper", "version": "Insane",
        "sr": sr, "bpm": 180.0, "length_ms": length_ms, "ar": 9.0, "od": 8.0,
        "cs": 4.0, "hp": 5.0, "n_objects": 300, "n_circles": 300, "n_sliders": 0,
        "n_spinners": 0, "slider_ratio": 0.2, "density": 3.0,
        "dense_share": 0.2, "stream_share": 0.2, "jump_share": 0.2,
        "bigjump_share": 0.2, "anti_flow_share": 0.2, "flow_share": 0.2,
        "kiai_share": 0.0, "strain_aim_max": 10.0, "strain_speed_max": 10.0,
        "sustained_share": 0.3, "sustained_max": 20, "sustained_nps": 6.0,
        "rank_status": "ranked",
        "rosu": {"stars": sr, "aim": 2.0, "speed": 2.0, "slider_factor": 0.95,
                 "speed_note_count": 90.0, "aim_difficult_strain_count": 40.0,
                 "speed_difficult_strain_count": 40.0},
        "classes": {"any_shape": 0.0, "any_walk": 0.05, "any_curve": 0.05,
                    "keys": {"leg:wide/snap": 0.1}},
    }


def build_corpus(tmp_path: Path) -> Path:
    out = tmp_path / "out"
    out.mkdir()
    (out / "stars_by_md5.json").write_text(json.dumps({MAP_PLAYED: {"NM": 5.0}}))
    conn = index.connect(index.db_path(out))
    try:
        library.upsert(conn, map_feats(MAP_PLAYED, "Played Map", set_id=1),
                       mtime=1.0, size=1)
        library.upsert(conn, map_feats(MAP_NEW, "New Map", set_id=2),
                       mtime=1.0, size=1)
        library.upsert(conn, map_feats(MAP_HARD, "Too Hard", sr=9.5, set_id=3),
                       mtime=1.0, size=1)
        library.upsert(conn, map_feats(MAP_MANIA, "Mania Map", mode=3, set_id=4),
                       mtime=1.0, size=1)
        conn.execute("INSERT INTO meta (key, value) VALUES ('library_scanned_at', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (datetime.now().isoformat(timespec="seconds"),))
        conn.commit()
    finally:
        conn.close()
    for i, days in enumerate((2, 5, 9)):
        doc = metrics_doc(f"p{i}", MAP_PLAYED, 0.90 + i * 0.01, ago(days))
        path = out / f"{doc['tag']}_metrics.json"
        path.write_text(json.dumps(doc))
        index.upsert_run(doc, path, outdir=out)
    # the .osu would carry the set id; the fixture has no map file, so set it
    # after the runs exist (the first upsert creates the beatmaps row)
    conn = index.connect(index.db_path(out))
    try:
        conn.execute("UPDATE beatmaps SET set_id = 1 WHERE beatmap_md5 = ?",
                     (MAP_PLAYED,))
        conn.commit()
    finally:
        conn.close()
    return out


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "config" / "dashboard.json"
    monkeypatch.setattr(dashboard, "settings_path", lambda: path)
    monkeypatch.setattr("osu_critique.digest._export_mtimes", lambda: [])
    return path


@pytest.fixture
def client(tmp_path, settings_file):
    out = build_corpus(tmp_path)
    return TestClient(create_app(outdir=out, index_on_boot=False))


def ids(html: str) -> list[str]:
    """Widget ids in document order (the page order the rail also uses)."""
    found = [(html.index(f'id="w-{w}"'), f"w-{w}")
             for w in ALL_WIDGETS if f'id="w-{w}"' in html]
    return [name for _pos, name in sorted(found)]


# --------------------------------------------------------------- the page --

def test_dashboard_is_the_home_page_and_maps_moved(client):
    home = client.get("/")
    assert home.status_code == 200
    # the h1 is the page's name for a screen reader; sighted readers get the
    # hero, which is the numbers, not a label saying "dashboard"
    assert '<h1 class="sr-only">dashboard</h1>' in home.text
    assert 'class="hero-line"' in home.text
    assert 'class="card"' not in home.text
    maps = client.get("/maps")
    assert maps.status_code == 200
    assert 'class="card"' in maps.text


def test_every_default_widget_is_on_the_page(client):
    html = client.get("/").text
    assert ids(html) == [f"w-{w}" for w in ALL_WIDGETS]
    assert "ran27" in html


def test_the_toc_lists_the_enabled_widgets(client):
    html = client.get("/").text
    for widget in ALL_WIDGETS:
        assert f'data-spy="w-{widget}"' in html


def test_recommendations_appear_and_explain_themselves(client):
    html = client.get("/").text
    assert "New Map" in html
    assert "never played" in html
    assert "Too Hard" not in html          # outside the star band
    assert "Mania Map" not in html         # not std


def test_library_state_is_reported(client):
    html = client.get("/").text
    assert "library: 4 difficulties on disk" in html


def test_the_page_says_when_the_library_was_never_scanned(tmp_path, settings_file):
    out = tmp_path / "out"
    out.mkdir()
    app = create_app(outdir=out, index_on_boot=False)
    page = TestClient(app).get("/")
    # no index at all: the empty page, not a crash
    assert page.status_code == 200
    assert "batch" in page.text or "index" in page.text


def test_unscanned_library_hint_when_runs_exist_but_maps_do_not(tmp_path, settings_file):
    out = tmp_path / "out"
    out.mkdir()
    doc = metrics_doc("q0", MAP_PLAYED, 0.9, ago(1))
    path = out / "q0_metrics.json"
    path.write_text(json.dumps(doc))
    index.upsert_run(doc, path, outdir=out)
    page = TestClient(create_app(outdir=out, index_on_boot=False)).get("/")
    assert "library: <span class=\"warn\">not scanned" in page.text
    assert "osu-critique library scan" in page.text


# ---------------------------------------------------------------- settings --

def test_a_disabled_widget_disappears_from_the_page(client):
    r = client.post("/settings", data={"w:recommend": "on", "player": "",
                                       "stretch": "0.5", "cards": "6",
                                       "bucket": ["new", "improver"]},
                    follow_redirects=False)
    assert r.status_code in (302, 303)
    html = client.get("/").text
    assert ids(html) == ["w-recommend"]
    assert "w-trend" not in html


def test_order_follows_the_settings_file(client, settings_file):
    doc = dashboard.defaults()
    doc["widgets"] = list(reversed(doc["widgets"]))
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(json.dumps(doc))
    html = client.get("/").text
    assert ids(html) == [f"w-{w['id']}" for w in doc["widgets"]]


def test_moving_a_widget_up_keeps_the_other_controls(client, settings_file):
    doc = dashboard.defaults()
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(json.dumps(doc))
    data = {"player": "", "stretch": "0.5", "cards": "6",
            "bucket": ["new", "improver"]}
    for w in doc["widgets"]:
        data[f"w:{w['id']}"] = "on"
    data["move:trend"] = "up"
    r = client.post("/settings", data=data, follow_redirects=False)
    assert r.status_code in (302, 303)
    saved = json.loads(settings_file.read_text())
    order = [w["id"] for w in saved["widgets"]]
    assert order.index("trend") == order.index("weakspots") - 1
    assert all(w["on"] for w in saved["widgets"])


def test_a_toggle_and_a_move_in_one_submit(client, settings_file):
    doc = dashboard.defaults()
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(json.dumps(doc))
    data = {"player": "", "stretch": "0.5", "cards": "6",
            "bucket": ["new"], "move:weakspots": "up"}
    for w in doc["widgets"]:
        if w["id"] != "trend":
            data[f"w:{w['id']}"] = "on"
    client.post("/settings", data=data, follow_redirects=False)
    saved = json.loads(settings_file.read_text())
    order = [w["id"] for w in saved["widgets"]]
    assert order.index("weakspots") == order.index("recommend") - 1
    assert not next(w for w in saved["widgets"] if w["id"] == "trend")["on"]
    assert saved["buckets"] == ["new"]


def test_malformed_settings_file_still_renders_the_defaults(client, settings_file):
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text("{{ nonsense")
    html = client.get("/").text
    assert ids(html) == [f"w-{w}" for w in ALL_WIDGETS]


def test_unknown_ids_are_ignored_and_missing_ones_defaulted(client, settings_file):
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(json.dumps({
        "widgets": [{"id": "weakspots", "on": True, "window": None},
                    {"id": "wat", "on": False, "window": 3}],
    }))
    saved = dashboard.load()
    order = [w["id"] for w in saved["widgets"]]
    # the stored widget keeps its place; the missing ones go in at their
    # catalogue position (session first, trend after weakspots), not at the end
    assert order == ["session", "goal", "queue", "recommend", "weakspots", "trend"]
    assert "wat" not in [w["id"] for w in saved["widgets"]]
    assert len(saved["widgets"]) == len(ALL_WIDGETS)


def test_out_of_range_controls_are_clamped():
    doc = dashboard.normalise({"stretch": 9, "cards": 42,
                               "buckets": ["nonsense"], "player": "  x  "})
    assert doc["stretch"] == 1.0
    assert doc["cards"] == 3     # out of the offered 3/6/9: the default
    assert doc["buckets"] == ["new", "improver"]
    assert doc["player"] == "x"


def test_a_window_not_offered_falls_back(tmp_path):
    path = tmp_path / "dashboard.json"
    path.write_text(json.dumps({"widgets": [
        {"id": "trend", "on": True, "window": 999}]}))
    doc = dashboard.normalise(json.loads(path.read_text()))
    trend = next(w for w in doc["widgets"] if w["id"] == "trend")
    assert trend["window"] in (13, 26)


def test_reset_restores_defaults(client, settings_file):
    client.post("/settings", data={"w:recommend": "on", "reset": "1"},
                follow_redirects=False)
    saved = json.loads(settings_file.read_text())
    assert [w["id"] for w in saved["widgets"]] == ALL_WIDGETS
    assert all(w["on"] for w in saved["widgets"])


def test_player_override_changes_what_the_page_says(client, settings_file, tmp_path):
    out = client.app.state.outdir
    doc = metrics_doc("other0", MAP_PLAYED, 0.5, ago(1), player="someone")
    path = Path(out) / "other0_metrics.json"
    path.write_text(json.dumps(doc))
    index.upsert_run(doc, path, outdir=out)
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(json.dumps({"player": "someone"}))
    html = client.get("/").text
    assert "<b>someone</b>" in html


def test_settings_page_shows_resolved_paths_read_only(client):
    page = client.get("/settings").text
    assert "resolved paths" in page
    assert "blacklist" in page
    # nothing that writes a key or a bind address
    for forbidden in ('name="llm_key"', 'name="host"', 'name="port"'):
        assert forbidden not in page


# --------------------------------------------------------------- blacklist --

def test_the_cross_on_a_card_blocks_the_map(client, settings_file, tmp_path):
    out = client.app.state.outdir
    assert "New Map" in client.get("/").text
    r = client.post("/blacklist", data={"md5": MAP_NEW, "scope": "map", "next": "/"},
                    follow_redirects=False)
    assert r.status_code in (302, 303)
    assert MAP_NEW in blacklist.load(out)["maps"]
    assert "New Map" not in client.get("/").text
    conn = index.connect(index.db_path(out))
    try:
        keys = {row["key"] for row in conn.execute("SELECT key FROM blacklist")}
    finally:
        conn.close()
    assert MAP_NEW in keys


def test_the_set_button_blocks_the_whole_set(client, settings_file):
    out = client.app.state.outdir
    client.post("/blacklist", data={"md5": MAP_NEW, "set_id": "2",
                                    "scope": "set", "next": "/"})
    doc = blacklist.load(out)
    assert doc["sets"] == [2]
    assert doc["maps"] == []


def test_settings_lists_and_unblocks(client, settings_file):
    out = client.app.state.outdir
    blacklist.add_map(out, MAP_NEW)
    page = client.get("/settings").text
    assert MAP_NEW in page
    client.post("/blacklist/remove", data={"md5": MAP_NEW, "next": "/settings"},
                follow_redirects=False)
    assert blacklist.load(out)["maps"] == []


# ------------------------------------------------------------------ learn --

def test_learn_defines_every_term_with_a_stable_anchor(client):
    r = client.get("/learn")
    assert r.status_code == 200
    from osu_critique.web import glossary
    for term in glossary.TERMS:
        assert f'id="{term["id"]}"' in r.text
        assert term["short"] and term["long"] and term["how"] and term["doc"]
        assert term["id"] == term["id"].lower().replace(" ", "-")
    ids = [t["id"] for t in glossary.TERMS]
    assert len(ids) == len(set(ids))


def test_every_glossary_link_on_the_dashboard_resolves(client):
    """The done-when: no card may point at an anchor that does not exist."""
    import re
    page = client.get("/").text
    learn = client.get("/learn").text
    targets = set(re.findall(r'href="/learn#([a-z0-9-]+)"', page))
    assert targets, "the dashboard links to no glossary anchor at all"
    missing = sorted(t for t in targets if f'id="{t}"' not in learn)
    assert missing == []


def test_terms_carry_a_tooltip_not_just_a_link(client):
    page = client.get("/").text
    assert 'class="gloss"' in page
    assert 'title="your miss rate minus your own median' in page


def test_learn_is_linked_from_the_dashboard_header(client):
    assert 'href="/learn"' in client.get("/").text


def test_glossary_internal_backlinks_exist(client):
    import re
    learn = client.get("/learn").text
    backlinks = set(re.findall(r'href="#([a-z]+)"', learn))
    for target in backlinks:
        assert f'id="{target}"' in learn


# ---------------------------------------------------- blacklist everywhere --

def test_the_listing_card_can_blacklist_and_unblock(client):
    out = client.app.state.outdir
    page = client.get("/maps").text
    assert 'class="card-x"' in page
    assert "never suggest this map" in page
    client.post("/blacklist", data={"md5": MAP_PLAYED, "scope": "map",
                                    "next": "/maps"})
    blocked_page = client.get("/maps").text
    assert "card-wrap is-blocked" in blocked_page
    assert "suggest this map again" in blocked_page
    assert MAP_PLAYED in blacklist.load(out)["maps"]
    client.post("/blacklist/remove", data={"md5": MAP_PLAYED, "next": "/maps"})
    assert blacklist.load(out)["maps"] == []
    assert "card-wrap is-blocked" not in client.get("/maps").text


def test_the_map_page_can_blacklist_the_difficulty_and_the_set(client):
    out = client.app.state.outdir
    page = client.get(f"/map/{MAP_PLAYED}").text
    assert "never suggest this difficulty" in page
    assert "whole set" in page
    client.post("/blacklist", data={"md5": MAP_PLAYED, "scope": "map",
                                    "next": f"/map/{MAP_PLAYED}"})
    page = client.get(f"/map/{MAP_PLAYED}").text
    assert "blacklisted" in page and "unblock" in page
    client.post("/blacklist/remove", data={"md5": MAP_PLAYED,
                                           "next": f"/map/{MAP_PLAYED}"})
    assert "never suggest this difficulty" in client.get(f"/map/{MAP_PLAYED}").text


def test_a_stale_library_shows_a_rescan_notice_not_titles(client):
    out = client.app.state.outdir
    conn = index.connect(index.db_path(out))
    try:
        conn.execute("UPDATE library_beatmaps SET feature_version = 2")
        conn.commit()
    finally:
        conn.close()
    html = client.get("/").text
    assert "library scan --rebuild" in html
    assert "New Map" not in html


# ------------------------------------------------------------ open in osu --

def test_a_recommendation_opens_in_osu_through_the_server(client):
    """The button posts the md5; the server builds the URI from the index."""
    out = client.app.state.outdir
    conn = index.connect(index.db_path(out))
    try:
        conn.execute("UPDATE library_beatmaps SET beatmap_id = 424242, "
                     "set_id = 31337 WHERE beatmap_md5 = ?", (MAP_NEW,))
        conn.commit()
    finally:
        conn.close()
    page = client.get("/").text
    assert 'action="/open"' in page
    assert f'name="md5" value="{MAP_NEW}"' in page


def test_the_open_route_launches_the_beattap_in_the_game(client, monkeypatch):
    from osu_critique.web import app as web_app

    out = client.app.state.outdir
    conn = index.connect(index.db_path(out))
    try:
        conn.execute("UPDATE library_beatmaps SET beatmap_id = 424242 "
                     "WHERE beatmap_md5 = ?", (MAP_NEW,))
        conn.commit()
    finally:
        conn.close()
    seen = []
    monkeypatch.setattr(web_app, "_launch_uri",
                        lambda uri, exec_line=None: (seen.append(uri) or True, ""))
    r = client.post("/open", data={"md5": MAP_NEW, "next": "/#w-recommend"},
                    follow_redirects=False)
    assert r.status_code in (302, 303)
    assert seen == ["osu://b/424242"]
    assert r.headers["location"] == "/?open=ok#w-recommend"


def test_a_flatpak_entry_is_launched_by_app_id_not_by_gio(monkeypatch):
    """The exported flatpak entry passes URLs through --file-forwarding.

    `gio open osu://b/1876815` therefore becomes `Failed to open
    ‘/tmp/osu:/b/1876815’` — and the detached launcher still exits 0, which is
    why the button looked like it worked. Calling the app id keeps the URI.
    """
    from osu_critique.web import app as web_app

    exec_line = ("/usr/bin/flatpak run --branch=stable --arch=x86_64 "
                 "--command=start-osu --file-forwarding sh.ppy.osu @@ %F @@")
    assert web_app._flatpak_app_id(exec_line) == "sh.ppy.osu"
    argv = web_app._launch_candidates("osu://b/1876815", exec_line)[0]
    assert argv == ["flatpak", "run", "sh.ppy.osu", "osu://b/1876815"]
    assert "osu://b/1876815" in argv            # not rewritten to /tmp/...
    assert "%F" not in argv and "@@" not in argv


def test_a_plain_desktop_entry_still_goes_through_gio():
    from osu_critique.web import app as web_app

    assert web_app._flatpak_app_id("/usr/bin/osu-lazer %u") is None
    assert web_app._flatpak_app_id(None) is None
    assert web_app._launch_candidates("osu://b/1", "/usr/bin/osu-lazer %u")[0] == \
        ["gio", "open", "osu://b/1"]


def test_a_map_with_only_a_set_id_opens_the_set(client, monkeypatch):
    from osu_critique.web import app as web_app

    out = client.app.state.outdir
    conn = index.connect(index.db_path(out))
    try:
        conn.execute("UPDATE library_beatmaps SET beatmap_id = NULL, set_id = 31337 "
                     "WHERE beatmap_md5 = ?", (MAP_NEW,))
        conn.commit()
    finally:
        conn.close()
    seen = []
    monkeypatch.setattr(web_app, "_launch_uri",
                        lambda uri, exec_line=None: (seen.append(uri) or True, ""))
    client.post("/open", data={"md5": MAP_NEW, "next": "/"}, follow_redirects=False)
    assert seen == ["osu://s/31337"]


def test_the_open_route_cannot_be_asked_to_open_anything_else(client, monkeypatch):
    from osu_critique.web import app as web_app

    seen = []
    monkeypatch.setattr(web_app, "_launch_uri",
                        lambda uri, exec_line=None: (seen.append(uri) or True, ""))
    for md5 in ("", "javascript:alert(1)", "../../etc/passwd", "f" * 32):
        r = client.post("/open", data={"md5": md5, "next": "/"},
                        follow_redirects=False)
        assert r.headers["location"].endswith("open=no-id")
    assert seen == []


def test_a_failed_launch_says_so(client, monkeypatch):
    from osu_critique.web import app as web_app

    out = client.app.state.outdir
    conn = index.connect(index.db_path(out))
    try:
        conn.execute("UPDATE library_beatmaps SET beatmap_id = 424242 "
                     "WHERE beatmap_md5 = ?", (MAP_NEW,))
        conn.commit()
    finally:
        conn.close()
    monkeypatch.setattr(web_app, "_launch_uri",
                        lambda uri, exec_line=None: (False, "boom"))
    r = client.post("/open", data={"md5": MAP_NEW, "next": "/"},
                    follow_redirects=False)
    assert r.headers["location"].endswith("open=error")


def test_the_dashboard_reports_what_the_open_click_did(client):
    assert "osu! was asked to open that map" in client.get("/?open=ok").text
    assert "Could not launch osu!" in client.get("/?open=error").text
    assert "no online id" in client.get("/?open=no-id").text


def test_the_map_page_offers_the_game_link_both_ways(client):
    out = client.app.state.outdir
    conn = index.connect(index.db_path(out))
    try:
        conn.execute("UPDATE beatmaps SET beatmap_id = 555001, set_id = 999001 "
                     "WHERE beatmap_md5 = ?", (MAP_PLAYED,))
        conn.commit()
    finally:
        conn.close()
    page = client.get(f"/map/{MAP_PLAYED}").text
    assert 'action="/open"' in page
    assert "open in osu!" in page
    # the raw protocol link stays for a page served from another machine
    assert 'href="osu://b/555001"' in page
    assert "osu:// link" in page


# ------------------------------------------------------------- the cut-down --

def test_removed_widgets_stay_removed(client, settings_file):
    # an old settings file still names them: they are dropped, not a 500
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(json.dumps({"widgets": [
        {"id": "calendar", "on": True}, {"id": "recent", "on": True},
        {"id": "whatsnew", "on": True}, {"id": "form", "on": True},
        {"id": "skills", "on": True}]}))
    assert [w["id"] for w in dashboard.load()["widgets"]] == ALL_WIDGETS
    html = client.get("/").text
    for gone in ("w-calendar", "w-recent", "w-whatsnew", "w-form", "w-skills"):
        assert f'id="{gone}"' not in html


def test_play_next_shows_three_cards_each_with_evidence(client):
    html = client.get("/").text
    assert html.count('class="rec-why"') <= dashboard.SHOWN_CARDS
    assert "New Map" in html
    assert "never played" in html or "play it through" in html


def test_hero_is_one_line_without_an_empty_30_day_window(tmp_path, settings_file):
    out = tmp_path / "out"
    out.mkdir()
    doc = metrics_doc("old0", MAP_PLAYED, 0.9, ago(45))
    path = out / "old0_metrics.json"
    path.write_text(json.dumps(doc))
    index.upsert_run(doc, path, outdir=out)
    html = TestClient(create_app(outdir=out, index_on_boot=False)).get("/").text
    assert 'class="hero-line"' in html
    assert "Last play 45 d ago" in html
    assert "30 d:" not in html and "0 plays" not in html
    assert "90 d:" in html


def test_hero_quotes_30_days_when_there_were_plays(client):
    assert "30 d:" in client.get("/").text


def test_recommend_picks_carry_structured_evidence():
    from osu_critique import recommend
    w = {"key": "aim_weight", "label": "aim weight", "bad_side": "high",
         "split": 2.0}
    ev = recommend._evidence(w, {"aim_weight": 3.0})
    assert ev["key"] == "aim_weight"
    assert ev["side"] == "high"
    assert ev["map"] is not None and ev["typical"] is not None


def test_play_next_cards_show_the_distance_from_comfort(client):
    html = client.get("/").text
    assert "★ vs comfort" in html


def test_a_thin_week_is_marked_and_never_sets_the_median(tmp_path):
    """OVERHAUL R3: a week under the floor is faded, and it neither moves the
    median nor counts as the best week."""
    out = tmp_path / "out"
    out.mkdir()
    for i in range(dashboard.MIN_WEEK_PLAYS):          # a solid week at 90%
        doc = metrics_doc(f"s{i}", MAP_PLAYED, 0.90, ago(15 + i * 0.1))
        path = out / f"{doc['tag']}_metrics.json"
        path.write_text(json.dumps(doc))
        index.upsert_run(doc, path, outdir=out)
    doc = metrics_doc("lucky", MAP_PLAYED, 0.99, ago(1))  # one lucky play
    path = out / "lucky_metrics.json"
    path.write_text(json.dumps(doc))
    index.upsert_run(doc, path, outdir=out)
    conn = index.open_readonly(out)
    t = dashboard.trend(conn, "ran27", weeks=8)
    thin = [p for p in t["points"] if p["thin"]]
    solid = [p for p in t["points"] if not p["thin"]]
    assert thin and all(p["n"] < dashboard.MIN_WEEK_PLAYS for p in thin)
    assert len(solid) == 1 and solid[0]["n"] == dashboard.MIN_WEEK_PLAYS
    assert t["median"] == pytest.approx(90.0)
    assert t["best"]["accuracy"] == pytest.approx(90.0)
    assert not any(p["under"] for p in thin)


# ------------------------------------------------------- lazer redesign ----

def _card(md5, bucket="new", label=None):
    return {"beatmap_md5": md5, "bucket": bucket,
            "evidence": {"label": label, "map": "40%", "typical": "20%"} if label else None}


def test_pick_groups_group_by_bucket_and_reason_in_order():
    recs = [_card("a", "new", "streams"), _card("b", "improver", "streams"),
            _card("c", "new", "streams"), _card("d", "new")]
    out = dashboard.pick_groups(recs)
    assert [(g["heading"], g["reason"]) for g in out["groups"]] == [
        ("New", "streams"), ("Replay and clear", "streams"), ("New", "near your level")]
    assert [p["card"]["beatmap_md5"] for p in out["groups"][0]["picks"]] == ["a", "c"]
    assert out["selected"]["beatmap_md5"] == "a" and out["index"] == 0
    assert [g["open"] for g in out["groups"]] == [True, False, False]
    # "c" is third by rank but second on screen: position and reroll follow the list
    assert out["next"] == "c"
    drawn = [p for g in out["groups"] for p in g["picks"]]
    assert [p["card"]["beatmap_md5"] for p in drawn] == ["a", "c", "b", "d"]
    assert [p["index"] for p in drawn] == [0, 1, 2, 3]
    assert [p["next"] for p in drawn] == ["c", "b", "d", "a"]
    moved = dashboard.pick_groups(recs, pick="b")
    assert (moved["index"], moved["next"]) == (2, "d")
    assert [g["open"] for g in moved["groups"]] == [False, True, False]


def test_pick_groups_select_wrap_and_ignore_unknown_picks():
    recs = [_card("a"), _card("b"), _card("c")]
    last = dashboard.pick_groups(recs, pick="c")
    assert last["selected"]["beatmap_md5"] == "c" and last["next"] == "a"
    assert dashboard.pick_groups(recs, pick="zz")["selected"]["beatmap_md5"] == "a"
    assert dashboard.pick_groups([_card("a")])["next"] is None
    assert dashboard.pick_groups([]) == {"selected": None, "index": None,
                                         "next": None, "groups": []}


def test_star_colour_follows_the_game_spectrum():
    from osu_critique.web.app import star_colour
    assert star_colour(None) == star_colour(0.0)
    assert star_colour(0.1) == "#aaaaaa"
    assert star_colour(4.9) == "#ff4e6f"
    assert star_colour(20) == "#000000"
    lo, hi = star_colour(4.0), star_colour(4.5)
    assert lo != hi and all(len(c) == 7 and c[0] == "#" for c in (lo, hi))


def test_section_hue_per_route():
    from osu_critique.web.app import section_hue
    assert section_hue("/") == 333
    assert section_hue("/maps") == section_hue("/map/x") == section_hue("/run/1") == 200
    assert section_hue("/feed") == 255
    assert section_hue("/tags") == section_hue("/collections") == 125
    assert section_hue("/settings") == 320


def test_home_sets_the_hue_and_the_nav_reaches_every_section(client):
    html = client.get("/").text
    assert '<html lang="en" style="--hue: 333">' in html
    for href in ("/", "/maps", "/feed", "/collections", "/tags", "/ask",
                 "/learn", "/settings"):
        assert f'href="{href}"' in html
    assert 'class="ohead"' in html and "since last time" in html
    assert '<html lang="en" style="--hue: 200">' in client.get("/maps").text


def test_a_pick_in_the_query_string_is_the_selected_one(client):
    html = client.get(f"/?pick={MAP_NEW}").text
    assert f'data-ss-item="{MAP_NEW}"' in html
    assert MAP_NEW in _shown(html, "ss-detail")
    assert 'aria-current="true"' in html
    # an unknown pick falls back to the first instead of failing
    assert client.get("/?pick=nope").status_code == 200


def test_blur_setting_round_trips_and_sharpens_the_backdrop(client, settings_file):
    assert dashboard.defaults()["blur"] is True
    assert dashboard.normalise({"blur": False})["blur"] is False
    assert 'class="pick-bg"' in client.get("/").text
    data = {"player": "", "stretch": "0.5", "cards": "6", "bucket": ["new", "improver"]}
    data.update({f"w:{w}": "on" for w in ALL_WIDGETS})
    client.post("/settings", data=data, follow_redirects=False)
    assert json.loads(settings_file.read_text())["blur"] is False
    assert 'class="pick-bg sharp"' in client.get("/").text
    assert 'name="blur"' in client.get("/settings").text


def test_session_and_goal_share_a_row_only_when_adjacent(client, settings_file):
    assert html_duo(client.get("/").text)
    doc = dashboard.defaults()
    order = [w["id"] for w in doc["widgets"]]
    doc["widgets"].sort(key=lambda w: {"goal": len(order)}.get(w["id"], order.index(w["id"])))
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(json.dumps(doc))
    assert not html_duo(client.get("/").text)


def html_duo(html: str) -> bool:
    return '<div class="duo">' in html


def test_star_ink_stays_readable_on_every_star_colour():
    from osu_critique.web.app import star_colour, star_ink

    def lum(hexa):
        hexa = hexa if len(hexa) == 7 else "#" + "".join(c * 2 for c in hexa[1:])
        rgb = [int(hexa[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = [v / 12.92 if v <= .03928 else ((v + .055) / 1.055) ** 2.4 for v in rgb]
        return .2126 * r + .7152 * g + .0722 * b
    for tenth in range(0, 101):
        a, b = sorted((lum(star_colour(tenth / 10)), lum(star_ink(tenth / 10))))
        assert (b + .05) / (a + .05) >= 4.5, tenth / 10


# -------------------------------------------- play next: song select in place --

class _Tree(HTMLParser):
    """Just enough of a DOM for structure assertions: tag, attrs, children, text."""
    VOID = {"input", "br", "img", "meta", "link", "hr", "source", "wbr"}

    def __init__(self, html: str):
        super().__init__()
        self.root = {"tag": "#root", "attrs": {}, "kids": [], "text": ""}
        self.stack = [self.root]
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        node = {"tag": tag, "attrs": dict(attrs), "kids": [], "text": ""}
        self.stack[-1]["kids"].append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i]["tag"] == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        for node in self.stack:
            node["text"] += data

    def find(self, pred, node=None):
        node = node or self.root
        for kid in node["kids"]:
            if pred(kid):
                yield kid
            yield from self.find(pred, kid)


def _cls(node) -> list[str]:
    return (node["attrs"].get("class") or "").split()


def _shown(html: str, cls: str) -> list[str]:
    """``data-ss-for`` keys of the ``cls`` panes that are not hidden."""
    tree = _Tree(html)
    return [n["attrs"]["data-ss-for"] for n in tree.find(
        lambda n: cls in _cls(n) and "data-ss-for" in n["attrs"])
        if "hidden" not in n["attrs"]]


def _footer(html: str) -> dict:
    tree = _Tree(html)
    foot = next(tree.find(lambda n: "ss-foot" in _cls(n)))
    return {"shown": [n["attrs"]["data-ss-for"] for n in tree.find(
                lambda n: "data-ss-for" in n["attrs"], foot) if "hidden" not in n["attrs"]],
            "pos": next(tree.find(lambda n: "data-ss-pos" in n["attrs"], foot))["text"].strip(),
            "next": [n["attrs"]["href"] for n in tree.find(
                lambda n: "data-ss-next" in n["attrs"], foot)]}


def _card_node(html: str):
    return next(_Tree(html).find(lambda n: n["attrs"].get("data-ss") == "pick"))


def test_play_next_footer_is_the_cards_last_row_and_the_notes_sit_below(client):
    html = client.get("/").text
    card = _card_node(html)
    kids = [_cls(k) for k in card["kids"]]
    # one footer for every pick, and nothing after it
    assert [i for i, c in enumerate(kids) if "ss-foot" in c] == [len(kids) - 1]
    # the notes and the filter chips are outside the card, on the page
    assert "how these were picked" not in card["text"]
    assert "Chosen against" not in card["text"]
    section = next(_Tree(html).find(lambda n: n["attrs"].get("id") == "w-recommend"))
    assert "how these were picked" in section["text"]
    assert html.index('data-ss="pick"') < html.index("how these were picked")


def test_play_next_renders_every_pick_and_shows_only_the_selected_one(client):
    html = client.get("/").text
    keys = [n["attrs"]["data-ss-item"] for n in _Tree(html).find(
        lambda n: "data-ss-item" in n["attrs"])]
    assert keys, "the fixture corpus must recommend at least one map"
    panes = [n["attrs"]["data-ss-for"] for n in _Tree(html).find(
        lambda n: "ss-detail" in _cls(n))]
    assert sorted(panes) == sorted(keys)
    assert _shown(html, "ss-detail") == [keys[0]]
    assert _footer(html)["shown"] == [keys[0]] * 2
    for key in keys:
        # every pick is selectable in place and still a plain link without script
        assert f'href="/?pick={key}#w-recommend"' in html
    if len(keys) > 1:
        other = keys[1]
        moved = client.get(f"/?pick={other}").text
        assert _shown(moved, "ss-detail") == [other]
        assert _footer(moved)["shown"] == [other] * 2


def test_play_next_panels_select_and_the_map_page_is_one_explicit_link(client):
    html = client.get("/").text
    tree = _Tree(html)
    carousel = next(tree.find(lambda n: "data-ss-list" in n["attrs"]))
    links = [n for n in tree.find(lambda n: n["tag"] == "a", carousel)]
    assert links and all("data-ss-pick" in a["attrs"] for a in links)
    assert not any(a["attrs"]["href"].startswith("/map/") for a in links)
    for detail in tree.find(lambda n: "ss-detail" in _cls(n)):
        key = detail["attrs"]["data-ss-for"]
        maps = [a for a in tree.find(lambda n: n["tag"] == "a" and
                                     n["attrs"].get("href", "").startswith("/map/"), detail)]
        assert [a["attrs"]["href"] for a in maps] == [f"/map/{key}"]
        assert maps[0]["attrs"].get("data-ss-role") == "map"


def test_play_next_actions_act_on_their_own_pick(client):
    html = client.get("/").text
    tree = _Tree(html)
    keys = [n["attrs"]["data-ss-item"] for n in tree.find(lambda n: "data-ss-item" in n["attrs"])]
    foot = next(tree.find(lambda n: "ss-foot" in _cls(n)))
    variants = list(tree.find(lambda n: "data-ss-for" in n["attrs"], foot))
    # one queue and one open-in-osu! variant per pick
    assert sorted(v["attrs"]["data-ss-for"] for v in variants) == sorted(keys * 2)
    for v in variants:
        key = v["attrs"]["data-ss-for"]
        assert v["attrs"]["data-ss-kind"] in {"queue", "queued", "open", "no-id"}
        values = {n["attrs"]["name"]: n["attrs"]["value"] for n in tree.find(
            lambda n: n["tag"] == "input", v)}
        # each posts its own pick and comes back to it
        if v["attrs"]["data-ss-kind"] in {"queue", "open"}:
            assert values["md5"] == key and values["next"] == f"/?pick={key}#w-recommend"


def test_play_next_counter_and_reroll_follow_the_list_without_script(client):
    html = client.get("/").text
    keys = [n["attrs"]["data-ss-item"] for n in _Tree(html).find(
        lambda n: "data-ss-item" in n["attrs"])]
    for i, key in enumerate(keys):
        foot = _footer(client.get(f"/?pick={key}").text)
        assert foot["pos"] == str(i + 1)
        want = [f"/?pick={keys[(i + 1) % len(keys)]}#w-recommend"] if len(keys) > 1 else []
        assert foot["next"] == want


def test_play_next_selection_script_is_wired(client):
    # the page has to load the script: without it every click is a page load
    assert '<script src="/static/app.js?v=' in client.get("/").text
    js = client.get("/static/app.js").text
    assert "function initSongSelect(root)" in js
    assert 'document.querySelectorAll("[data-ss]").forEach(initSongSelect)' in js
    body = js[js.index("function makeMotion()"):js.index("/* --------------------------------------------------------------- init -- */")]
    # selecting never navigates: it rewrites the address in place
    assert "history.replaceState" in body
    assert "location.assign" not in body and "location.href =" not in body
    # what leaves is inert, and reduced motion is asked for at each selection
    assert "el.inert = true" in body and "prefers-reduced-motion" in body
