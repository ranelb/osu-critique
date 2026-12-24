"""What the sessions page (``/feed``) shows: the player's plays cut into sessions.

The rule and the comparison are ``dashboard.split_sessions`` and
``dashboard.session_view``, the same code as the home page's last session.
This module only pages them, words them and adds what a play panel draws.
Fewer than ``baseline.MIN_SESSION`` scored plays are shown without a verdict.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from .. import dashboard, index, timeutil
from ..metrics import baseline
from . import data, mapview, runview

TABS = ("sessions", "digests")
#: a page ends after this many sessions, or once it holds this many plays
PAGE_SESSIONS, PAGE_PLAYS = 12, 40
#: a session longer than this opens on its newest plays, the rest one link away
SHOW_PLAYS = 60
#: a session's median percentile this far from the middle is worth a verdict,
#: a single play's this far out is worth naming
SIDE_PCT, FAR_PCT = (40, 60), (10, 90)
#: runs an "ask" link carries at most (they travel in the address)
ASK_RUNS = 50

_COLUMNS = dashboard._SESSION_COLUMNS + ", ur, pp, max_combo, json_path, n_objects_map"


@dataclass
class Corpus:
    """One player's sessions, kept while the index does not change."""
    player: str | None = None
    n_players: int = 0
    undated: int = 0
    sessions: list = field(default_factory=list)   # newest first, plays newest first
    base: object = None
    at: dict = field(default_factory=dict)         # run id -> session number
    best: set = field(default_factory=set)         # run ids that beat every earlier play
    pages: list = field(default_factory=list)      # [(first, last + 1)]
    months: list = field(default_factory=list)     # [(YYYY-MM, sessions)], newest first
    built: dict = field(default_factory=dict)      # (session number, plays shown) -> view


_CACHE: dict = {}
_CACHE_SIZE = 4
_META: dict = {}            # json path -> (stamp, the replay's score block)
_META_SIZE = 4000


def _pages(sessions) -> list[tuple[int, int]]:
    pages, start, plays = [], 0, 0
    for i, one in enumerate(sessions):
        n = min(len(one), SHOW_PLAYS)
        if i > start and (i - start >= PAGE_SESSIONS or plays + n > PAGE_PLAYS):
            pages.append((start, i))
            start, plays = i, 0
        plays += n
    if sessions:
        pages.append((start, len(sessions)))
    return pages


def _new_bests(rows) -> set:
    """Runs with a higher accuracy than every earlier completed play of the same
    map with the same mods. A first play is not a new best."""
    top: dict = {}
    out = set()
    for r in reversed(rows):
        if r["failed"] or r["accuracy"] is None or not r["beatmap_md5"]:
            continue
        key = (r["beatmap_md5"], r["mod_string"] or "NM")
        if key in top and r["accuracy"] > top[key] and r["trust_ok"] and not r["is_relax"]:
            out.add(r["run_id"])
        top[key] = max(top.get(key, 0.0), r["accuracy"])
    return out


def month_name(month: str) -> str:
    """``2026-09`` as ``Sep 2026``."""
    return datetime.strptime(month, "%Y-%m").strftime("%b %Y")


def _month(row) -> str:
    when = timeutil.play_local(row["played_at"])
    return when.strftime("%Y-%m") if when else ""


def corpus(conn, outdir, settings: dict) -> Corpus:
    """Everything that depends only on the index and the chosen player."""
    db = index.db_path(outdir)
    key = (str(db), dashboard._stamp(db),
           dashboard._stamp(db.with_name(db.name + "-wal")), settings.get("player"))
    hit = _CACHE.get(key)
    if hit is not None:
        return hit
    player = dashboard.player_for(conn, settings)
    c = Corpus(player=player)
    c.n_players = conn.execute("SELECT COUNT(DISTINCT player) FROM runs "
                               "WHERE player IS NOT NULL").fetchone()[0]
    if player is not None:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM plays WHERE player = ? AND played_at IS NOT NULL "
            "ORDER BY played_at DESC, run_id DESC", (player,)).fetchall()
        c.undated = conn.execute("SELECT COUNT(*) FROM plays WHERE player = ? "
                                 "AND played_at IS NULL", (player,)).fetchone()[0]
        c.sessions = dashboard.split_sessions(rows)
        c.base = baseline.load(conn, player)
        c.at = {r["run_id"]: i for i, one in enumerate(c.sessions) for r in one}
        c.best = _new_bests(rows)
        c.pages = _pages(c.sessions)
        c.months = list(Counter(m for m in (_month(one[0]) for one in c.sessions) if m).items())
    if len(_CACHE) >= _CACHE_SIZE:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = c
    return c


def _score_block(path) -> dict:
    """The part of a metrics file the rank needs, parsed once per file."""
    stamp = dashboard._stamp(path) if path else None
    if stamp is None:
        return {}
    hit = _META.get(path)
    if hit is None or hit[0] != stamp:
        if len(_META) >= _META_SIZE:
            _META.clear()
        hit = _META[path] = (stamp, (data._metrics_at(path) or {}).get("score_meta") or {})
    return {"score_meta": hit[1]}


def _beatmaps(conn, md5s) -> dict:
    md5s = [m for m in set(md5s) if m]
    marks = ",".join("?" * len(md5s))
    return {r["beatmap_md5"]: r for r in conn.execute(
        "SELECT beatmap_md5, beatmap_id, set_id, title, title_unicode, artist, artist_unicode, "
        f"version FROM beatmaps WHERE beatmap_md5 IN ({marks})", md5s)} if md5s else {}


# ------------------------------------------------------------------- words --

def _s(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _when(session: dict, plays) -> dict:
    first, last = (timeutil.play_local(p["played_at"]) for p in (plays[-1], plays[0]))
    if first is None or last is None:
        return {"day": "unknown date", "hours": ""}
    hours = first.strftime("%H:%M")
    if last.strftime("%H:%M") != hours:
        hours += last.strftime("–%H:%M")
    return {"day": f"{first:%a} {first.day} {first:%b %Y}", "hours": hours}


def left_out(runs) -> str | None:
    """Which plays the comparison and the average leave out, in words."""
    n = Counter(r["unscored"] for r in runs if r["unscored"])
    if not n:
        return None
    bits = []
    if n["relax"]:
        bits.append(f"{n['relax']} with Relax or Autopilot")
    if n["failed"]:
        bits.append(f"{n['failed']} failed")
    if n["counts differ"]:
        bits.append(f"{n['counts differ']} whose hit counts here differ from the game's")
    return "Left out: " + ", ".join(bits) + "."


def _verdict(block: dict, better: str, worse: str, same: str) -> str | None:
    if not block["enough"]:
        return None
    lo, hi = SIDE_PCT
    if block["pct"] >= hi and block["residual"] < 0:
        return better
    if block["pct"] <= lo and block["residual"] > 0:
        return worse
    return same


def _share(pct: float) -> str:
    """A percentile in words that never round up to all or down to none."""
    if 0 < pct < 1:
        return "under 1%"
    return f"{100 if pct == 100 else min(99, round(pct))}%"


def story(s: dict) -> dict:
    """How it went, what stood out, what to do next. Little for a short session."""
    summary, need = s["summary"], baseline.MIN_SESSION
    if s["n_scored"] < need:
        return {"lead": None, "notes": [], "next": None,
                "thin": f"Too few plays to say how the session went: that takes {need}"
                        + (" that count." if s["n_runs"] >= need else ".")}
    miss = _verdict(summary["miss"], "You missed less than usual",
                    "You missed more than usual", "You missed about as much as usual")
    timing = _verdict(summary["timing"], "your timing was steadier than usual",
                      "your timing was less steady than usual", "your timing was about as steady as usual")
    if miss is None and timing is None:
        return {"lead": None, "notes": [], "next": None,
                "thin": "Too few of these plays have earlier ones to compare with: same mods, "
                        f"similar star rating, at least {baseline.MIN_BAND} of them."}
    lead = f"{miss}, and {timing}." if miss and timing else f"{miss or timing[0].upper() + timing[1:]}."
    ranked = [r for r in s["runs"] if r["miss"] and r["miss"]["pct"] is not None]
    lo, hi = FAR_PCT
    good = max((r for r in ranked if r["miss"]["pct"] >= hi and r["miss"]["residual"] < 0),
               key=lambda r: r["miss"]["pct"], default=None)
    bad = min((r for r in ranked if r["miss"]["pct"] <= lo and r["miss"]["residual"] > 0),
              key=lambda r: r["miss"]["pct"], default=None)
    notes = []
    if good:
        notes.append({"run": good, "label": "Cleanest", "tone": "pos",
                      "text": f"fewer misses than {_share(good['miss']['pct'])} of "
                              f"{good['miss']['n']} similar plays"})
    if bad:
        notes.append({"run": bad, "label": "Hardest", "tone": "neg",
                      "text": "more misses than usual; "
                              + (f"only {_share(bad['miss']['pct'])}" if bad["miss"]["pct"] else "none")
                              + f" of {bad['miss']['n']} similar plays had more"})
    return {"lead": lead, "thin": None, "notes": notes, "next": bad}


# ------------------------------------------------------------------- plays --

def _play(row, run: dict, bm, no: int, total: int, best: set) -> dict:
    p = {**dict(row), **run, "no": no, "of": total, "new_best": row["run_id"] in best}
    p["counts"] = mapview._counts(p)
    p["miss_count"] = p["counts"]["miss"]
    name = row["map_name"] or "unknown map"
    known = bm is not None and bm["title"]
    p["title"] = (bm["title_unicode"] or bm["title"]) if known else name
    p["artist"] = (bm["artist_unicode"] or bm["artist"]) if known else None
    p["version"] = bm["version"] if known else None
    p["known"] = bm is not None         # there is a map page, if only a bare one
    p["no_file"] = not known
    p["in_osu"] = bool(bm is not None and (bm["beatmap_id"] or bm["set_id"]))
    p["clock"] = run["when"][-5:]
    p["mod_pills"] = [{"name": m, "kind": mapview.MOD_KIND.get(m, "none")}
                      for m in mapview.mod_list(row["mod_string"])]
    shaped = {**p, "miss": p["miss_count"]}
    p["grade"] = mapview.grade(shaped, _score_block(row["json_path"]))
    # what the results panel shows (result_rings/result_stats want the plain count)
    p["shown"] = {**shaped, "grade": p["grade"]}
    p["roll"] = json.dumps({**json.loads(runview.roll(p["shown"], None)), "no": p["title"]})
    seen = sum(v for v in p["counts"].values() if isinstance(v, int))
    p["reached"] = seen if row["failed"] and seen else None
    p["n_map"] = row["n_objects_map"] or row["n_objects"]
    # sheared bars: accuracy from 60 % up, the same scale as the home page
    p["h"] = max(4, min(100, round(((row["accuracy"] or 0) - 0.6) * 250)))
    return p


def _shown(plays, play: str | None, show_all: bool) -> int:
    """How many of a session's newest plays are drawn; all, if the picked one is older."""
    if show_all or any(p["run_id"] == play for p in plays[SHOW_PLAYS:]):
        return len(plays)
    return min(len(plays), SHOW_PLAYS)


def _session(c: Corpus, i: int, shown: int) -> dict:
    plays = c.sessions[i]
    s = dashboard.session_view(plays, c.base, c.player)
    s["id"] = plays[-1]["run_id"]        # the oldest play: a growing session keeps it
    s.update(_when(s, plays))
    s["rows"], s["hidden"] = plays[:shown], len(plays) - shown
    s["story"] = story(s)
    s["left_out"] = left_out(s["runs"])
    accs = [r["accuracy"] for r in s["runs"] if not r["unscored"] and r["accuracy"] is not None]
    s["accuracy"] = sum(accs) / len(accs) if len(accs) >= baseline.MIN_SESSION else None
    s["accuracy_n"] = len(accs)
    s["n_best"] = sum(1 for r in plays if r["run_id"] in c.best)
    s["ask"] = "&".join(f"runs={p['run_id']}" for p in plays) if len(plays) <= ASK_RUNS else None
    return s


def _find(c: Corpus, play, session, page, month) -> tuple[int, str | None, str | None]:
    """``(session number, play, note)`` for an address. What it names and the
    data does not have opens the newest session, and the note says so."""
    if play in c.at:
        return c.at[play], play, None
    if session in c.at:
        return c.at[session], None, None
    if play or session:
        return 0, None, (f"That {'play' if play else 'session'} is not in {c.player}'s list. "
                         "This is the newest session.")
    if month:
        # the newest session of that month, or the first one before it
        for i, one in enumerate(c.sessions):
            have = _month(one[0])
            if have and have <= month:
                return i, None, (None if have == month else
                                 f"No session in {month_name(month)}. This is the last one before it.")
        return len(c.sessions) - 1, None, (f"No session in {month_name(month)} or before. "
                                           "This is the oldest one.")
    return c.pages[max(1, min(page, len(c.pages))) - 1][0], None, None


def build(conn, outdir, settings: dict, play: str | None = None, session: str | None = None,
          page: int = 1, month: str | None = None, show_all: bool = False) -> dict:
    """One page of sessions with one play picked; ``sessions`` is empty without plays."""
    c = corpus(conn, outdir, settings) if conn is not None else Corpus()
    out = {"player": c.player, "n_players": c.n_players, "undated": c.undated, "months": c.months,
           "total": len(c.sessions), "sessions": [], "picked": None, "show_all": show_all,
           "gap_minutes": dashboard.SESSION_GAP_MINUTES,
           "min_session": baseline.MIN_SESSION, "min_band": baseline.MIN_BAND,
           "note": None}
    if not c.sessions:
        return out
    try:
        month = month and datetime.strptime(month, "%Y-%m").strftime("%Y-%m")
    except ValueError:
        month = None
    at, play, out["note"] = _find(c, play, session, page, month)
    number = next(n for n, (a, b) in enumerate(c.pages) if a <= at < b)
    first, last = c.pages[number]
    keys = [(i, _shown(c.sessions[i], play, show_all)) for i in range(first, last)]
    fresh = {key: _session(c, *key) for key in keys if key not in c.built}
    maps = _beatmaps(conn, [r["beatmap_md5"] for s in fresh.values() for r in s["rows"]])
    for key, s in fresh.items():
        s["plays"] = [_play(row, run, maps.get(row["beatmap_md5"]), s["n_runs"] - n,
                            s["n_runs"], c.best)
                      for n, (row, run) in enumerate(zip(s["rows"], s["runs"]))]
        c.built[key] = s        # read-only from here on: the next request shares it
    sessions = [c.built[key] for key in keys]
    here = sessions[at - first]
    out.update(sessions=sessions, open=here,
               picked=next((p for p in here["plays"] if p["run_id"] == play), here["plays"][0]),
               first=first + 1, last=last, page=number + 1, pages=len(c.pages),
               month=_month(here["rows"][0]))
    return out
