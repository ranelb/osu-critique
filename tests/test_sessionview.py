"""The sessions page (web/sessionview.py): what it lists, and what it says.

Invariants:
- the list is cut by the home page's own rule and code, so the newest session
  here is home's last session;
- a session is judged only from ``baseline.MIN_SESSION`` scored plays on, and
  Relax, failed and untrusted plays are named as left out;
- a failed play is left out for having failed, whether or not its counts are
  trusted (analyses with ``played_only`` can be);
- every address opens something, and says so when it is not what was asked for;
- old links into ``/feed`` still land on the tab that has their content;
- each response renders one tab, and works without script.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

import pytest

pytest.importorskip("fastapi", reason="web extra not installed")

from fastapi.testclient import TestClient  # noqa: E402

from osu_critique import dashboard, digest, index  # noqa: E402
from osu_critique.web import sessionview  # noqa: E402
from osu_critique.web.app import create_app  # noqa: E402

from test_index import metrics, write_run  # noqa: E402
from test_mapview import score_block, shown_tabs, text  # noqa: E402
from test_web import no_lazer_scan  # noqa: E402,F401

MAP = "m" * 32
T0 = datetime(2026, 9, 15, 12, 0, 0)        # mid-month, midday: no time zone moves it


def rid(n):
    return f"{n:032d}"


def add(out, n, minutes, **over):
    """One play ``minutes`` after T0 (None: a replay without a time)."""
    over.setdefault("player", "me")
    when = None if minutes is None else (T0 + timedelta(minutes=minutes)).isoformat()
    write_run(out, metrics(tag=f"r{n:03d}", replay=rid(n), played_at=when, **over))


def counts(miss):
    c = {"300": 90 - miss, "100": 8, "50": 0, "miss": miss}
    return {"counts_recorded": c, "counts_detected": c}


RELAX = {"mod_string": "RX", "aim_mode": {"is_relax": True}}
UNTRUSTED = {"trust": {"trustworthy": False, "abs_delta_total": 9, "judged": 100}}
#: an analysis from before #22: the objects never reached are misses in it
OLD_FAIL = {"failed_play": True, **UNTRUSTED,
            "counts_recorded": {"300": 30, "100": 8, "50": 0, "miss": 2}}
#: one since: it stops where the play did, and can be trusted
NEW_FAIL = {"failed_play": True, "played_only": True, "n_objects": 40, "n_objects_map": 100,
            "counts_recorded": {"300": 30, "100": 8, "50": 0, "miss": 2},
            "counts_detected": {"300": 30, "100": 8, "50": 0, "miss": 2}}


@pytest.fixture
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "load", lambda: dashboard.normalise({"player": "me"}))
    d = tmp_path / "out"
    d.mkdir()
    (d / "stars_by_md5.json").write_text(json.dumps({MAP: {"NM": 5.1}}))
    return d


def history(out):
    """Ten plays a week earlier, 1 to 10 misses: what a session is compared with."""
    for i in range(10):
        add(out, i, -7 * 24 * 60 + i, **counts(i + 1))


def get(out, query="", status=200):
    index.sweep(out)
    r = TestClient(create_app(outdir=out, index_on_boot=False)).get(f"/feed{query}")
    assert r.status_code == status
    return r.text


def groups(html):
    return re.findall(r'data-ss-group="([^"]+)"', html)


def picked(html):
    return re.search(r'data-ss-item="([^"]+)"[^>]*?aria-current="true"', html, re.S)[1]


def pane(html, key):
    return text(html.split(f'data-ss-for="{key}"', 1)[1].split('<div class="pp-go">')[0])


def story(html):
    """The open session's panel."""
    return text(re.search(r'<section class="spane" data-session="[^"]+" aria.*?</section>',
                          html, re.S)[0])


# -------------------------------------------------------------- the list --

def test_the_newest_session_is_the_one_home_shows(out):
    history(out)
    for n, m in ((20, 0), (21, 20), (22, 49), (23, 79)):      # 30 min ends a session
        add(out, n, m)
    add(out, 30, 25, player="other")
    html = get(out)
    with index.readonly(out) as conn:
        home = dashboard.session(conn, "me")
        built = sessionview.build(conn, out, {"player": "me"})
    assert [r["run_id"] for r in home["runs"]] == [p["run_id"] for p in built["open"]["plays"]] \
        == [rid(23)]
    assert groups(html) == [rid(23), rid(20), rid(0)]
    assert picked(html) == rid(23)
    assert rid(30) not in html
    assert "2 players in the data" in text(html)


def test_a_play_or_a_session_in_the_address_is_open(out):
    history(out)
    add(out, 20, 0)
    html = get(out, f"?play={rid(4)}")
    assert picked(html) == rid(4)
    assert re.search(rf'data-ss-group="{rid(0)}"[^>]*?aria-expanded="true"', html, re.S)
    assert picked(get(out, f"?session={rid(0)}")) == rid(9)       # its newest play


@pytest.mark.parametrize("query,says", [
    ("?play=nope", "That play is not in me's list"),
    ("?session=nope", "That session is not in me's list"),
    ("?month=2026-10", None),
    ("?month=2026-08", "No session in Aug 2026"),
    ("?month=2020-01", "No session in Jan 2020 or before"),
    ("?month=nonsense", None), ("?page=99", None), ("?page=-3", None), ("?tab=nope", None),
])
def test_every_address_opens_a_session(out, query, says):
    history(out)
    add(out, 20, 0)
    add(out, 21, -90 * 24 * 60)
    html = get(out, query)
    assert picked(html)
    note = re.search(r'<p class="feed-note" role="status">(.*?)</p>', html, re.S)
    if says:
        assert says in text(note[1]).replace("&#39;", "'")
    elif query != "?month=2026-10":
        assert note is None


def test_many_sessions_are_paged_and_a_play_finds_its_page(out):
    for n in range(30):
        add(out, n, -n * 60)
    first, second = get(out), get(out, "?page=2")
    assert len(groups(first)) == len(groups(second)) == sessionview.PAGE_SESSIONS
    assert not set(groups(first)) & set(groups(second))
    assert "1–12 of 30" in text(first) and 'href="/feed?page=2"' in first
    assert groups(get(out, f"?play={rid(15)}")) == groups(second)


def test_a_very_long_session_opens_on_its_newest_plays(out):
    n = sessionview.SHOW_PLAYS + 5
    for i in range(n):
        add(out, i, i)
    html = get(out)
    assert html.count("data-ss-item=") == sessionview.SHOW_PLAYS
    assert "show the 5 older plays" in text(html) and f"{n} plays" in text(html)
    assert get(out, f"?play={rid(n - 1)}&all=1").count("data-ss-item=") == n
    old = get(out, f"?play={rid(0)}")             # one of the hidden ones
    assert picked(old) == rid(0) and old.count("data-ss-item=") == n


# ------------------------------------------------------------- the words --

def test_a_short_session_gets_no_verdict(out):
    history(out)
    for n in range(3):
        add(out, 20 + n, n, **counts(0))
    said = story(get(out))
    assert "Too few plays to say how the session went" in said
    assert "average accuracy" not in said and "usual" not in said


def test_a_session_says_how_it_went_and_what_next(out):
    history(out)
    for n in range(8):
        add(out, 20 + n, n, **counts(0))
    add(out, 28, 8, **counts(40))
    html = get(out)
    said = story(html)
    assert "You missed less than usual" in said
    assert "Hardest:" in said and "Next:" in said and "average accuracy" in said
    assert f'href="/map/{MAP}?run={rid(28)}"' in html


@pytest.mark.parametrize("over,word", [
    (RELAX, "1 with Relax or Autopilot"), (OLD_FAIL, "1 failed"), (NEW_FAIL, "1 failed"),
    (UNTRUSTED, "1 whose hit counts here differ from the game"),
])
def test_plays_that_do_not_count_are_left_out_and_named(out, over, word):
    history(out)
    for n in range(8):
        add(out, 20 + n, n, accuracy=0.9, **counts(2))
    before = story(get(out))
    add(out, 28, 8, accuracy=0.1, **over)
    said = story(get(out))
    assert f"Left out: {word}" in said
    assert "90.00%" in before and "90.00%" in said          # the average did not move
    figures = r"\d+% ?of similar plays beaten, 8 plays"
    assert re.findall(figures, before) == re.findall(figures, said) != []


@pytest.mark.parametrize("over", [OLD_FAIL, NEW_FAIL])
def test_a_failed_play_covers_what_was_played(out, over):
    history(out)
    add(out, 20, 0, **over)
    add(out, 21, 1, **counts(2))
    html = get(out, f"?play={rid(20)}")
    assert "Failed after 40 of 100 objects" in pane(html, rid(20))
    assert "differ from the game" not in pane(html, rid(20))
    assert "data-tab-in" in html and "never reached" not in text(html)


def test_a_failed_play_is_no_history_and_no_new_best(out):
    history(out)
    add(out, 20, 0, accuracy=0.99, **{k: v for k, v in NEW_FAIL.items()})
    add(out, 21, 1, accuracy=0.95, **counts(2))
    html = get(out)
    assert "new best" in pane(html, rid(21))          # 0.99 was a fail: not the best to beat
    assert "new best" not in pane(html, rid(20))
    assert "of 10 similar plays" in pane(html, rid(21))


# ------------------------------------------------------------ the states --

def test_no_plays_at_all(out):
    html = get(out)
    assert "No play has been analysed" in text(html)
    assert 'action="/feed/digest"' in html


def test_plays_without_a_time_are_counted_not_dropped(out):
    add(out, 1, None)
    assert "1 play on record" in text(get(out))
    add(out, 2, 0)
    assert "1 play without a time is in no session" in text(get(out))


def test_one_play_a_missing_map_and_a_long_title(out):
    long = "Artist - " + "endless<b>" * 60 + " [Insane]"
    add(out, 1, 0, map=long)
    html = get(out)
    assert "1 session" in text(html) and "the map file is missing" in text(html)
    assert "endless<b>" not in html
    client = TestClient(create_app(outdir=out, index_on_boot=False))
    for role in ("run", "map"):               # what the panel links to does open
        href = re.search(rf'href="([^"]+)" data-ss-role="{role}"', html)[1]
        assert client.get(href.replace("&amp;", "&")).status_code == 200


def test_an_old_sidecar_with_missing_fields_renders(out):
    doc = metrics(tag="old", replay=rid(1), played_at=T0.isoformat(), player="me")
    for key in ("n_objects_map", "counts_recorded", "counts_detected", "max_combo", "ur",
                "ur_pct_of_300_window", "accuracy", "trust", "aim_mode", "difficulty"):
        doc.pop(key)
    write_run(out, doc)
    assert picked(get(out)) == rid(1)


def test_the_games_rank_is_used_when_the_replay_carries_it(out):
    add(out, 1, 0, accuracy=0.85, score_meta=score_block("S"))
    index.sweep(out)
    with index.readonly(out) as conn:
        g = sessionview.build(conn, out, {"player": "me"})["picked"]["grade"]
    assert (g["key"], g["est"]) == ("S", False)


# ------------------------------------------------------ digests and links --

def test_waiting_replays_are_said_and_can_be_digested_from_here(out, monkeypatch):
    add(out, 1, 0)
    real = digest.pending
    monkeypatch.setattr(digest, "pending", lambda o: {**real(o), "exported": 3})
    html = get(out)
    top = html.split('id="feed-new"', 1)[1].split("</form>")[0]
    assert "3 replays exported since the last digest are not read yet" in text(top)
    assert 'action="/feed/digest"' in top and "digest now" in top
    second = text(get(out, "?tab=digests"))
    assert "3 replays waiting to be read" in second and "Every analysed play" not in second


def test_a_running_digest_disables_the_button(out, monkeypatch):
    add(out, 1, 0)
    index.sweep(out)
    client = TestClient(create_app(outdir=out, index_on_boot=False))
    seen = {}

    def slow(**_):                       # asked while the digest is at work
        seen["page"] = client.get("/feed").text
        seen["again"] = client.post("/feed/digest").status_code
        return {}

    monkeypatch.setattr(digest, "build", slow)
    assert client.post("/feed/digest", follow_redirects=False).status_code == 303
    assert "A digest is running" in seen["page"] and seen["again"] == 409
    assert re.search(r"<button[^>]*disabled", seen["page"])
    assert "A digest is running" not in client.get("/feed").text


def test_a_failed_digest_says_why_and_leads_back(out, monkeypatch):
    def broken(**_):
        raise RuntimeError("no space left")

    monkeypatch.setattr(digest, "build", broken)
    r = TestClient(create_app(outdir=out, index_on_boot=False)).post("/feed/digest")
    assert r.status_code == 500 and "no space left" in r.text and 'href="/feed"' in r.text


def test_each_response_holds_one_tab_and_links_the_other(out):
    add(out, 1, 0)
    sessions, digests = get(out), get(out, "?tab=digests")
    assert shown_tabs(sessions) == {"sessions"} and shown_tabs(digests) == {"digests"}
    assert 'data-src="/feed?tab=digests"' in sessions
    assert "data-ss-item" not in digests


@pytest.mark.parametrize("next_,where", [
    ("/", "/"), ("/feed", "/feed"), ("/feed?tab=digests", "/feed?tab=digests"),
    ("//evil.example", "/feed"),
])
def test_the_digest_form_comes_back_to_its_page(out, monkeypatch, next_, where):
    monkeypatch.setattr(digest, "build", lambda **k: {})
    r = TestClient(create_app(outdir=out, index_on_boot=False)).post(
        "/feed/digest", data={"next": next_}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].split("#")[0] == where


def test_home_links_to_the_digests_tab(out):
    add(out, 1, 0)
    index.sweep(out)
    html = TestClient(create_app(outdir=out, index_on_boot=False)).get("/").text
    for href in re.findall(r'href="(/feed[^"]*)"', html):
        assert href in ("/feed", "/feed?tab=digests")


@pytest.mark.parametrize("pct, words", [(0.4, "under 1%"), (1.2, "1%"), (99.7, "99%"), (100, "100%")])
def test_a_percentile_never_rounds_to_all_or_none(pct, words):
    assert sessionview._share(pct) == words
