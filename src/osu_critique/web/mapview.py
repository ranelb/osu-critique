"""What the map page draws on top of ``data.map_page``.

Counting and wording only, no new metric: the grade is the game's own where the
replay carries it, the per-attempt comparison comes from the recorded counts,
the miss section from the miss rows every metrics file already stores, the map
facts from the library scan. The JSON API (``/api/map``) stays the plain
``data.map_page``.
"""
from __future__ import annotations

import json
import re

from .. import annotations, labels
from ..index import get_library_beatmap

TABS = ("overview", "attempts", "patterns", "notes")

# ------------------------------------------------------------------- grade --

#: lazer's cutoffs (``ScoreProcessor.accuracy_cutoff_*``), highest first
CUTOFFS = ((1.0, "SS"), (0.95, "S"), (0.9, "A"), (0.8, "B"), (0.7, "C"))


#: lazer's rank names -> (letter, silver); X is SS, the H is HD or FL
GAME_RANK = {"XH": ("SS", True), "X": ("SS", False), "SH": ("S", True), "S": ("S", False),
             **{k: (k, False) for k in "ABCDF"}}

#: what a hit is worth in lazer's accuracy (``ScoreProcessor.GetBaseScoreForResult``);
#: bonus spins and ``ignore_*`` count on neither side
WORTH = {"great": 300, "ok": 100, "meh": 50, "miss": 0, "slider_tail_hit": 150,
         "large_tick_hit": 30, "small_tick_hit": 10}


def lazer_accuracy(meta: dict | None) -> float | None:
    """The accuracy on lazer's results screen, slider ticks and ends included.

    From the statistics the game itself wrote into the replay, over the most
    the map allows. None for a replay without them (stable, or digested before
    the score block was read)."""
    got = (meta or {}).get("statistics") or {}
    top = (meta or {}).get("maximum_statistics") or {}
    total = sum(w * (top.get(k) or 0) for k, w in WORTH.items())
    if not total or not got:
        return None
    return sum(w * (got.get(k) or 0) for k, w in WORTH.items()) / total


def grade(run: dict, doc: dict | None = None) -> dict:
    """The rank of a play: ``{"key", "letter", "silver", "est", "lazer"}``.

    ``doc`` is the run's metrics. When the replay carried lazer's score block,
    the letter is the game's own and ``lazer`` its accuracy. Otherwise ``est``
    is true and lazer's rule (cutoffs, one miss caps it at A, silver with HD
    or FL: ``OsuScoreProcessor.RankFromScore``) is applied to the classic
    accuracy the site shows, which can land one grade lower than the game.
    """
    meta = (doc or {}).get("score_meta") or {}
    acc = run.get("accuracy")
    est, lazer = False, lazer_accuracy(meta)
    mods = mod_list(run.get("mod_string"))
    if run.get("failed"):
        key, silver = "F", False
    elif meta.get("rank") in GAME_RANK:
        key, silver = GAME_RANK[meta["rank"]]
    elif acc is None:
        key, silver = None, False
    else:
        est = True
        key = next((k for cut, k in CUTOFFS if acc >= cut), "D")
        if key in ("S", "SS") and run.get("miss"):
            key = "A"
        silver = key in ("S", "SS") and bool({"HD", "FL"} & set(mods))
    return {"key": key, "letter": key or "–", "silver": silver, "est": est, "lazer": lazer}


#: lazer's mod types, for the pill colour (``OsuColour.ForModType``)
MOD_KIND = {**dict.fromkeys(("HR", "SD", "PF", "DT", "NC", "HD", "FL", "BL", "ST", "AC"), "up"),
            **dict.fromkeys(("EZ", "NF", "HT", "DC"), "down"),
            **dict.fromkeys(("RX", "AP", "AT", "CN", "SO"), "auto")}


def mod_list(mod_string) -> list[str]:
    """``"DT+HD"`` -> ``["DT", "HD"]``; no mods -> ``["NM"]``."""
    return [m for m in re.split(r"[+,\s]+", mod_string or "") if m] or ["NM"]


def _counts(run: dict) -> dict:
    try:
        raw = json.loads(run.get("counts_recorded_json") or "{}") or {}
    except (ValueError, TypeError):
        raw = {}
    return {k: raw.get(k) for k in ("300", "100", "50", "miss")}


# ------------------------------------------------------------ miss section --

MIN_MISSES = 10          # pooled misses below this say nothing about a place
POOL_MIN, POOL_MAX = 3, 6
SECTION_S = (10.0, 20.0)  # window length: 12 % of the map, within these bounds
SECTION_MISSES = 5
SECTION_SHARE = 0.35     # of the pooled misses ...
SECTION_LIFT = 2.5       # ... and this many times the section's share of objects


def _misses(doc: dict) -> list[tuple[int, float]]:
    """``(object index, map-time seconds)`` of every miss of one play."""
    rows = ((doc.get("autopsy") or {}).get("misses") or {}).get("rows") or []
    base = doc.get("time_base")
    return [(m["i"], annotations.to_map_time(m["t"], base)) for m in rows
            if isinstance(m.get("i"), int) and m.get("t") is not None]


def _clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def hot_section(recent: list[dict], n_objects: int | None) -> dict | None:
    """Where the misses of the latest plays pile up, or None.

    ``recent`` is metrics documents, newest first. Three plays are pooled, up
    to six when three hold fewer than ``MIN_MISSES`` misses. A section counts
    only when it holds a good share of them, far more than its share of the
    objects, in at least two plays: anything less is a map with misses in it.
    """
    pool: list[list] = []
    for doc in recent[:POOL_MAX]:
        if len(pool) >= POOL_MIN and sum(map(len, pool)) >= MIN_MISSES:
            break
        pool.append(_misses(doc))
    pts = sorted((t, i, k) for k, rows in enumerate(pool) for i, t in rows)
    if len(pts) < MIN_MISSES or not n_objects:
        return None
    span = pts[-1][0] - pts[0][0]
    width = min(SECTION_S[1], max(SECTION_S[0], 0.12 * span))
    best: list = []
    lo = 0
    for hi in range(len(pts)):
        while pts[hi][0] - pts[lo][0] > width:
            lo += 1
        if hi - lo + 1 > len(best):
            best = pts[lo:hi + 1]
    first, last = min(p[1] for p in best), max(p[1] for p in best)
    share = len(best) / len(pts)
    plays = len({p[2] for p in best})
    if (len(best) < SECTION_MISSES or share < SECTION_SHARE
            or share < SECTION_LIFT * (last - first + 1) / n_objects
            or plays < min(2, len(pool))):
        return None
    start, end = best[0][0], best[-1][0]
    return {"start": _clock(start), "end": _clock(max(end, start + 1) + 0.999),
            "first": first, "last": last, "misses": len(best), "pooled": len(pts),
            "plays": len(pool), "objects": last - first + 1}


# ---------------------------------------------------------------- the lead --

def _s(n: int, word: str, plural: str | None = None) -> str:
    return f"{n} {word if n == 1 else plural or word + 's'}"


def lead(page: dict, hot: dict | None, facts: dict | None) -> dict:
    """The one thing to do on this map: ``{"parts": [(text, strong)], "todo",
    "how"}``. The first rule that applies wins, strongest evidence first."""
    attempts, best = page["attempts"], page["best"]
    if not attempts:
        top = max((facts or {}).get("material") or [], key=lambda r: r["share"], default=None)
        parts = [("You have ", False), ("no run on this map", True), (" yet.", False)]
        if top and top["share"]:
            parts.append((f" Most of it is {labels.name(top['id'])}: "
                          f"{top['share'] * 100:.0f}% of the objects.", False))
        return {"parts": parts, "how": None,
                "todo": "Play it once. After the next digest this page opens with "
                        "that run, and every later run is measured against it."}
    normal = [a for a in attempts if a.get("accuracy") is not None
              and not a.get("is_relax") and not a.get("failed")]
    if not normal:
        failed = sum(1 for a in attempts if a.get("failed"))
        if failed:
            what = "Your one run failed" if len(attempts) == 1 else (
                f"All {failed} runs failed" if failed == len(attempts)
                else "Every run was a fail or used Relax")
            return {"parts": [(what, True), (", so there is no completed run to "
                                             "measure from.", False)], "how": None,
                    "todo": "Reach the end once, with No Fail if you need it. A full "
                            "run shows which section costs you the most."}
        return {"parts": [("Only Relax or Autopilot runs", True),
                          (" so far. They say how you aim, not how you tap.", False)],
                "how": None, "todo": "Play it once without them to get a run that counts."}
    if hot:
        where = f"{hot['start']}–{hot['end']}"
        last = "that run" if hot["plays"] == 1 else f"your last {hot['plays']} runs"
        return {"parts": [("Your misses pile up in ", False), ("one place", True),
                          (f": {where}, {hot['misses']} of {hot['pooled']} misses over "
                           f"{last}.", False)],
                "todo": f"Play {where} once at a lower rate and judge only that section, "
                        "then do a normal run. The section row above should drop.",
                "how": f"Misses of {last} pooled ({hot['pooled']}), and the "
                       f"{SECTION_S[0]:.0f} to {SECTION_S[1]:.0f} s stretch with the most of "
                       f"them. It is named only when it holds at least {SECTION_SHARE:.0%} of "
                       f"the misses and {SECTION_LIFT}× its share of the objects "
                       f"(here {_s(hot['objects'], 'object')})."}
    cross = page.get("cross_attempt") or {}
    stable = cross.get("stable_weaknesses") if len(normal) == len(attempts) else None
    if stable:
        row = next(r for r in cross["families"] + cross["shapes"] if r["name"] == stable[0])
        return {"parts": [("The same thing costs you every run: ", False),
                          (labels.name(stable[0]), True),
                          (f". {row['rates'][-1] * 100:.0f}% of them were not a 300 in the "
                           "latest run, clearly worse than the rest of the map.", False)],
                "todo": "Watch those objects on the next run, and leave the rest of the "
                        "map alone. The patterns tab has every run's rate.",
                "how": f"Worse than the run's own rate by half or more in each of "
                       f"{cross['n_attempts']} runs, from at least {row['n'] and min(row['n'])} "
                       "objects a run."}
    if len(normal) == 1:
        parts = [("One completed run", True),
                 (f": {best['accuracy'] * 100:.2f}% with {_s(best['miss'], 'miss', 'misses')}.",
                  False)]
        return {"parts": parts, "how": None,
                "todo": "Play it again. Two runs are enough to see whether the same "
                        "places go wrong."}
    offs = sum(_counts(best).get(k) or 0 for k in ("100", "50"))
    if best["miss"] <= 2:
        return {"parts": [("Misses are nearly gone", True),
                          (f": {best['miss'] or 'none'} in your best run. "
                           f"What is left is {_s(offs, 'hit')} worth less than 300.", False)],
                "todo": "Aim for timing now. Open your best run to see whether you hit "
                        "early or late.", "how": None}
    return {"parts": [("No single place or pattern", True),
                      (" stands out. The misses are spread over the map.", False)],
            "todo": "Play for a steady run instead of one section, or pick an easier map "
                    "of the same kind.",
            "how": f"No 10 to 20 s stretch holds {SECTION_SHARE:.0%} of at least {MIN_MISSES} "
                   "recent misses, and no pattern was clearly worse in every run."}


# --------------------------------------------------------------- map facts --

def facts(conn, page: dict) -> dict | None:
    """Length, BPM, difficulty and material of the map itself (no mods)."""
    row = get_library_beatmap(conn, page["md5"])
    if row is None:
        # not in the library scan: a no-mod run knows the map's own numbers
        run = next((a for a in page["attempts"] if a.get("mod_family") == "NM"
                    and a.get("time_scale") in (None, 1.0)), None)
        if run is None and page["sr"] is None:
            return None
        run = run or {}
        row = {"length_ms": None, "bpm": None, "n_objects": run.get("n_objects_map"),
               **{k: run.get(k) for k in ("cs", "hp", "od", "ar")}}
        material = []
    else:
        row = dict(row)
        jump = [row.get("jump_share"), row.get("bigjump_share")]
        material = [{"id": k, "share": v} for k, v in (
            ("jump", jump[0]), ("bigjump", jump[1]), ("stream", row.get("stream_share")),
            ("dense", row.get("dense_share"))) if v is not None]
    bars = [{"label": k.upper(), "value": row[k], "digits": 1} for k in ("cs", "hp", "od", "ar")
            if row.get(k) is not None]
    if page["sr"] is not None:
        bars.append({"label": "stars", "value": page["sr"], "digits": 2})
    return {"length_s": row["length_ms"] / 1000 if row.get("length_ms") else None,
            "bpm": row.get("bpm"), "objects": row.get("n_objects"), "bars": bars,
            "material": material, "sliders": row.get("slider_ratio")}


def difficulties(conn, page: dict) -> list[dict]:
    """The set's osu! difficulties the index knows, easiest first."""
    bm = page["beatmap"]
    if not bm.get("set_id"):
        return []
    rows = {}
    for table in ("beatmaps", "library_beatmaps"):
        for r in conn.execute(f"SELECT beatmap_md5, version FROM {table} WHERE set_id = ? "
                              "AND COALESCE(mode, 0) = 0", (bm["set_id"],)):
            rows[r["beatmap_md5"]] = r["version"]
    from ..index import map_sr

    out = [{"md5": md5, "version": version or "unnamed", "sr": map_sr(conn, md5),
            "current": md5 == page["md5"]} for md5, version in rows.items()]
    out.sort(key=lambda d: (d["sr"] is None, d["sr"] or 0, d["version"], d["md5"]))
    return out


# -------------------------------------------------------------- the page --

def _compare(run: dict, first: dict, sections: dict) -> list[dict]:
    """first -> this run, one row per number; ``good`` is the direction."""
    rows = [{"label": "accuracy", "a": f"{first['accuracy'] * 100:.2f}",
             "b": f"{run['accuracy'] * 100:.2f}",
             "d": (run["accuracy"] - first["accuracy"]) * 100, "digits": 2, "up": True},
            {"label": "misses", "a": first["miss"], "b": run["miss"],
             "d": run["miss"] - first["miss"], "digits": 0, "up": False}]
    a, b = sections.get(first["run_id"]), sections.get(run["run_id"])
    if a is not None and b is not None:
        rows.append({"label": sections["label"], "a": a, "b": b, "d": b - a,
                     "digits": 0, "up": False})
    for r in rows:
        flat = abs(r["d"]) < 0.005
        r["tone"] = "muted" if flat else ("pos" if (r["d"] > 0) == r["up"] else "neg")
        r["text"] = "=" if flat else f"{r['d']:+.{r['digits']}f}".replace("-", "−")
    return rows


def decorate(page: dict) -> dict:
    """Per-attempt drawing data: number in play order, grade, counts, mods.

    Reads each attempt's metrics for the game's rank; ``page["docs"]`` keeps
    them for ``build``."""
    from .data import _metrics_at

    docs = page["docs"] = {a["run_id"]: _metrics_at(a.get("json_path"))
                           for a in page["attempts"]}
    order = sorted(page["attempts"], key=lambda a: (a.get("played_at") or "",
                                                    a.get("run_id") or ""))
    best = page["best"]
    for i, a in enumerate(order, start=1):
        a["no"] = i
        a["grade"] = grade(a, docs[a["run_id"]])
        a["counts"] = _counts(a)
        a["mods"] = [{"name": m, "kind": MOD_KIND.get(m, "none")}
                     for m in mod_list(a.get("mod_string"))]
        a["is_best"] = best is not None and a is best
    return page


def build(conn, page: dict, run: str | None = None, tab: str | None = None) -> dict:
    """``data.map_page``'s dict plus everything only the page draws."""
    decorate(page)
    attempts = page["attempts"]
    normal = sorted((a for a in attempts if a.get("accuracy") is not None
                     and not a.get("is_relax") and not a.get("failed")),
                    key=lambda a: a["no"])
    docs = page["docs"]
    # an edited map moves the objects, and a run the judge cannot follow
    # misplaces its misses: neither says where on this map you miss
    placed = {a["run_id"]: docs[a["run_id"]] for a in normal
              if docs[a["run_id"]] and a.get("trust_ok")
              and not docs[a["run_id"]].get("map_version_mismatch")}
    page["facts"] = facts(conn, page)
    n_objects = next((a["n_objects_map"] for a in normal if a.get("n_objects_map")), None)
    hot = hot_section(list(reversed(placed.values())), n_objects)
    sections: dict = {}
    if hot:
        sections = {k: sum(1 for i, _t in _misses(d) if hot["first"] <= i <= hot["last"])
                    for k, d in placed.items()}
        sections["label"] = f"at {hot['start']}"
    first_of: dict = {}
    for a in normal:
        first_of.setdefault(a.get("mod_family"), a)
    for a in attempts:
        first = first_of.get(a.get("mod_family"))
        a["versus"] = None
        if a.get("failed"):
            a["note"] = "A failed run is not compared with completed ones."
        elif a.get("is_relax"):
            a["note"] = "The game taps or aims here, so this never counts as your best."
        elif a.get("accuracy") is None:
            a["note"] = "This run has no accuracy to compare."
        elif first is a:
            others = sum(1 for b in normal if b.get("mod_family") == a.get("mod_family")) - 1
            fam = a.get("mod_family") or "NM"
            a["note"] = (f"Your first completed {fam} run. The later ones are measured "
                         "against it." if others else
                         f"Your only completed {fam} run, so there is nothing to compare "
                         "it with yet.")
        else:
            a["note"] = None
            a["versus"] = _compare(a, first, sections)
    page["lead"] = lead(page, hot, page["facts"])
    page["diffs"] = difficulties(conn, page)
    pick = next((a for a in attempts if a["run_id"] == run), None)
    page["picked"] = pick or page["best"] or (
        max(attempts, key=lambda a: a["no"]) if attempts else None)
    page["tab"] = tab if tab in TABS else "overview"
    return page
