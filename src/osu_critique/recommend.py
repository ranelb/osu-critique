"""Map recommendations: what to play next, and the evidence for saying so.

Three inputs, one deterministic answer:

- **the runs** in the index (accuracy, misses, when you played what) — the
  evidence of what you actually do;
- **``library_beatmaps``** (``osu-critique library scan``) — what every installed
  map is made of, played or not;
- **``out/blacklist.json``** — the maps you never want suggested again.

Weaknesses are read off **map material**, not off per-object buckets. That is a
deliberate unit change: the per-object view (``metrics/profile``) describes one
play's objects, while a recommendation has to filter the *library*, and the only
features a never-played map has are the map-side ones. So the axis is the same
on both sides of the comparison, and no "family -> feature" translation can
drift.

A weakness is a dimension where the worse half of your plays loses at least
:data:`WEAKNESS_RATIO` times the accuracy of the better half *and* at least
:data:`WEAKNESS_GAP_PP` percentage points, with :data:`MIN_SIDE` runs per side.
The halves are a median split of your own corpus, so the thresholds calibrate
to you; the split itself is quoted in the output, never hidden.

Buckets, mutually exclusive:

``new``
    never played by this player.
``improver``
    played, at least two attempts, the latest attempt below the median of your
    runs in the same 0.25-star band (or failed), and a map you can clear. If your
    best here already reaches that median the latest is a dip and the map
    qualifies. If it does not, the best must be within :data:`CLEARABLE_GAP_PP` of
    the median, not stalled (no new best in the last three of six or more
    attempts) and not sliding (past three attempts the latest is no worse than the
    one before). A pick is a map to replay and clear, not an exposure test.
    The card carries the proof: your best here, that band median, the last attempt.

There is no ``maintain`` bucket: "good here, not played for a while" was meant to
catch decay, and held-out runs show none (see docs/recommend.md).

Everything is deterministic: no model, no timestamps in the output, ties broken
by md5. ``recommend --json`` is the testable surface.
"""
from __future__ import annotations

import bisect
import json
import math
import re
import statistics as st
from datetime import datetime, timedelta

from . import aimslop, blacklist, index, library

#: candidate gates (see docs/recommend.md)
MIN_LENGTH_MS = 60_000
MAX_LENGTH_MS = 270_000
MIN_OBJECTS = 120
#: a map must be ranked/approved/loved (a replayable leaderboard map); packs
#: and unknown-status maps are never offered
#: improver: a map you can clear. ``PLATEAU_ATTEMPTS`` attempts without a new best
#: in the last ``PLATEAU_RECENT`` is a plateau, not an opportunity; a best more
#: than ``CLEARABLE_GAP_PP`` below the band median is out of clear range
PLATEAU_ATTEMPTS = 6
PLATEAU_RECENT = 3
CLEARABLE_GAP_PP = 15.0
#: more attempts than this and the last one must not be a step down
FRESH_ATTEMPTS = 3
#: a pack by name: "Various Artists" anything, or these words in the title
PACK_RE = re.compile(r"\b(pack|training|aimslop|practice)\b", re.IGNORECASE)
#: a library is stale when more than this share of its rows predates
#: ``library.FEATURE_VERSION`` (or lacks the rosu-pp block): recs would be random
STALE_SHARE = 0.10
#: hard difficulty band around the comfort rating, in stars: how far below it, and
#: the small stretch above it (a pick is a map to replay and clear, so it never
#: reaches the ceiling the player has shown)
BAND = 1.0
MAX_STRETCH_SR = 0.5
#: comfort = the median star of maps you replayed at least this many times
#: (a map you stuck with long enough to learn is one you can handle), over all
#: history; fewer than ``MIN_REPLAYED_MAPS`` such maps and it falls back to every
#: map you played. The ceiling is a high percentile of played maps, report-only.
MIN_REPLAYS = 5
MIN_REPLAYED_MAPS = 10
#: which percentile of the replayed maps' stars is "comfortable" (0.5 = median)
REPLAYED_PERCENTILE = 0.5
#: comfort sits this far below that percentile: a pick is a replay-and-clear map,
#: so the anchor leaves headroom under what you already handle (owner's pick, C)
COMFORT_OFFSET_SR = 0.25
CEILING_PERCENTILE = 0.9
#: the profile reads this much history, or everything if that is too thin
WINDOW_DAYS = 90
MIN_WINDOW_RUNS = 60
#: runs needed on each side of a dimension's median split
MIN_SIDE = 20
#: runs needed in a 0.25-star band before it gets a median
MIN_BAND_RUNS = 5
#: where the difficulty fit peaks above the comfort rating, at stretch = 1
STRETCH_PEAK = 0.6
#: weakness gate: the worse half's *excess miss rate* (miss rate minus your own
#: median miss rate at that star rating) against the better half's
WEAKNESS_RATIO = 1.5
WEAKNESS_GAP_PP = 0.5
#: two dimensions this correlated describe the same skill; only the stronger is
#: reported. 0.9 let wide snaps, polygon walks and curves through as three
#: weaknesses that all meant "hard geometry on big spacing"
WEAKNESS_CORRELATION = 0.65
#: a median split whose smaller side holds less than this share of the runs is a
#: pile of ties at the median ("has any curve at all"), not a worse half
MIN_SPLIT_SHARE = 0.4
#: floor for the excess ratio, in pp: a near-baseline good half must not make
#: every small difference look infinite
EXCESS_FLOOR_PP = 0.05
#: the star band the miss baseline is taken in, and runs it needs to exist
MISS_BAND = 0.5
MIN_MISS_BAND_RUNS = 8

#: ``library_beatmaps`` plus the few numbers that live in ``features_json``, pulled
#: with ``json_extract`` so the scorer never parses 5 000 blobs in Python. The
#: rosu-pp attributes are another project's difficulty model; the class shares are
#: ``metrics/classes.py`` (what the objects *are*, geometry + leg descriptors).
LIBRARY_SQL = (
    "SELECT *, "
    "json_extract(features_json, '$.rosu.aim') AS rosu_aim, "
    "json_extract(features_json, '$.rosu.speed') AS rosu_speed, "
    "json_extract(features_json, '$.rosu.slider_factor') AS rosu_slider_factor, "
    "json_extract(features_json, '$.rosu.speed_note_count') AS rosu_speed_notes, "
    "json_extract(features_json, '$.classes.any_curve') AS cls_curve, "
    "json_extract(features_json, '$.classes.any_walk') AS cls_walk, "
    "json_extract(features_json, '$.classes.keys.\"leg:wide/snap\"') AS cls_wide_snap "
    "FROM library_beatmaps WHERE mode = 0")


def _ratio(a, b):
    a, b = _num(a), _num(b)
    return a / (a + b) if a is not None and b is not None and a + b > 0 else None


def _per_object(count, n):
    count, n = _num(count), _num(n)
    return count / n if count is not None and n else None


#: map-material dimensions. Aim vs speed and the speed-note share come from
#: rosu-pp's attributes; curvy paths, polygon/star walks and wide snaps from the
#: pattern classes. A class missing from a map is a real zero (the class table is
#: complete), not unknown; only a map with no rosu-pp attributes has no values.
DIMENSIONS = (
    ("aim_weight", "aim weight", lambda f: _ratio(f.get("rosu_aim"), f.get("rosu_speed"))),
    ("speed_notes", "speed-note share",
     lambda f: _per_object(f.get("rosu_speed_notes"), f.get("n_objects"))),
    ("slider_factor", "slider factor", lambda f: _num(f.get("rosu_slider_factor"))),
    ("curve", "curvy paths", lambda f: _class_share(f, "cls_curve")),
    ("polygon", "polygon and star walks", lambda f: _class_share(f, "cls_walk")),
    ("wide_snap", "wide snaps", lambda f: _class_share(f, "cls_wide_snap")),
)


def _class_share(f, col):
    """The share, or None when the map has no class block (scanned before v3)."""
    if f.get("rosu_aim") is None and f.get("cls_curve") is None:
        return None
    return _num(f.get(col)) or 0.0


def _num(value):
    """``sqlite3.Row``/dict value as float, or None."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _now() -> datetime:
    return datetime.now()


def _parse_time(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _days_since(value) -> float | None:
    when = _parse_time(value)
    return None if when is None else (_now() - when).total_seconds() / 86400.0


# --------------------------------------------------------------- the player --

def default_player(conn) -> str | None:
    """The player the dashboard is about: the most-run name in the corpus.

    Never a hardcoded name — a shipped tool must not assume it is the author's
    machine. Ties fall back to the most recent play.
    """
    row = conn.execute(
        "SELECT player, COUNT(*) AS n, MAX(played_at) AS last FROM runs "
        "WHERE player IS NOT NULL AND player != '' "
        "GROUP BY player ORDER BY n DESC, last DESC LIMIT 1").fetchone()
    return row["player"] if row else None


# ------------------------------------------------------------- the evidence --

def _dimension_values(feats: dict) -> dict:
    """The dimension inputs of one :data:`LIBRARY_SQL` row, as a dict."""
    return {key: _num(fn(feats)) for key, _label, fn in DIMENSIONS}


def _play_evidence(conn, player, values_by_md5) -> tuple[list, dict]:
    """One row per run that can speak about skill, with its map's features.

    Relax/autopilot runs are dropped: the game taps, so a miss there is not
    evidence about your tapping. Runs on maps the library scan does not cover
    (uninstalled, unparsable) cannot be attached to a material and are dropped
    too — counted, never guessed at.

    The outcome is the **miss rate** (misses / objects), not accuracy: accuracy
    is saturated by a handful of 100s on a short map, while a miss is an
    unambiguous failure and the thing a player actually wants fewer of. Each run
    then gets its *residual* — miss rate minus your own median miss rate in the
    same half-star band — so "harder map" cannot masquerade as "wrong material".
    """
    rows = conn.execute(
        "SELECT beatmap_md5, accuracy, is_relax, failed, played_at, sr, "
        "n_objects, counts_detected_json "
        "FROM runs WHERE player = ? AND accuracy IS NOT NULL "
        "ORDER BY played_at", (player,)).fetchall()
    plays, stats = [], {"runs": 0, "relax": 0, "no_map": 0, "no_misses": 0}
    for row in rows:
        stats["runs"] += 1
        if row["is_relax"]:
            stats["relax"] += 1
            continue
        values = values_by_md5.get(row["beatmap_md5"])
        if values is None:
            stats["no_map"] += 1
            continue
        sr = _num(row["sr"]) if row["sr"] is not None else values["sr"]
        miss_rate = _miss_rate(row["n_objects"], row["counts_detected_json"])
        if miss_rate is None:
            stats["no_misses"] += 1
        plays.append({
            "beatmap_md5": row["beatmap_md5"],
            "played_at": row["played_at"],
            "accuracy": float(row["accuracy"]),
            "miss_rate": miss_rate,
            "failed": bool(row["failed"]),
            "sr": sr,
            "values": {k: v for k, v in values.items() if k != "sr"},
        })
    return plays, stats


def _miss_rate(n_objects, counts_json) -> float | None:
    try:
        counts = json.loads(counts_json or "{}")
        miss = float(counts.get("miss") or 0)
    except (ValueError, TypeError):
        return None
    if not n_objects:
        return None
    return miss / float(n_objects)


def _window(plays: list, window_days: int = WINDOW_DAYS) -> tuple[list, str]:
    """Recent history, unless that is too thin to say anything — then all of it."""
    cutoff = (_now() - timedelta(days=window_days)).isoformat()
    recent = [p for p in plays if (p["played_at"] or "") >= cutoff]
    if len(recent) >= MIN_WINDOW_RUNS:
        return recent, f"{window_days}d"
    return plays, "all"


def _median(values):
    return float(st.median(values)) if values else None


def _band_of(value, width):
    return round(float(value) / width) * width


def miss_band_medians(plays: list) -> dict:
    """``{half-star band: median miss rate}`` — the baseline each run is scored against.

    Wider bands than the accuracy medians (0.5 vs 0.25 stars) because miss rates
    are sparser: a band needs :data:`MIN_MISS_BAND_RUNS` runs before it counts.
    """
    buckets: dict[float, list] = {}
    for p in plays:
        if p["sr"] is None or p["miss_rate"] is None:
            continue
        buckets.setdefault(_band_of(p["sr"], MISS_BAND), []).append(p["miss_rate"])
    return {band: st.median(rates) for band, rates in buckets.items()
            if len(rates) >= MIN_MISS_BAND_RUNS}


def _correlation(a_pairs, b_pairs):
    """Pearson r over the runs where both dimensions are defined, or None."""
    shared = [(va, vb) for va, vb in ((a_pairs.get(md5), b_pairs.get(md5))
                                     for md5 in a_pairs.keys() & b_pairs.keys())
              if va is not None and vb is not None]
    if len(shared) < 10:
        return None
    xs, ys = zip(*shared)
    if len(set(xs)) < 2 or len(set(ys)) < 2:
        return None
    try:
        return st.correlation(xs, ys)
    except (ValueError, ZeroDivisionError):
        return None


def comfort_levels(plays: list) -> dict:
    """``comfort_sr`` / ``ceiling_sr`` from *all* the player's history.

    Comfort is the median star of maps replayed :data:`MIN_REPLAYS`+ times: maps
    you stuck with are maps you can handle. The old anchor, the median of recent
    runs, followed whatever you were currently pushing, so recommendations
    ratcheted up to the ceiling. The ceiling (high percentile of played maps) is
    only reported, to say how far below it a pick sits.
    """
    per_map: dict[str, list] = {}
    for p in plays:
        if p["sr"] is not None:
            per_map.setdefault(p["beatmap_md5"], []).append(p["sr"])
    if not per_map:
        return {"comfort_sr": None, "ceiling_sr": None, "comfort_basis": None}
    stars = {m: float(st.median(v)) for m, v in per_map.items()}
    replayed = [stars[m] for m, v in per_map.items() if len(v) >= MIN_REPLAYS]
    if len(replayed) >= MIN_REPLAYED_MAPS:
        replayed.sort()
        comfort = (replayed[int(REPLAYED_PERCENTILE * (len(replayed) - 1))]
                   - COMFORT_OFFSET_SR)
        basis = (f"{int(100 * REPLAYED_PERCENTILE)}th percentile star of "
                 f"{len(replayed)} maps replayed {MIN_REPLAYS}+ times, "
                 f"minus {COMFORT_OFFSET_SR}")
    else:
        comfort = _median(list(stars.values())) - COMFORT_OFFSET_SR
        basis = (
            f"median star of {len(stars)} played maps (too few replayed "
            f"{MIN_REPLAYS}+ times), minus {COMFORT_OFFSET_SR}")
    ordered = sorted(stars.values())
    ceiling = ordered[int(CEILING_PERCENTILE * (len(ordered) - 1))]
    return {"comfort_sr": round(comfort, 3), "ceiling_sr": round(ceiling, 3),
            "comfort_basis": basis}


def skill_profile(plays: list, stats: dict, window: str,
                  window_days: int = WINDOW_DAYS, all_plays=None) -> dict:
    """Weaknesses and strengths over the map-material dimensions.

    For every dimension the plays are split at the dimension's median; each
    half's *excess* miss rate (against the same-star baseline) is compared. Both
    halves and the split point are reported, so the page can show the contrast
    it used instead of a verdict without a denominator.
    """
    bands = miss_band_medians(plays)
    candidates, entries, by_key, degenerate = [], [], {}, []
    for key, label, _fn in DIMENSIONS:
        pairs = [(p["values"][key], p, p["miss_rate"]
                  - bands[_band_of(p["sr"], MISS_BAND)]) for p in plays
                 if p["values"].get(key) is not None and p["miss_rate"] is not None
                 and p["sr"] is not None
                 and _band_of(p["sr"], MISS_BAND) in bands]
        if len(pairs) < 2 * MIN_SIDE:
            continue
        by_key[key] = {p["beatmap_md5"] + str(p["played_at"]): p["values"][key]
                       for _v, p, _e in pairs}
        median = st.median(v for v, _p, _e in pairs)
        low = [excess for v, _p, excess in pairs if v <= median]
        high = [excess for v, _p, excess in pairs if v > median]
        if len(low) < MIN_SIDE or len(high) < MIN_SIDE:
            continue
        if min(len(low), len(high)) < MIN_SPLIT_SHARE * len(pairs):
            degenerate.append({"key": key, "label": label, "n_low": len(low),
                               "n_high": len(high)})
            continue
        excess_low, excess_high = st.fmean(low), st.fmean(high)
        miss_low = _mean_miss([p for v, p, _e in pairs if v <= median])
        miss_high = _mean_miss([p for v, p, _e in pairs if v > median])
        bad_side = "high" if excess_high >= excess_low else "low"
        better, worse = sorted((excess_low, excess_high))
        gap_pp = 100.0 * (worse - better)
        entry = {
            "key": key,
            "label": label,
            "split": round(median, 4),
            "bad_side": bad_side,
            "excess_bad_pp": round(100.0 * worse, 2),
            "excess_good_pp": round(100.0 * better, 2),
            "miss_bad_pct": round(100.0 * (miss_high if bad_side == "high" else miss_low), 2),
            "miss_good_pct": round(100.0 * (miss_low if bad_side == "high" else miss_high), 2),
            "gap_pp": round(gap_pp, 2),
            "ratio": round((100.0 * worse + EXCESS_FLOOR_PP)
                           / (100.0 * max(0.0, better) + EXCESS_FLOOR_PP), 2),
            "n_bad": len(high) if bad_side == "high" else len(low),
            "n_good": len(low) if bad_side == "high" else len(high),
        }
        entries.append(entry)
        if gap_pp >= WEAKNESS_GAP_PP and entry["ratio"] >= WEAKNESS_RATIO:
            candidates.append(entry)

    # strongest first; drop a dimension that is just another name for one already
    # reported (stream share and slider density both describe "spaced circles")
    candidates.sort(key=lambda e: (-e["gap_pp"], e["key"]))
    weaknesses: list = []
    for entry in candidates:
        redundant = False
        for kept in weaknesses:
            r = _correlation(by_key.get(entry["key"], {}), by_key.get(kept["key"], {}))
            if r is not None and abs(r) >= WEAKNESS_CORRELATION:
                entry["redundant_with"] = kept["key"]
                redundant = True
                break
        if not redundant:
            weaknesses.append(entry)
    top_gap = weaknesses[0]["gap_pp"] if weaknesses else 0.0
    for entry in weaknesses:
        entry["weight"] = round(entry["gap_pp"] / top_gap, 4) if top_gap else 0.0

    weak_keys = {w["key"] for w in weaknesses}
    strengths = sorted((e for e in entries if e["key"] not in weak_keys),
                       key=lambda e: (e["excess_good_pp"], e["key"]))

    srs = [p["sr"] for p in plays if p["sr"] is not None]
    return {
        "window": window,
        "window_days": window_days,
        "n_runs": len(plays),
        "excluded_relax": stats.get("relax", 0),
        "unmapped_runs": stats.get("no_map", 0),
        **comfort_levels(all_plays if all_plays is not None else plays),
        "miss_basis": "miss rate minus your own median miss rate in the same "
                      f"{MISS_BAND}★ band",
        "dimensions": entries,
        "degenerate_splits": degenerate,
        "weaknesses": weaknesses[:3],
        "strengths": [
            {"key": e["key"], "label": e["label"],
             "miss_pct": e["miss_good_pct"], "excess_pp": e["excess_good_pp"],
             "n": e["n_good"]}
            for e in strengths[:2]
        ],
    }


def _mean_miss(plays):
    rates = [p["miss_rate"] for p in plays if p["miss_rate"] is not None]
    return float(st.fmean(rates)) if rates else 0.0


def _band(sr) -> float | None:
    if sr is None:
        return None
    return round(float(sr) * 4.0) / 4.0


def band_medians(plays: list) -> dict:
    """``{0.25-star band: median accuracy}`` for bands with enough runs."""
    buckets: dict[float, list] = {}
    for p in plays:
        band = _band(p["sr"])
        if band is not None:
            buckets.setdefault(band, []).append(p["accuracy"])
    return {band: st.median(accs) for band, accs in buckets.items()
            if len(accs) >= MIN_BAND_RUNS}


# ------------------------------------------------------------- candidates --

def _pct_rank(values: list, value: float) -> float:
    """Where ``value`` sits in ``values``: 0..1, ties take the lower rank."""
    if not values:
        return 0.5
    i = bisect.bisect_left(values, value)
    return i / len(values)


def _material(row, values) -> str:
    """The phrase a card uses for what the map is: rosu-pp's aim/speed lean, and the
    larger of the curvy-path and polygon shares when there is any. No cut-offs; the
    percentage is printed so the reader judges it."""
    parts = []
    aim, speed = _num(row.get("rosu_aim")), _num(row.get("rosu_speed"))
    if aim is not None and speed is not None:
        parts.append("aim-heavy" if aim >= speed else "speed-heavy")
    shares = [(values.get(k) or 0.0, name) for k, name in
              (("curve", "curvy paths"), ("polygon", "polygon/star walks"))]
    share, name = max(shares)
    if share > 0:
        parts.append(f"{100 * share:.0f}% {name}")
    return ", ".join(parts) or "mixed"


def _clock(ms) -> str:
    total = int(round((ms or 0) / 1000.0))
    return f"{total // 60}:{total % 60:02d}"


#: ``slop`` filter values: show only maps tagged aimslop / hide them (None: tag only)
SLOP_FILTERS = ("only", "hide")


def comfort_for(conn, player: str | None = None) -> dict:
    """``comfort_levels`` for a player outside a full ``build``.

    Same inputs as the dashboard (every non-Relax run on a scanned std map), so
    a saved filter's ``around_comfort`` resolves to the number the page shows.
    """
    player = player or default_player(conn)
    if player is None:
        return comfort_levels([])
    values = {r["beatmap_md5"]: {"sr": _num(r["sr"])}
              for r in conn.execute("SELECT beatmap_md5, sr FROM library_beatmaps "
                                    "WHERE mode = 0")}
    plays, _stats = _play_evidence(conn, player, values)
    return comfort_levels(plays)


def build(outdir, player: str | None = None, limit: int = 6,
          stretch: float = 0.25, buckets=None, use_blacklist: bool = True,
          conn=None, log_shown: bool = False, slop: str | None = None) -> dict:
    """The whole recommendation, as one JSON-serialisable dict.

    ``slop`` filters on the owner's aimslop tag (``aimslop.py``): ``"only"`` keeps
    tagged maps, ``"hide"`` drops them, None leaves the pick untouched. The tag is
    a filter, never a score term; without a trained model it does nothing.
    """
    own = conn is None
    conn = conn or index.open_readonly(outdir)
    if conn is None:
        return {"player": player, "error": "no index yet — run `osu-critique index`",
                "recommendations": []}
    try:
        result = _build(conn, outdir, player, limit, stretch, buckets, use_blacklist,
                        slop)
        if log_shown:
            log_shown_recs(outdir, result)
        return result
    finally:
        if own:
            conn.close()


def _build(conn, outdir, player, limit, stretch, buckets, use_blacklist,
           slop=None) -> dict:
    player = player or default_player(conn)
    library_rows = [dict(r) for r in conn.execute(LIBRARY_SQL)]
    if not library_rows:
        # an empty table is not "no good maps", it is "never scanned" — and
        # `index --rebuild` deletes the DB file, which takes this with it
        return {"player": player, "error": "no library scan — run "
                "`osu-critique library scan` (it is derived, and "
                "`index --rebuild` drops it)", "recommendations": [],
                "skills": {}}
    stale = _stale_library(library_rows)
    # the owner's taste tag: absent model = no tag, no filter, nothing in the output
    slop_model = aimslop.load_model(outdir)
    tags = aimslop.annotate(library_rows, slop_model) if slop_model else {}
    slop = slop if slop in SLOP_FILTERS and tags else None
    values_by_md5 = {}
    for row in library_rows:
        values = _dimension_values(row)
        values["sr"] = _num(row["sr"])
        values_by_md5[row["beatmap_md5"]] = values

    plays, stats = _play_evidence(conn, player, values_by_md5)
    windowed, window = _window(plays)
    profile = skill_profile(windowed, stats, window, all_plays=plays)
    bands = band_medians(plays)
    comfort = profile["comfort_sr"]

    # per-map attempt history for this player. `history` holds the attempts that
    # can be judged (no Relax); `played_any` is every map you touched, so a map
    # played only in Relax is *not* offered as "new" — it just cannot be
    # classified, and saying "never played" about it would be a lie.
    history: dict[str, list] = {}
    played_any, played_recent = set(), set()
    cutoff = (_now() - timedelta(days=WINDOW_DAYS)).isoformat()
    for row in conn.execute(
            "SELECT beatmap_md5, accuracy, failed, played_at, is_relax FROM runs "
            "WHERE player = ? ORDER BY played_at", (player,)):
        played_any.add(row["beatmap_md5"])
        if (row["played_at"] or "") >= cutoff:
            played_recent.add(row["beatmap_md5"])
        if row["is_relax"] or row["accuracy"] is None:
            continue
        history.setdefault(row["beatmap_md5"], []).append({
            "played_at": row["played_at"],
            "accuracy": float(row["accuracy"]),
            "failed": bool(row["failed"]),
        })

    set_of = {r["beatmap_md5"]: r["set_id"] for r in library_rows}
    played_sets = {set_of.get(m) for m in (played_recent or ()) if set_of.get(m)}
    status_md5, status_id = {}, {}
    if any(not r.get("rank_status") for r in library_rows):
        status_md5, status_id = library.online_statuses()

    blocked = blacklist.load(outdir) if use_blacklist else {"maps": [], "sets": []}
    wanted = set(buckets or ("new", "improver"))

    rankings = {}
    for key, _label, fn in DIMENSIONS:
        values = sorted(v for v in (p["values"].get(key) for p in plays)
                        if v is not None)
        rankings[key] = values

    peak = (comfort + STRETCH_PEAK * stretch) if comfort is not None else None
    sigma = 0.35 + 0.5 * stretch

    scored = []
    counts = {"new": 0, "improver": 0, "blocked": 0,
              "gated": 0, "played_other": 0, "relax_only": 0,
              "pack": 0, "no_status": 0, "played_set": 0, "old_features": 0}
    if slop:
        counts["slop_filtered"] = 0
    for row in library_rows:
        md5 = row["beatmap_md5"]
        sr = _num(row["sr"])
        set_id = row["set_id"]
        if blacklist.is_blocked(blocked, md5, set_id):
            counts["blocked"] += 1
            continue
        if ((row["length_ms"] or 0) < MIN_LENGTH_MS
                or (row["length_ms"] or 0) > MAX_LENGTH_MS
                or (row["n_objects"] or 0) < MIN_OBJECTS or sr is None):
            counts["gated"] += 1
            continue
        if comfort is not None and not (
                comfort - BAND <= sr <= comfort + MAX_STRETCH_SR):
            counts["gated"] += 1
            continue

        if _num(row.get("feature_version")) != library.FEATURE_VERSION \
                or row.get("rosu_aim") is None:
            # scanned before the current features: it would score as 0.5 flat
            counts["old_features"] += 1
            continue
        if _is_pack(row):
            counts["pack"] += 1
            continue
        status = (row.get("rank_status") or status_md5.get(md5)
                  or status_id.get(row["beatmap_id"]))
        if status not in library.RECOMMENDABLE:
            # unknown is not "probably fine": only ranked/approved/loved maps
            counts["no_status"] += 1
            continue

        tag = tags.get(md5)
        if slop and ((slop == "only") != bool(tag and tag["tag"])):
            counts["slop_filtered"] += 1
            continue

        attempts = history.get(md5)
        if not attempts and md5 in played_any:
            counts["relax_only"] += 1
            continue
        band = _band(sr)
        band_median = bands.get(band) if band is not None else None
        bucket, detail = _classify(attempts, band_median)
        if bucket is None:
            counts["played_other"] += 1
            continue
        if bucket not in wanted:
            continue
        if bucket == "new" and set_id is not None and set_id in played_sets:
            # another difficulty of a set you already play is the same material
            counts["played_set"] += 1
            continue
        counts[bucket] += 1

        values = values_by_md5.get(md5) or _dimension_values(row)
        weakness, similarity = _similarity(profile["weaknesses"], values, rankings)
        diff_fit = (math.exp(-0.5 * ((sr - peak) / sigma) ** 2)
                    if peak is not None else 1.0)
        bucket_term = _bucket_term(bucket, detail)
        score = (0.5 + similarity) * diff_fit * bucket_term
        scored.append({
            "beatmap_md5": md5,
            "beatmap_id": row["beatmap_id"],
            "set_id": set_id,
            "title": row["title"],
            "artist": row["artist"],
            "creator": row["creator"],
            "version": row["version"],
            "sr": round(sr, 3),
            "sr_vs_comfort": (round(sr - comfort, 2) if comfort is not None else None),
            "bpm": round(row["bpm"], 2) if row["bpm"] is not None else None,
            "length_ms": row["length_ms"],
            "bucket": bucket,
            "status": status,
            "score": round(score, 6),
            "weakness": weakness,
            "evidence": _evidence(weakness, values),
            "why": _why(row, values, bucket, detail, weakness, comfort),
            # the card builds its own evidence line from these, so a number can
            # carry a colour without parsing the sentence back apart
            "material": _material(row, values),
            "length": _clock(row["length_ms"]),
            **detail,
        })
        if tag:
            scored[-1]["aimslop"] = tag

    # interleave the buckets instead of letting one score-scale win outright:
    # the three mean different things to a player, and six improvers in a row is
    # not a plan. Order inside a bucket stays score order.
    scored.sort(key=lambda c: (-c["score"], c["beatmap_md5"]))
    by_bucket = {name: [c for c in scored if c["bucket"] == name]
                 for name in ("new", "improver")}
    order = [name for name in ("new", "improver")
             if name in wanted and by_bucket[name]]
    picked, seen_sets, turn = [], set(), 0
    limit = max(1, limit)
    while len(picked) < limit and any(by_bucket[name] for name in order):
        name = order[turn % len(order)]
        turn += 1
        while by_bucket[name]:
            cand = by_bucket[name].pop(0)
            key = cand["set_id"]
            if key is not None:
                if key in seen_sets:
                    continue
                seen_sets.add(key)
            picked.append(cand)
            break

    basis = "weakness" if profile["weaknesses"] else "difficulty-only"
    notice = None
    if stale:
        # an old library cannot say anything about material: every score is the
        # same 0.5, ordered by md5. Say so instead of printing confident titles.
        basis, picked = "stale-library", []
        notice = (f"the map library is on an old feature version "
                  f"({stale['old']} of {stale['total']} maps): rescan with "
                  f"`osu-critique library scan --rebuild`; recommendations are "
                  f"withheld until then")
    elif not picked and counts["no_status"] and not (
            counts["new"] or counts["improver"]):
        notice = (f"{counts['no_status']} candidates have no known rank status; "
                  f"only ranked/approved/loved maps are offered. Point "
                  f"`online_db` at lazer's online.db or run "
                  f"`osu-critique library scan --status`")
    elif basis == "difficulty-only":
        notice = ("no weakness in your runs cleared the gate: these are maps "
                  "near your level, not maps that train something")
    return {
        "player": player,
        "basis": basis,
        "notice": notice,
        "stale_library": stale,
        "comfort_sr": comfort,
        "stretch": round(stretch, 3),
        "skills": profile,
        "recommendations": picked,
        "counts": counts,
        **({"slop": {"filter": slop, "model": slop_model["name"],
                     "tag_percentile": slop_model.get("tag_percentile")}}
           if slop_model else {}),
    }


def _stale_library(rows) -> dict | None:
    """``{old, total}`` when too many rows predate the current features."""
    total = len(rows)
    old = sum(1 for r in rows
              if _num(r.get("feature_version")) != library.FEATURE_VERSION
              or r.get("rosu_aim") is None)
    if total and old / total > STALE_SHARE:
        return {"old": old, "total": total, "current": library.FEATURE_VERSION}
    return None


def _is_pack(row) -> bool:
    """A training pack or compilation: not a map to learn and replay."""
    artist = (row.get("artist") or "").strip().lower()
    if artist == "various artists":
        return True
    return bool(PACK_RE.search(row.get("title") or ""))


# ------------------------------------------------------------- shown log --

LOG_NAME = "recs_shown.jsonl"


def log_shown_recs(outdir, result: dict) -> None:
    """Append what was shown to ``out/recs_shown.jsonl`` when it changed.

    Ground truth for "was that a good pick": the index knows what was played
    afterwards, so a later pass can join the two. Not part of the recommendation
    (the JSON stays byte-equal); best-effort, a read-only out/ is not an error.
    """
    from pathlib import Path
    picks = [c["beatmap_md5"] for c in result.get("recommendations") or []]
    if not picks:
        return
    path = Path(outdir) / LOG_NAME
    try:
        last = None
        if path.exists():
            with path.open("rb") as fh:
                lines = fh.read().splitlines()
            if lines:
                last = json.loads(lines[-1])
        if last and last.get("maps") == picks and last.get("player") == result.get("player"):
            return
        entry = {"shown_at": _now().isoformat(timespec="seconds"),
                 "player": result.get("player"), "basis": result.get("basis"),
                 "stretch": result.get("stretch"), "maps": picks,
                 "buckets": [c["bucket"] for c in result["recommendations"]]}
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
    except (OSError, ValueError):
        return


def shown_follow_up(conn, outdir, player: str | None = None) -> list[dict]:
    """Each logged recommendation with the plays of that map made after it was shown."""
    from pathlib import Path
    path = Path(outdir) / LOG_NAME
    if not path.exists():
        return []
    first_shown: dict[str, dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if player and entry.get("player") != player:
            continue
        for md5, bucket in zip(entry.get("maps") or [], entry.get("buckets") or []):
            first_shown.setdefault(md5, {"beatmap_md5": md5, "bucket": bucket,
                                         "first_shown": entry["shown_at"]})
    out = []
    for md5, rec in sorted(first_shown.items()):
        plays = conn.execute(
            "SELECT accuracy, failed, played_at FROM runs WHERE beatmap_md5 = ? "
            "AND played_at > ? " + ("AND player = ? " if player else "")
            + "ORDER BY played_at", (md5, rec["first_shown"])
            + ((player,) if player else ())).fetchall()
        out.append({**rec, "plays_after": len(plays),
                    "cleared_after": sum(1 for p in plays if not p["failed"]),
                    "best_accuracy_after": max((p["accuracy"] for p in plays),
                                               default=None)})
    return out


def _classify(attempts, band_median):
    """``(bucket, detail)`` for one map; ``(None, {})`` when it is not eligible."""
    if not attempts:
        return "new", {"n_attempts": 0, "last_played": None,
                       "best_accuracy": None, "latest_accuracy": None,
                       "band_median_accuracy": _pp(band_median)}
    latest = attempts[-1]
    best = max(p["accuracy"] for p in attempts)
    detail = {
        "n_attempts": len(attempts),
        "last_played": latest["played_at"],
        "best_accuracy": round(100.0 * best, 2),
        "latest_accuracy": round(100.0 * latest["accuracy"], 2),
        "band_median_accuracy": _pp(band_median),
    }
    if band_median is None or len(attempts) < 2:
        return None, {}
    if not (latest["failed"] or latest["accuracy"] < band_median):
        return None, {}
    n = len(attempts)
    if best >= band_median:
        # you have already hit this band's level here: the latest is a dip, and
        # replaying the map is a fair bet
        return "improver", detail
    # best still below the band median: only a map you can plausibly clear
    if 100.0 * (band_median - best) > CLEARABLE_GAP_PP:
        return None, {}                      # out of clear range
    accs = [p["accuracy"] for p in attempts]
    if n >= PLATEAU_ATTEMPTS and max(accs[-PLATEAU_RECENT:]) <= max(accs[:-PLATEAU_RECENT]):
        return None, {}                      # plateau: stuck, not an opportunity
    if n > FRESH_ATTEMPTS and latest["accuracy"] < attempts[-2]["accuracy"]:
        return None, {}                      # sliding
    return "improver", detail


def _pp(value):
    return None if value is None else round(100.0 * value, 2)


def _bucket_term(bucket, detail) -> float:
    if bucket == "improver":
        # share of the headroom above the last attempt that the band median
        # already covers: scale-free, so there is no gap constant to tune
        median = detail.get("band_median_accuracy") or 0.0
        latest = detail.get("latest_accuracy") or 0.0
        room = 100.0 - latest
        return 1.0 + (max(0.0, median - latest) / room if room > 0 else 0.0)
    return 1.0


def _similarity(weaknesses, values, rankings):
    """How strongly this map sits on the bad side of your weaknesses.

    Returns ``(weakness_entry | None, 0..1)``. With no weakness, similarity is
    0 and the caller falls back to difficulty fit alone (``basis`` says so).
    """
    best, best_factor = None, 0.0
    for w in weaknesses:
        value = values.get(w["key"])
        if value is None or not rankings.get(w["key"]):
            continue
        rank = _pct_rank(rankings[w["key"]], value)
        factor = (rank - 0.5) * 2.0 if w["bad_side"] == "high" else (0.5 - rank) * 2.0
        factor = max(0.0, min(1.0, factor)) * w.get("weight", 1.0)
        if factor > best_factor:
            best, best_factor = w, factor
    return best, round(best_factor, 4)


def _evidence(weakness, values) -> dict | None:
    """What *this map* holds of the weakness it is picked for, against what an
    average play of yours holds (the split is the median of your runs).

    The profile line says "you miss more on curvy maps"; this one says how curvy
    this map is, so six cards stop reading as one sentence.
    """
    if weakness is None:
        return None
    key = weakness["key"]
    here = values.get(key)
    if here is None:
        return None

    def fmt(x):
        return f"{x:.2f}" if key == "slider_factor" else f"{100 * x:.0f}%"

    return {"key": key, "label": weakness["label"], "map": fmt(here),
            "typical": fmt(weakness["split"]), "side": weakness["bad_side"]}


def _why(row, values, bucket, detail, weakness, comfort=None) -> str:
    """One deterministic sentence (the card shows it verbatim)."""
    parts = []
    if row["sr"] is not None:
        offset = (f" ({float(row['sr']) - comfort:+.2f} vs comfort)"
                  if comfort is not None else "")
        parts.append(f"{float(row['sr']):.2f}\u2605{offset}")
    if row["bpm"]:
        parts.append(f"{float(row['bpm']):.0f} BPM")
    parts.append(_clock(row["length_ms"]))
    parts.append(_material(row, values))
    if weakness is not None:
        parts.append(
            f"trains {weakness['label']} — you miss "
            f"{weakness['miss_bad_pct']:.1f}% on that half vs "
            f"{weakness['miss_good_pct']:.1f}% on the other "
            f"(n={weakness['n_bad']}/{weakness['n_good']})")
    else:
        parts.append("difficulty-appropriate")
    if bucket == "new":
        parts.append("never played")
    else:
        parts.append(
            f"improver: best {detail['best_accuracy']:.1f}% over "
            f"{detail['n_attempts']} run{'s' if detail['n_attempts'] != 1 else ''}, "
            f"this band's median {detail['band_median_accuracy']:.1f}%, "
            f"last attempt {detail['latest_accuracy']:.1f}%")
    return " \u00b7 ".join(parts)


def render_lines(result: dict) -> list[str]:
    """The CLI text form."""
    if result.get("error"):
        return [f"recommend: {result['error']}"]
    lines = [f"player: {result['player']}   basis: {result['basis']}   "
             f"comfort SR: {result['comfort_sr']}"]
    skills = result.get("skills") or {}
    lines.append(f"evidence: {skills.get('n_runs', 0)} runs "
                 f"({skills.get('window')}, {skills.get('excluded_relax', 0)} "
                 f"relax excluded)")
    for w in skills.get("weaknesses") or []:
        red = f" (same as {w['redundant_with']})" if w.get("redundant_with") else ""
        lines.append(f"  weak  {w['label']:>16}: misses {w['miss_bad_pct']:.1f}% vs "
                     f"{w['miss_good_pct']:.1f}% on the other half "
                     f"(n={w['n_bad']}/{w['n_good']}, +{w['gap_pp']:.1f} pp excess){red}")
    for s in skills.get("strengths") or []:
        lines.append(f"  good  {s['label']:>16}: misses {s['miss_pct']:.1f}% (n={s['n']})")
    if result.get("notice"):
        lines.append(f"note: {result['notice']}")
    if not result["recommendations"] and not result.get("stale_library"):
        lines.append("no candidates — is the library scanned? "
                     "(`osu-critique library scan`)")
    for i, c in enumerate(result["recommendations"], 1):
        tag = c.get("aimslop")
        badge = (f"  {aimslop.TAG} {tag['percentile']:.0f}"
                 f"{' *' if tag['tag'] else ''}") if tag else ""
        lines.append(f"{i}. [{c['bucket']}] {c['artist']} - {c['title']} "
                     f"[{c['version']}] \u2014 {c['why']}  "
                     f"(score {c['score']:.3f}){badge}")
    counts = result.get("counts") or {}
    if counts:
        lines.append("pool: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    return lines
