"""The tag registry: named per-map values that filters and pages talk about.

A tag is a **per-map value with a kind, a version and an explanation**; filters
(``filters.py``) only ever see tags, library stats and play facts, never raw
detector output. ``docs/collections.md`` is the design; ``docs/tags.md`` is what
is built.

Kinds:

- ``rule``: a predicate over ``library_beatmaps`` columns / ``features_json``.
  The stored ``value`` is the map's **percentile (0..1) inside the standard-mode
  library** of the tag's input, oriented so higher means "more of the tag"; the
  bool view (``flag``) is ``value >= threshold``. A bool tag is therefore never
  a raw cut-off: the threshold moves with the library and is printed on the tag
  page. Owner overrides live in ``out/filters/tags.json`` (optional).
- ``learned``: written by a model the owner trained (today only ``aimslop``,
  ``aimslop.py``). Absent model = no rows, no error.

Storage is the derived ``map_tags`` table in ``out/index.sqlite``: one row per
(map, tag), so the registry can grow without a migration. ``refresh`` rewrites
every tag in one transaction; the table is disposable (``index --rebuild`` drops
it with the rest of the file).
"""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import aimslop, library

#: percentile at or above which a rule tag's bool view is true
DEFAULT_THRESHOLD = 0.75
#: below this many scored maps a percentile is a ranking of a handful of maps;
#: ``refresh`` still writes it but says so, and the page prints the population
SMALL_LIBRARY = 20

#: ``bpm_band`` buckets: (upper bound exclusive, label)
BPM_BANDS = ((120, "<120"), (150, "120-149"), (180, "150-179"),
             (200, "180-199"), (220, "200-219"), (math.inf, "220+"))


def tags_override_path(outdir) -> Path:
    return Path(outdir) / "filters" / "tags.json"


# --------------------------------------------------------------- the inputs --

#: The SQL that feeds every rule tag: first-class columns plus the rosu numbers
#: that live in ``features_json`` (``json_extract``, so nothing is parsed in
#: Python per row).
INPUT_SQL = (
    "SELECT beatmap_md5, bpm, length_ms, sustained_share, sustained_nps, "
    "stream_share, jump_share, bigjump_share, flow_share, anti_flow_share, "
    "json_extract(features_json, '$.rosu.aim') AS rosu_aim, "
    "json_extract(features_json, '$.rosu.speed') AS rosu_speed "
    "FROM library_beatmaps WHERE mode = 0 ORDER BY beatmap_md5")


def _num(v):
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _aim_share(r):
    a, s = _num(r["rosu_aim"]), _num(r["rosu_speed"])
    if a is None or s is None or a + s <= 0:
        return None
    return a / (a + s)


def _speed_share(r):
    v = _aim_share(r)
    return None if v is None else 1.0 - v


def _jump_total(r):
    j, b = _num(r["jump_share"]), _num(r["bigjump_share"])
    return None if j is None or b is None else j + b


def _col(name):
    return lambda r: _num(r[name])


def _neg_col(name):
    def fn(r):
        v = _num(r[name])
        return None if v is None else -v
    return fn


def _pct_txt(v):
    return "n/a" if v is None else f"{100 * v:.0f}%"


def _secs(ms):
    return "n/a" if ms is None else f"{ms / 1000:.0f} s"


@dataclass(frozen=True)
class Tag:
    """One registry entry. ``input`` maps a library row to the raw number the
    percentile ranks (None = the map cannot be scored for this tag)."""
    id: str
    kind: str                       # "rule" | "learned"
    type: str                       # "bool" (percentile + flag) | "label"
    version: int
    title: str
    rule: str                       # one line, printed on the tag page
    needs: tuple = ("library",)
    input: Callable | None = None
    explain: Callable | None = None  # (row) -> str, the contributing numbers
    higher_is: str = "more"          # what the percentile's high end means
    threshold: float = DEFAULT_THRESHOLD


def _explain_stream(r):
    return (f"{_pct_txt(_num(r['sustained_share']))} of objects in sustained runs, "
            f"median {_num(r['sustained_nps']) or 0:.1f} notes/s")


def _explain_jump(r):
    return (f"jump {_pct_txt(_num(r['jump_share']))} + big jump "
            f"{_pct_txt(_num(r['bigjump_share']))} of spacing")


def _explain_flow(r):
    return f"{_pct_txt(_num(r['flow_share']))} of turns are <= 45 degrees"


def _explain_snap(r):
    return f"{_pct_txt(_num(r['anti_flow_share']))} of turns are >= 135 degrees"


def _explain_length(r):
    return f"length {_secs(_num(r['length_ms']))}"


def _explain_aim(r):
    return (f"rosu aim {_num(r['rosu_aim']) or 0:.2f} vs speed "
            f"{_num(r['rosu_speed']) or 0:.2f} ({_pct_txt(_aim_share(r))} aim)")


def _explain_speed(r):
    return (f"rosu speed {_num(r['rosu_speed']) or 0:.2f} vs aim "
            f"{_num(r['rosu_aim']) or 0:.2f} ({_pct_txt(_speed_share(r))} speed)")


def bpm_band(bpm) -> str | None:
    bpm = _num(bpm)
    if bpm is None:
        return None
    for top, label in BPM_BANDS:
        if bpm < top:
            return label
    return None


def _explain_bpm(r):
    return f"{_num(r['bpm']):.0f} BPM"


RULE_TAGS = (
    Tag("streamy", "rule", "bool", 1, "streamy",
        "share of objects inside a detected sustained run (library percentile)",
        input=_col("sustained_share"), explain=_explain_stream),
    Tag("jumpy", "rule", "bool", 1, "jumpy",
        "jump + big-jump spacing share (library percentile)",
        input=_jump_total, explain=_explain_jump),
    Tag("flowy", "rule", "bool", 1, "flowy",
        "share of turns <= 45 degrees (library percentile)",
        input=_col("flow_share"), explain=_explain_flow),
    Tag("snappy", "rule", "bool", 1, "snappy",
        "share of turns >= 135 degrees, the anti-flow share (library percentile)",
        input=_col("anti_flow_share"), explain=_explain_snap),
    Tag("short", "rule", "bool", 1, "short",
        "length in the shortest quarter of the library (percentile of -length)",
        input=_neg_col("length_ms"), explain=_explain_length, higher_is="shorter"),
    Tag("marathon", "rule", "bool", 1, "marathon",
        "length in the longest quarter of the library",
        input=_col("length_ms"), explain=_explain_length, higher_is="longer"),
    Tag("aim_heavy", "rule", "bool", 1, "aim heavy",
        "rosu-pp aim / (aim + speed) (library percentile; needs [stars])",
        input=_aim_share, explain=_explain_aim),
    Tag("speed_heavy", "rule", "bool", 1, "speed heavy",
        "rosu-pp speed / (aim + speed) (library percentile; needs [stars])",
        input=_speed_share, explain=_explain_speed),
    Tag("bpm_band", "rule", "label", 1, "BPM band",
        "bucket of BPM: " + ", ".join(label for _t, label in BPM_BANDS),
        input=lambda r: _num(r["bpm"]), explain=_explain_bpm),
)

LEARNED_TAGS = (
    Tag("aimslop", "learned", "bool", 1, "aimslop",
        "percentile of the owner-trained taste model (docs/aimslop.md); "
        "no model, no rows",
        needs=("library", "model"),
        threshold=aimslop.TAG_PERCENTILE / 100.0),
)

REGISTRY: dict[str, Tag] = {t.id: t for t in RULE_TAGS + LEARNED_TAGS}


def get(tag_id: str) -> Tag:
    try:
        return REGISTRY[tag_id]
    except KeyError:
        raise KeyError(f"unknown tag '{tag_id}' (known: "
                       f"{', '.join(sorted(REGISTRY))})") from None


# --------------------------------------------------------------- thresholds --

def load_overrides(outdir) -> dict[str, float]:
    """``{tag_id: threshold}`` from ``out/filters/tags.json``; absent = defaults.

    The file is authored by hand: ``{"thresholds": {"streamy": 0.8}}``. A bad
    value raises ``ValueError`` naming it, never silently reverts to a default.
    """
    path = tags_override_path(outdir)
    if not path.exists():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        raw = doc.get("thresholds", {}) if isinstance(doc, dict) else None
        if not isinstance(raw, dict):
            raise ValueError("expected an object with a 'thresholds' object")
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path}: {exc}") from None
    out = {}
    for tag_id, value in raw.items():
        if tag_id not in REGISTRY or REGISTRY[tag_id].type != "bool":
            raise ValueError(f"{path}: '{tag_id}' is not a thresholded tag")
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not 0.0 < float(value) < 1.0:
            raise ValueError(f"{path}: threshold for '{tag_id}' must be in (0, 1)")
        out[tag_id] = float(value)
    return out


def thresholds(outdir) -> dict[str, float]:
    over = load_overrides(outdir)
    return {t.id: over.get(t.id, t.threshold)
            for t in REGISTRY.values() if t.type == "bool"}


# -------------------------------------------------------------- percentiles --

def percentiles(values: list) -> list:
    """Midrank percentile in (0, 1) of each value in the list (ties share it)."""
    n = len(values)
    if not n:
        return []
    order = sorted(range(n), key=lambda i: (values[i], i))
    out = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        pct = ((i + j) / 2.0 + 0.5) / n
        for k in range(i, j + 1):
            out[order[k]] = pct
        i = j + 1
    return out


# ------------------------------------------------------------------ refresh --

def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _compute_rule(tag: Tag, rows: list, threshold: float) -> list[tuple]:
    """``map_tags`` tuples for one rule tag over the std library rows."""
    scored = [(r, tag.input(r)) for r in rows]
    scored = [(r, v) for r, v in scored if v is not None]
    out = []
    if tag.type == "label":
        for r, v in scored:
            label = bpm_band(v)
            out.append((r["beatmap_md5"], tag.id, None, 1, label, tag.version,
                        json.dumps({"text": tag.explain(r)})))
        return out
    pcts = percentiles([v for _r, v in scored])
    for (r, raw), pct in zip(scored, pcts):
        out.append((r["beatmap_md5"], tag.id, round(pct, 4),
                    1 if pct >= threshold else 0, None, tag.version,
                    json.dumps({"text": tag.explain(r), "input": round(raw, 4),
                                "threshold": threshold})))
    return out


def _compute_aimslop(conn, outdir, threshold: float) -> list[tuple]:
    model = aimslop.load_model(outdir)
    if not model:
        return []
    tag = REGISTRY["aimslop"]
    rows = conn.execute("SELECT * FROM library_beatmaps WHERE mode = 0").fetchall()
    out = []
    for md5, t in aimslop.annotate(rows, model).items():
        pct = t["percentile"] / 100.0
        out.append((md5, tag.id, round(pct, 4), 1 if pct >= threshold else 0, None,
                    tag.version, json.dumps({"text": t["why"] or "model score",
                                             "threshold": threshold})))
    return out


def refresh(conn, outdir) -> dict:
    """Rewrite every tag's rows from the current library; one transaction.

    Percentiles are relative to *this* library, so any change to it (a scan that
    adds or drops maps) moves them: there is no per-tag partial refresh that
    would be correct. Returns ``{"maps", "tags": {id: n_rows}, "warnings"}``.
    """
    th = thresholds(outdir)
    rows = conn.execute(INPUT_SQL).fetchall()
    tuples = []
    per_tag = {}
    for tag in RULE_TAGS:
        got = _compute_rule(tag, rows, th.get(tag.id, DEFAULT_THRESHOLD))
        per_tag[tag.id] = len(got)
        tuples += got
    got = _compute_aimslop(conn, outdir, th["aimslop"])
    per_tag["aimslop"] = len(got)
    tuples += got
    with conn:
        conn.execute("DELETE FROM map_tags")
        conn.executemany(
            "INSERT INTO map_tags (beatmap_md5, tag_id, value, flag, label, "
            "version, explain_json) VALUES (?, ?, ?, ?, ?, ?, ?)", tuples)
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES "
                     "('tags_refreshed_at', ?)", (_now(),))
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES "
                     "('tags_library_n', ?)", (str(len(rows)),))
    warnings = []
    if not rows:
        warnings.append("no standard-mode maps in the library: run "
                        "`osu-critique library scan` first")
    elif len(rows) < SMALL_LIBRARY:
        warnings.append(f"only {len(rows)} standard-mode maps: percentiles rank a "
                        f"handful of maps, not a library")
    return {"maps": len(rows), "tags": per_tag, "warnings": warnings}


# ------------------------------------------------------------------ reading --

def has_table(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                        "name='map_tags'").fetchone() is not None


def _meta(conn, key):
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:                  # an index without the meta table yet
        return None
    return row[0] if row else None


def status(conn, outdir) -> dict:
    """Per-tag counts and staleness, for ``tags status`` and ``/tags``.

    ``stale`` is True when the table is missing/empty, a row was written by an
    older registry version, or the standard-mode library size moved since the
    last refresh. Percentiles drift with the library, so a changed count is
    the cheap tell.
    """
    th = thresholds(outdir)
    present = has_table(conn)
    n_lib = conn.execute(
        "SELECT COUNT(*) FROM library_beatmaps WHERE mode = 0").fetchone()[0]
    entries = []
    for tag in REGISTRY.values():
        info = {"id": tag.id, "kind": tag.kind, "type": tag.type,
                "version": tag.version, "title": tag.title, "rule": tag.rule,
                "higher_is": tag.higher_is, "needs": list(tag.needs),
                "threshold": th.get(tag.id), "n_scored": 0, "n_flagged": 0,
                "old_version": 0}
        if present:
            row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(flag), 0), "
                "COALESCE(SUM(version != ?), 0) FROM map_tags WHERE tag_id = ?",
                (tag.version, tag.id)).fetchone()
            info.update(n_scored=row[0], n_flagged=int(row[1]), old_version=int(row[2]))
        entries.append(info)
    refreshed = _meta(conn, "tags_refreshed_at") if present else None
    marker = _meta(conn, "tags_library_n") if present else None
    stale = (not refreshed or marker != str(n_lib)
             or any(e["old_version"] for e in entries))
    return {"tags": entries, "refreshed_at": refreshed, "library_maps": n_lib,
            "stale": bool(stale), "small_library": 0 < n_lib < SMALL_LIBRARY}


def distribution(conn, tag_id: str, buckets: int = 10) -> dict:
    """The tag's histogram: percentile deciles for scored tags, label counts
    for label tags. ``bpm_band`` keeps its bucket order, not alphabetical."""
    tag = get(tag_id)
    if not has_table(conn):
        return {"kind": tag.type, "bins": []}
    if tag.type == "label":
        counts = dict(conn.execute(
            "SELECT label, COUNT(*) FROM map_tags WHERE tag_id = ? GROUP BY label",
            (tag_id,)).fetchall())
        bins = [{"label": label, "n": counts.get(label, 0)}
                for _t, label in BPM_BANDS]
        return {"kind": "label", "bins": bins}
    bins = [0] * buckets
    for (v,) in conn.execute("SELECT value FROM map_tags WHERE tag_id = ? "
                             "AND value IS NOT NULL", (tag_id,)):
        bins[min(buckets - 1, int(v * buckets))] += 1
    return {"kind": "bool", "bins": [
        {"label": f"{i * 100 // buckets}-{(i + 1) * 100 // buckets}%", "n": n}
        for i, n in enumerate(bins)]}


def top_maps(conn, tag_id: str, limit: int = 10, sr_min: float | None = None,
             sr_max: float | None = None) -> list[dict]:
    """The maps most strongly carrying a tag, with the explanation that was
    stored with them (what the page prints so a value is checkable).

    ``sr_min``/``sr_max`` bound the star rating: unbounded, the strongest
    "jumpy" maps are 0.1★ test maps and 116★ aspire jokes, which say nothing
    about the tag. A map with no SR is left out whenever a bound is given."""
    if not has_table(conn):
        return []
    tag = get(tag_id)
    order = "t.label, t.beatmap_md5" if tag.type == "label" \
        else "t.value DESC, t.beatmap_md5"
    where, args = ["t.tag_id = ?"], [tag_id]
    if sr_min is not None:
        where.append("l.sr >= ?")
        args.append(sr_min)
    if sr_max is not None:
        where.append("l.sr <= ?")
        args.append(sr_max)
    out = []
    for r in conn.execute(
            "SELECT t.beatmap_md5, t.value, t.flag, t.label, t.explain_json, "
            "l.title, l.artist, l.version, l.sr FROM map_tags t "
            "JOIN library_beatmaps l ON l.beatmap_md5 = t.beatmap_md5 "
            f"WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ?", (*args, limit)):
        try:
            why = json.loads(r["explain_json"] or "{}").get("text", "")
        except (ValueError, TypeError):
            why = ""
        out.append({"beatmap_md5": r["beatmap_md5"], "value": r["value"],
                    "flag": r["flag"], "label": r["label"], "why": why,
                    "title": r["title"], "artist": r["artist"],
                    "version": r["version"], "sr": r["sr"]})
    return out


# ------------------------------------------------------------ your misses --

#: the default SR window of the tag pages' map lists, around your comfort level
SR_BELOW_COMFORT = 1.5
SR_ABOVE_CEILING = 1.0
#: with no comfort level (no runs yet), a range that excludes test and joke maps
SR_FALLBACK = (1.0, 10.0)


def sr_window(conn, player: str | None) -> tuple[float, float]:
    """``(floor, ceiling)`` for map lists: comfort − 1.5★ .. ceiling + 1★."""
    from . import recommend

    c = recommend.comfort_for(conn, player)
    if c.get("comfort_sr") is None:
        return SR_FALLBACK
    low = max(0.0, c["comfort_sr"] - SR_BELOW_COMFORT)
    high = (c.get("ceiling_sr") or c["comfort_sr"]) + SR_ABOVE_CEILING
    return round(low, 1), round(high, 1)


def player_view(conn, player: str | None, tag_ids=None) -> dict:
    """Your miss rate on flagged vs unflagged maps, over time, per bool tag.

    This is the question a tag page should answer ("do jumpy maps cost me,
    and less than they used to?"); the library diagnostics (how many maps a
    percentile flags, which by construction is about a quarter) are secondary.
    Each run is scored by its band-corrected miss residual, the same unit as the
    weak spots, and the gap is flagged minus unflagged with a per-map 95 %
    interval (``recommend.weekly_gap``). Relax runs and maps outside the library
    scan are left out, as in the profile.
    """
    from . import recommend

    out = {"player": player, "tags": {}}
    if player is None or not has_table(conn):
        return out
    flags: dict = {}
    for tag_id, md5, flag in conn.execute(
            "SELECT tag_id, beatmap_md5, flag FROM map_tags WHERE flag IS NOT NULL"):
        flags.setdefault(tag_id, {})[md5] = flag
    values = {r["beatmap_md5"]: {"sr": _num(r["sr"])}
              for r in conn.execute("SELECT beatmap_md5, sr FROM library_beatmaps "
                                    "WHERE mode = 0")}
    plays, _stats = recommend._play_evidence(conn, player, values)
    scored = recommend._scored_weeks(plays)
    out["n_runs"] = len(scored)
    for tag in REGISTRY.values():
        if tag.type != "bool" or (tag_ids and tag.id not in tag_ids):
            continue
        by_md5 = flags.get(tag.id) or {}

        def side(p, by_md5=by_md5):
            f = by_md5.get(p["beatmap_md5"])
            return None if f is None else (0 if f else 1)

        g = recommend.weekly_gap(scored, side) if by_md5 else None
        if g is None:
            continue
        raw = ([], [])
        for _m, p, _r in scored:
            k = side(p)
            if k is not None:
                raw[k].append(p["miss_rate"])
        g["miss_flagged_pct"] = (round(100.0 * sum(raw[0]) / len(raw[0]), 2)
                                 if raw[0] else None)
        g["miss_rest_pct"] = (round(100.0 * sum(raw[1]) / len(raw[1]), 2)
                              if raw[1] else None)
        g["verdict"] = {"down": "gap shrinking", "up": "gap growing"}.get(
            g["direction"], "no clear change" if g["change_pp"] is not None
            else "too few runs on both sides")
        g["key"] = tag.id
        out["tags"][tag.id] = g
    return out


def for_map(conn, md5: str) -> dict:
    """``{tag_id: {"value", "flag", "label", "why"}}`` for one map."""
    if not has_table(conn):
        return {}
    out = {}
    for r in conn.execute("SELECT tag_id, value, flag, label, explain_json "
                          "FROM map_tags WHERE beatmap_md5 = ? ORDER BY tag_id",
                          (md5,)):
        try:
            why = json.loads(r["explain_json"] or "{}").get("text", "")
        except (ValueError, TypeError):
            why = ""
        out[r["tag_id"]] = {"value": r["value"], "flag": r["flag"],
                            "label": r["label"], "why": why}
    return out

