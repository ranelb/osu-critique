"""The dashboard: what the home page shows, and the settings that decide it.

Two halves, both plain data:

- :data:`WIDGETS` — the catalogue. Every block on the page is one entry: it can
  be switched off, moved, and (where a window means something) given a window.
- :func:`build` — turns the index into the numbers each widget renders. No
  templating here, no FastAPI: the web layer renders, this decides.

Settings live in ``~/.config/osu-critique/dashboard.json`` (0600, next to
``config.json``), not in ``out/``: they are a preference, not analysis, and
deleting the derived output folder must not reset the page. Unknown widget ids
are ignored and missing ones take their default, so an old or hand-edited file
never blanks the dashboard.
"""
from __future__ import annotations

import json
import os
import statistics as st
from datetime import datetime, timedelta, timezone

from . import config, playqueue, recommend, timeutil
from .fsutil import write_json_atomic
from .stats import median

SETTINGS_VERSION = 1

#: Every widget, in default order. ``windows`` are the choices a widget accepts
#: (days for the calendar, weeks for the trend, rows for the recent list); an
#: empty list means the widget has no window knob.
WIDGETS = (
    {"id": "session", "label": "last session", "windows": (), "window": None},
    {"id": "goal", "label": "this week's goal", "windows": (), "window": None},
    {"id": "queue", "label": "your queue", "windows": (), "window": None},
    {"id": "recommend", "label": "play next", "windows": (), "window": None},
    {"id": "weakspots", "label": "weak spots", "windows": (), "window": None},
    {"id": "trend", "label": "accuracy per week", "windows": (13, 26), "window": 26},
)
WIDGET_IDS = tuple(w["id"] for w in WIDGETS)
_BY_ID = {w["id"]: w for w in WIDGETS}

STRETCH_CHOICES = (0.0, 0.25, 0.5, 0.75, 1.0)
CARD_CHOICES = (3, 6, 9)
#: cards shown open under "Play next"; any further picks sit in a fold
SHOWN_CARDS = 3
BUCKETS = ("new", "improver")

#: weekly goal: attempts (Relax not counted) and, of those, attempts on maps on
#: the bad side of your top weak spot. 0 switches a half off.
GOAL_PLAY_CHOICES = (0, 10, 20, 35, 50, 80)
GOAL_FOCUS_CHOICES = (0, 3, 5, 10, 20)
#: past weeks shown under the goal ("did I keep it up?")
GOAL_HISTORY_WEEKS = 4

FORM_WINDOWS = (30, 90)
#: a trend week with fewer completed plays than this is drawn faded and kept
#: out of the median line and the "best week": four plays are not a week
MIN_WEEK_PLAYS = 5


def settings_path():
    return config.CONFIG_DIR / "dashboard.json"


def defaults() -> dict:
    return {
        "schema_version": SETTINGS_VERSION,
        "player": "",                     # "" = the most-run player in the corpus
        "stretch": 0.25,
        "cards": 3,
        "buckets": list(BUCKETS),
        "goal_plays": 20,
        "goal_focus": 5,
        # song-select backdrop under "Play next": lazer makes the blur a user
        # setting (on by default), and so does this page
        "blur": True,
        "widgets": [{"id": w["id"], "on": True, "window": w["window"]}
                    for w in WIDGETS],
    }


# ---------------------------------------------------------------- settings --

def _clean_widgets(raw) -> list[dict]:
    """Known ids only, each once, in the stored order; missing ones defaulted."""
    out, seen = [], set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        wid = item.get("id")
        if wid not in _BY_ID or wid in seen:
            continue
        seen.add(wid)
        allowed = _BY_ID[wid]["windows"]
        window = item.get("window")
        if allowed and window not in allowed:
            window = _BY_ID[wid]["window"]
        out.append({"id": wid, "on": bool(item.get("on", True)),
                    "window": window if allowed else None})
    # old file / hand edit: never blanks. A widget the file predates goes in at
    # its catalogue position (after the stored widget that precedes it there),
    # not at the bottom: a new landing block must not land under everything.
    for i, w in enumerate(WIDGETS):
        if w["id"] in seen:
            continue
        at = 0
        for prev in reversed(WIDGETS[:i]):
            ids = [o["id"] for o in out]
            if prev["id"] in ids:
                at = ids.index(prev["id"]) + 1
                break
        out.insert(at, {"id": w["id"], "on": True, "window": w["window"]})
        seen.add(w["id"])
    return out


def normalise(raw) -> dict:
    """A stored dict -> the shape the rest of the code relies on."""
    base = defaults()
    if not isinstance(raw, dict):
        return base
    base["player"] = str(raw.get("player") or "").strip()
    try:
        stretch = float(raw.get("stretch", base["stretch"]))
    except (TypeError, ValueError):
        stretch = base["stretch"]
    base["stretch"] = min(STRETCH_CHOICES, key=lambda c: abs(c - stretch))
    try:
        cards = int(raw.get("cards", base["cards"]))
    except (TypeError, ValueError):
        cards = base["cards"]
    base["cards"] = cards if cards in CARD_CHOICES else base["cards"]
    picked = [b for b in (raw.get("buckets") or []) if b in BUCKETS]
    base["buckets"] = picked or list(BUCKETS)
    for key, choices in (("goal_plays", GOAL_PLAY_CHOICES),
                         ("goal_focus", GOAL_FOCUS_CHOICES)):
        try:
            value = int(raw.get(key, base[key]))
        except (TypeError, ValueError):
            value = base[key]
        base[key] = value if value in choices else base[key]
    base["blur"] = bool(raw.get("blur", base["blur"]))
    base["widgets"] = _clean_widgets(raw.get("widgets"))
    return base


def load() -> dict:
    """Read the settings file; anything unreadable means "defaults"."""
    try:
        raw = json.loads(settings_path().read_text())
    except (OSError, ValueError):
        return defaults()
    return normalise(raw)


def save(settings: dict) -> dict:
    """Write the settings atomically (0600: it holds a player name, nothing more)."""
    doc = normalise(settings)
    doc["schema_version"] = SETTINGS_VERSION
    write_json_atomic(settings_path(), doc, mode=0o600)
    return doc


def enabled(settings: dict) -> list[dict]:
    """The switched-on widgets, in order."""
    return [w for w in settings["widgets"] if w["on"]]


# ------------------------------------------------------------------- data --

def _parse(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _mean(values):
    return float(st.fmean(values)) if values else None


_median = median


def player_for(conn, settings: dict) -> str | None:
    """The pinned player, unless the corpus does not have them — then the top one."""
    pinned = settings.get("player")
    if pinned:
        row = conn.execute("SELECT 1 FROM runs WHERE player = ? LIMIT 1",
                           (pinned,)).fetchone()
        if row is not None:
            return pinned
    return recommend.default_player(conn)


def _play_rows(conn, player, since: str | None = None, limit: int | None = None):
    sql = ("SELECT run_id, beatmap_md5, map_name, played_at, accuracy, ur, pp, "
           "mod_string, mod_family, is_relax, failed FROM plays WHERE player = ? "
           "AND accuracy IS NOT NULL")
    args: list = [player]
    if since:
        sql += " AND played_at >= ?"
        args.append(since)
    sql += " ORDER BY played_at DESC"
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    return conn.execute(sql, args).fetchall()


def _normal(rows) -> list:
    """Completed non-Relax plays: the only ones an accuracy mean may mix."""
    return [r for r in rows if not r["is_relax"] and not r["failed"]]


def _urs(rows) -> list:
    """UR on the player's clock only: DT/HT UR is on the map clock and Relax UR
    is not a tap measure, so neither is mixed into a median."""
    return [r["ur"] for r in _normal(rows)
            if r["ur"] is not None and r["mod_family"] not in ("DT", "HT")]


def _cutoff(days: int) -> str:
    return timeutil.utc_cutoff(days)


def form(conn, player) -> dict:
    """Plays, accuracy and UR for the two macro windows.

    No pp: a sum of pp over every attempt means nothing (OVERHAUL R3)."""
    out = {}
    for days in FORM_WINDOWS:
        rows = _play_rows(conn, player, since=_cutoff(days))
        accs = [r["accuracy"] for r in _normal(rows)]
        urs = _urs(rows)
        out[str(days)] = {
            "days": days,
            "plays": len(rows),
            "accuracy": round(100.0 * _mean(accs), 2) if accs else None,
            "accuracy_median": round(100.0 * _median(accs), 2) if accs else None,
            "accuracy_n": len(accs),
            "ur": round(_median(urs), 1) if urs else None,
            "ur_n": len(urs),
            "maps": len({r["beatmap_md5"] for r in rows}),
        }
    return out


def hero(conn, player) -> dict | None:
    """One line: when you last played and the 90-day form behind it.

    The 30-day figures appear only when the window is not empty; a dashboard
    that opens on "0 plays, -%" after a break says nothing and hides the picks.
    """
    rows = _play_rows(conn, player)
    if not rows:
        return None
    last = rows[0]
    figures = form(conn, player)
    when = timeutil.play_local(last["played_at"])
    # local calendar days: a play at 22:01 yesterday is "1 d ago", not "today"
    days = max(0, (datetime.now().date() - when.date()).days) if when else None
    return {
        "player": player,
        "last_days": days,
        "recent": figures["30"] if figures["30"]["plays"] else None,
        "form": figures["90"],
        "last": {
            "run_id": last["run_id"],
            "beatmap_md5": last["beatmap_md5"],
            "map": last["map_name"],
            "played_at": last["played_at"],
            "accuracy": last["accuracy"],
            "mods": last["mod_string"] or "NM",
        },
    }


#: a silence longer than this ends a session (play-to-play, start times)
SESSION_GAP_MINUTES = 30
#: how far back the session walk looks; a longer session is cut, and says so
SESSION_MAX_RUNS = 200

_SESSION_COLUMNS = ("run_id, beatmap_md5, map_name, played_at, accuracy, mod_string, "
                    "mod_family, is_relax, failed, trust_ok, sr, ur_pct_of_300, "
                    "n_objects, counts_recorded_json")


def split_sessions(rows, gap_minutes: int = SESSION_GAP_MINUTES) -> list[list]:
    """``rows`` (newest play first) cut into sessions, newest first.

    The one definition of a session: a silence of ``gap_minutes`` or more
    between two plays ends it. A play whose time cannot be read is on its own.
    """
    out: list[list] = []
    newer = None
    for row in rows:
        when = timeutil.play_utc(row["played_at"])
        if (out and newer is not None and when is not None
                and (newer - when).total_seconds() < gap_minutes * 60):
            out[-1].append(row)
        else:
            out.append([row])
        newer = when
    return out


def session_view(picked, base, player, gap_minutes: int = SESSION_GAP_MINUTES,
                 cut: bool = False) -> dict:
    """One session's plays (newest first) and how they rank against their bands.

    Relax, failed and untrusted runs are listed, never scored."""
    runs, scored, compared = [], [], []
    for row in picked:
        scorable = bool(row["trust_ok"]) and not row["is_relax"] and not row["failed"]
        cmp = base.compare(row) if scorable else None
        if scorable:
            scored.append(row)
            compared.append(cmp)
        why = None
        if not scorable:
            why = ("relax" if row["is_relax"] else "failed" if row["failed"]
                   else "counts differ")
        runs.append({
            "run_id": row["run_id"], "beatmap_md5": row["beatmap_md5"],
            "map": row["map_name"], "played_at": row["played_at"],
            "when": timeutil.play_label(row["played_at"]),
            "accuracy": row["accuracy"], "mods": row["mod_string"] or "NM",
            "sr": row["sr"], "unscored": why,
            "timing": _cell(cmp, "timing"), "miss": _cell(cmp, "miss"),
        })
    first, last = picked[-1]["played_at"], picked[0]["played_at"]
    start, end = timeutil.play_utc(first), timeutil.play_utc(last)
    minutes = round((end - start).total_seconds() / 60) if start and end else None
    return {
        "player": player, "gap_minutes": gap_minutes, "cut": cut,
        "start": timeutil.play_label(first), "end": timeutil.play_label(last),
        "minutes": minutes, "n_runs": len(runs), "n_scored": len(scored),
        "maps": len({r["beatmap_md5"] for r in picked}),
        "runs": runs, "summary": base.session(scored, compared),
    }


def session(conn, player, gap_minutes: int = SESSION_GAP_MINUTES) -> dict | None:
    """The player's most recent session, each run against its own band.

    A session is the newest play and every earlier one reachable with gaps
    under ``gap_minutes`` (:func:`split_sessions`, shared with ``/feed``). Each
    run is ranked against the player's *earlier* runs in the same mod family
    and star band (:class:`metrics.baseline.Baseline`), so an evening of easy
    maps is not "a great session". Read-only: built from the index.
    """
    from .metrics import baseline

    rows = conn.execute(
        f"SELECT {_SESSION_COLUMNS} FROM plays WHERE player = ? "
        "AND played_at IS NOT NULL ORDER BY played_at DESC, run_id DESC LIMIT ?",
        (player, SESSION_MAX_RUNS + 1)).fetchall()
    if not rows:
        return None
    picked = split_sessions(rows, gap_minutes)[0]
    return session_view(picked[:SESSION_MAX_RUNS], baseline.load(conn, player), player,
                        gap_minutes, cut=len(picked) > SESSION_MAX_RUNS)


def _cell(cmp, name):
    """One run's figure for one scalar: a percentile, "too few", or nothing."""
    if cmp is None:
        return None
    block = cmp[name]
    if block["value"] is None:
        return None
    if not block["enough"]:
        return {"pct": None, "n": block["n"], "tone": None}
    pct, residual = block["better_than_pct"], block["residual"]
    # a tie beats nobody: a play as good as the band's median is not a bad one
    tone = "pos" if pct >= 50 else ("neg" if residual > 0 else None)
    return {"pct": pct, "n": block["n"], "residual": residual, "tone": tone}


def trend(conn, player, weeks: int) -> dict:
    """Mean accuracy per calendar week (Mon-start) and the median UR of that week."""
    cutoff = _cutoff(weeks * 7 + 7)
    buckets: dict[str, list] = {}
    for row in _play_rows(conn, player, since=cutoff):
        when = timeutil.play_local(row["played_at"])   # local Monday weeks
        if when is None:
            continue
        start = (when - timedelta(days=when.weekday())).date().isoformat()
        buckets.setdefault(start, []).append(row)
    points = []
    for start in sorted(buckets):
        rows = buckets[start]
        accs = [r["accuracy"] for r in _normal(rows)]
        urs = _urs(rows)
        points.append({
            "week": start,
            "plays": len(rows),
            "n": len(accs),
            "thin": len(accs) < MIN_WEEK_PLAYS,
            "accuracy": round(100.0 * _mean(accs), 2) if accs else None,
            "ur": round(_median(urs), 1) if urs else None,
            "ur_n": len(urs),
        })
    points = points[-weeks:]
    # precompute the plot: a template should not be doing arithmetic on axes
    accs = [p["accuracy"] for p in points if p["accuracy"] is not None]
    lo, hi = (min(accs), max(accs)) if accs else (0.0, 1.0)
    span = max(hi - lo, 2.0)                       # a flat week is not a dramatic one
    solid = [p for p in points if p["accuracy"] is not None and not p["thin"]]
    median = round(_median([p["accuracy"] for p in solid]), 2) if solid else None
    n = len(points)
    for i, pnt in enumerate(points):
        pnt["x"] = round(100.0 * i / (n - 1), 2) if n > 1 else 50.0
        acc = pnt["accuracy"] if pnt["accuracy"] is not None else lo
        pnt["y"] = round(100.0 * (hi - acc) / span, 2)
        # the colour of a dot is the verdict: at or above your own median or not
        pnt["under"] = (median is not None and pnt["accuracy"] is not None
                        and not pnt["thin"] and pnt["accuracy"] < median)
    return {"weeks": weeks, "points": points, "lo": round(lo, 1), "hi": round(hi, 1),
            "median": median, "plays": sum(p["plays"] for p in points),
            "min_week": MIN_WEEK_PLAYS,
            "best": max(solid, key=lambda p: p["accuracy"]) if solid else None}


def library_state(conn) -> dict:
    """Whether the map library was ever scanned — the recommender's fuel."""
    from . import library

    summary = library.summary(conn)
    if summary is None:
        return {"scanned": False, "maps": 0, "age_days": None}
    when = _parse(summary.get("scanned_at"))
    age = (datetime.now() - when).total_seconds() / 86400.0 if when else None
    return {"scanned": True, "maps": summary.get("maps", 0),
            "age_days": round(age, 1) if age is not None else None,
            "scanned_at": summary.get("scanned_at"),
            "no_sr": summary.get("no_sr", 0)}


#: the group heading per bucket; the reason (the weakness a pick trains) follows
BUCKET_HEADINGS = {"new": "New", "improver": "Replay and clear"}


def pick_groups(recommendations: list, pick: str | None = None) -> dict:
    """The "Play next" carousel: the selected pick, and the picks grouped by reason.

    A reason is the bucket plus the weakness the pick trains (its evidence
    label), so "New · long stream runs" and "Replay and clear · long stream
    runs" are two groups. Groups keep the recommender's order (the first pick
    of each decides where its group sits), picks keep their order inside a
    group. ``pick`` is a beatmap md5 from the query string; anything that is
    not one of the picks selects the first. ``index`` and ``next`` follow the
    list as it is drawn, group by group, not the recommender's rank: grouping
    can pull a later pick up, and "pick 3 of 3" on the second row reads as a
    bug. ``next`` wraps and is what "reroll" moves to: the recommender is
    deterministic, so a reroll walks the list instead of rolling dice.

    Every pick is rendered (the page toggles between them in place, see
    ``initSongSelect`` in ``app.js``), so each item carries its own ``next``
    and its index in the list as well.
    """
    recs = list(recommendations or [])
    if not recs:
        return {"selected": None, "index": None, "next": None, "groups": []}
    md5s = [c.get("beatmap_md5") for c in recs]
    at = md5s.index(pick) if pick in md5s else 0
    groups: list[dict] = []
    by_key: dict = {}
    for c in recs:
        evidence = c.get("evidence") or {}
        reason = evidence.get("label") if isinstance(evidence, dict) else None
        key = (c.get("bucket"), reason)
        if key not in by_key:
            by_key[key] = {
                "bucket": c.get("bucket"),
                "heading": BUCKET_HEADINGS.get(c.get("bucket"), "Pick"),
                "reason": reason or "near your level",
                "picks": [],
                "open": False,
            }
            groups.append(by_key[key])
        by_key[key]["picks"].append({"selected": c is recs[at], "card": c})
    shown = [(g, it) for g in groups for it in g["picks"]]
    selected = None
    for i, (group, it) in enumerate(shown):
        after = shown[(i + 1) % len(shown)][1]["card"]
        it["index"] = i
        it["next"] = after.get("beatmap_md5") if len(shown) > 1 else None
        if it["selected"]:
            selected = it
            group["open"] = True
    return {"selected": selected["card"], "index": selected["index"],
            "next": selected["next"], "groups": groups}


def build(conn, outdir, settings: dict, slop: str | None = None,
          pick: str | None = None) -> dict:
    """The whole page context: resolved settings, player, and per-widget data."""
    player = player_for(conn, settings)
    library = library_state(conn)
    if player is None:
        return {"player": None, "widgets": enabled(settings), "data": {},
                "library": library}
    on = {w["id"] for w in enabled(settings)}
    windows = {w["id"]: w["window"] for w in settings["widgets"]}
    data: dict = {"hero": hero(conn, player)}
    # digest health and the "not analysed yet" count are read on every load:
    # a failing ingest is the headline, whichever widgets are switched on
    from . import digest

    data["pending"] = digest.pending(outdir)
    if "session" in on:
        data["session"] = session(conn, player)
    if "trend" in on:
        data["trend"] = trend(conn, player, windows.get("trend") or 26)
    # the recommend cards say "queued" too, so the queue is read for either
    if on & {"queue", "recommend"}:
        data["queue"] = playqueue.view(outdir, conn, player)
    # the recommender produces the profile and the cards in one pass; only pay
    # for it when a widget actually shows either half of it
    if on & {"weakspots", "recommend", "goal"}:
        result = cached_recommend(
            outdir, conn, player=player, limit=settings["cards"],
            stretch=settings["stretch"], buckets=settings["buckets"],
            slop=slop, trends=bool(on & {"weakspots", "goal"}))
        data["skills"] = result.get("skills") or {}
        if data["skills"].get("trends"):
            data["skills"]["trend_plots"] = trend_plots(data["skills"]["trends"])
        data["recommend"] = result
        data["picks"] = pick_groups(result.get("recommendations"), pick)
    if "goal" in on:
        data["goal"] = weekly_goal(conn, player, settings, data.get("skills") or {})
    return {"player": player, "widgets": enabled(settings), "data": data,
            "library": library, "settings": settings,
            "shown_cards": SHOWN_CARDS}


# ---------------------------------------------------------- weekly goal --

def week_starts(now_local: datetime | None = None,
                weeks: int = GOAL_HISTORY_WEEKS + 1) -> list[datetime]:
    """Local Mondays 00:00, this week first, as naive local datetimes.

    Built from naive local dates and converted one by one, so a week that
    crosses a DST change still starts at local midnight.
    """
    now_local = now_local or datetime.now()
    monday = datetime(now_local.year, now_local.month, now_local.day) \
        - timedelta(days=now_local.weekday())
    return [monday - timedelta(days=7 * k) for k in range(weeks)]


def _to_utc(local_naive: datetime) -> str:
    """A naive local time as the naive-UTC iso string ``played_at`` uses."""
    return (local_naive.astimezone(timezone.utc).replace(tzinfo=None)
            .isoformat(timespec="seconds"))


def _bad_side_md5s(conn, md5s, weakness) -> set:
    """Which of ``md5s`` sit on the bad side of ``weakness``'s split.

    Same rule as :func:`recommend.weakness_trends`: above the split is bad when
    ``bad_side`` is "high". A map the library has no features for counts as
    neither side.
    """
    if not weakness or not md5s or weakness.get("split") is None:
        return set()
    high_bad = weakness.get("bad_side") == "high"
    out = set()
    md5s = sorted(md5s)
    for i in range(0, len(md5s), 500):
        chunk = md5s[i:i + 500]
        rows = conn.execute(
            recommend.LIBRARY_SQL + " AND beatmap_md5 IN (%s)" % ",".join("?" * len(chunk)),
            chunk).fetchall()
        for row in rows:
            v = recommend._dimension_values(dict(row)).get(weakness["key"])
            if v is not None and (v > weakness["split"]) == high_bad:
                out.add(row["beatmap_md5"])
    return out


def weekly_goal(conn, player, settings: dict, skills: dict,
                now_local: datetime | None = None) -> dict:
    """This week against the goal, and whether the last few weeks met theirs.

    Weeks run Monday to Sunday in local time. An attempt is any play without
    Relax (fails count: you sat down and played). A focus attempt is one on a
    map on the bad side of your top weak spot. Past weeks are judged against
    today's goal, so changing it in settings rewrites the history row: it is a
    mirror, not a ledger.
    """
    goal_plays = int(settings.get("goal_plays") or 0)
    goal_focus = int(settings.get("goal_focus") or 0)
    weakness = ((skills or {}).get("weaknesses") or [None])[0]
    starts = week_starts(now_local)
    bounds = [_to_utc(s) for s in starts]
    rows = conn.execute(
        "SELECT beatmap_md5, played_at, failed FROM plays "
        "WHERE player = ? AND played_at >= ? AND NOT is_relax ORDER BY played_at",
        (player, bounds[-1])).fetchall()
    bad = _bad_side_md5s(conn, {r["beatmap_md5"] for r in rows}, weakness)
    weeks = []
    for k, start in enumerate(starts):
        lo = bounds[k]
        hi = bounds[k - 1] if k else None
        mine = [r for r in rows if r["played_at"] >= lo and (hi is None or r["played_at"] < hi)]
        attempts = len(mine)
        focus = sum(1 for r in mine if r["beatmap_md5"] in bad)
        plays_ok = goal_plays == 0 or attempts >= goal_plays
        focus_ok = goal_focus == 0 or weakness is None or focus >= goal_focus
        days = {timeutil.play_local(r["played_at"]).date() for r in mine
                if timeutil.play_local(r["played_at"]) is not None}
        weeks.append({"start": start.date().isoformat(),
                      "label": start.strftime("%d %b"),
                      "attempts": attempts, "focus": focus,
                      "completed": sum(1 for r in mine if not r["failed"]),
                      "days": len(days), "met": plays_ok and focus_ok})
    this = weeks[0]
    today = (now_local or datetime.now()).date()
    trend_row = None
    if weakness:
        trend_row = next((t for t in (skills.get("trends") or [])
                          if t.get("key") == weakness["key"]), None)
    return {
        "goal_plays": goal_plays, "goal_focus": goal_focus,
        "off": goal_plays == 0 and goal_focus == 0,
        **{k: this[k] for k in ("attempts", "focus", "completed", "days", "met")},
        "days_left": 6 - today.weekday(),
        "weakness": ({"key": weakness["key"], "label": weakness.get("label"),
                      "bad_side": weakness.get("bad_side"),
                      "verdict": (trend_row or {}).get("verdict")}
                     if weakness else None),
        "history": weeks[1:],
    }


# ------------------------------------------------------- the build cache --

#: ``key -> result``; a handful of entries (settings or the slop filter vary)
_BUILD_CACHE: dict = {}
_BUILD_CACHE_SIZE = 4


def _stamp(path) -> tuple | None:
    try:
        st_ = os.stat(path)
    except OSError:
        return None
    return st_.st_mtime_ns, st_.st_size


def _build_key(outdir, kwargs: dict) -> tuple:
    """Everything ``recommend.build`` reads, as one hashable value.

    The index (its WAL too: a CLI write may not touch the main file yet), the
    blacklist and the aimslop model are files, so their mtime+size stand in for
    their content. The windows ("last 90 days") move with the clock, so the
    UTC hour is part of the key: a cached build is at most an hour behind it.
    """
    from . import aimslop, blacklist, index

    db = index.db_path(outdir)
    files = (db, db.with_name(db.name + "-wal"), blacklist.path(outdir),
             aimslop.model_path(outdir))
    hour = timeutil.utc_now().strftime("%Y-%m-%dT%H")
    return (str(outdir), tuple(_stamp(f) for f in files), hour,
            json.dumps(kwargs, sort_keys=True, default=str))


def cached_recommend(outdir, conn, **kwargs) -> dict:
    """``recommend.build`` once per change of its inputs, not once per GET.

    The build costs ~0.7 s on a real library and ``/`` is reloaded constantly
    (every launch used to redirect back to it). A hit skips the shown-log too:
    the picks are the ones already logged. The caller gets a copy, since the
    page adds geometry to it.
    """
    import copy

    key = _build_key(outdir, kwargs)
    hit = _BUILD_CACHE.get(key)
    if hit is None:
        hit = recommend.build(outdir, conn=conn, log_shown=True, **kwargs)
        if len(_BUILD_CACHE) >= _BUILD_CACHE_SIZE:
            _BUILD_CACHE.pop(next(iter(_BUILD_CACHE)))
        _BUILD_CACHE[key] = hit
    return copy.deepcopy(hit)


#: the weak-spot sparkline's box (SVG user units); the page draws it as given
TREND_W, TREND_H, TREND_PAD = 240, 64, 6


def trend_plots(trends: list) -> dict:
    """``{key: geometry}`` for the weak-spot trend sparklines.

    One shared y scale for every weak spot (symmetric around zero, the line
    where the halves miss alike), so two sparklines can be compared by eye.
    Weeks with no number are gaps, not zeros.
    """
    reach = max([abs(w["gap_pp"]) + w["ci_pp"] for t in trends for w in t["weeks"]
                 if w["gap_pp"] is not None] or [1.0])
    reach = max(reach, 1.0)
    mid = TREND_H / 2
    scale = (mid - TREND_PAD) / reach

    def y(v):
        return round(mid - v * scale, 1)

    plots = {}
    for t in trends:
        n = len(t["weeks"])
        step = (TREND_W - 2 * TREND_PAD) / max(1, n - 1)
        points = []
        for i, w in enumerate(t["weeks"]):
            if w["gap_pp"] is None:
                continue
            points.append({"x": round(TREND_PAD + i * step, 1), "y": y(w["gap_pp"]),
                           "lo": y(w["gap_pp"] - w["ci_pp"]),
                           "hi": y(w["gap_pp"] + w["ci_pp"]), **w})
        recent_x = round(TREND_PAD + (n - t["recent_weeks"]) * step - step / 2, 1)
        plots[t["key"]] = {"w": TREND_W, "h": TREND_H, "zero": y(0.0),
                           "points": points, "recent_x": recent_x,
                           "line": " ".join(f"{p['x']},{p['y']}" for p in points),
                           "reach": round(reach, 1)}
    return plots


def toc(page: dict) -> list[dict]:
    """Rail entries: one per enabled widget, with a count where it has one."""
    data = page.get("data") or {}
    out = []
    for widget in page.get("widgets") or []:
        wid = widget["id"]
        count = None
        if wid == "queue":
            count = len((data.get("queue") or {}).get("items") or []) or None
        elif wid == "recommend":
            count = min(SHOWN_CARDS,
                        len((data.get("recommend") or {}).get("recommendations") or []))
        out.append({"id": f"w-{wid}", "label": _BY_ID[wid]["label"], "count": count})
    return out
