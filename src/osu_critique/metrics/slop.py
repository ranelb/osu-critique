"""Map-side features that describe "aim slop": wide snaps, no flow, trivial rhythm.

Nothing here knows what a player thinks of a map. These are plain properties of
the object list, read by :mod:`osu_critique.aimslop` when a per-owner model is
trained and applied; they are stored in ``library_beatmaps.features_json`` under
``slop`` (``library.FEATURE_VERSION`` 4).

Objects are the dicts :func:`io.beatmap.build_objects` produces, after
``add_pattern_labels`` and ``annotate`` (``spacing_r``, ``angle_deg``). Every
value is ``None`` when the map has too few legs to say.
"""
from __future__ import annotations

import math
import statistics as st
from collections import Counter

#: a leg this many circle radii or longer is a "wide snap" (the jump bucket starts above 4)
WIDE_R = 4.0
#: a run of at least this many consecutive wide snaps is a "snap chain"
CHAIN_MIN = 4
#: a back-and-forth turn: the cursor reverses (angle at the object) over a wide leg
PINGPONG_DEG = 150.0
#: a leg within this many degrees of horizontal or vertical is axis-aligned
AXIS_DEG = 12.0
#: legs separated by more than this are a break, not rhythm
MAX_GAP_MS = 2000.0
#: gap histogram bin (ms): a rhythm is "the same gap" within this
GAP_BIN_MS = 6.0
#: a gap value that carries at least this share of all gaps is a rhythm "kind"
GAP_KIND_SHARE = 0.05
#: required cursor speed above this (osu! px/ms) counts as fast
FAST_PX_PER_MS = 1.0


def _share(n, total):
    return round(float(n) / total, 4) if total else None


def _pct(values, pct):
    ordered = sorted(values)
    i = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[i]


def _legs(objs):
    """``(object, dx, dy, dist_px, dt_ms)`` for every leg: previous end -> this head."""
    out = []
    for i in range(1, len(objs)):
        p, o = objs[i - 1], objs[i]
        if o.get("kind") == "Spinner" or p.get("kind") == "Spinner":
            continue
        dx = o["x"] - p.get("end_x", p["x"])
        dy = o["y"] - p.get("end_y", p["y"])
        dt = o["t"] - p.get("end", p["t"])
        out.append((o, dx, dy, math.hypot(dx, dy), dt))
    return out


def snap_chains(spacings) -> tuple[int, int]:
    """``(longest_run, objects_in_chains)`` over a per-leg ``spacing_r`` sequence.

    A run is consecutive legs of at least :data:`WIDE_R`; only runs of
    :data:`CHAIN_MIN` or more count towards the second number.
    """
    longest = in_chain = run = 0
    for s in list(spacings) + [None]:
        if s is not None and s >= WIDE_R:
            run += 1
            continue
        longest = max(longest, run)
        if run >= CHAIN_MIN:
            in_chain += run
        run = 0
    return longest, in_chain


def features(objs, radius) -> dict:
    """The slop feature block of one map."""
    n = len(objs)
    legs = _legs(objs)
    spacing = [o.get("spacing_r") for o in objs[1:]]
    longest, in_chain = snap_chains(spacing)

    speeds = [d / dt for _o, _dx, _dy, d, dt in legs if dt > 0 and dt <= MAX_GAP_MS]
    gaps = [dt for _o, _dx, _dy, _d, dt in legs if 0 < dt <= MAX_GAP_MS]
    bins = Counter(int(round(g / GAP_BIN_MS)) for g in gaps)
    mode_n = max(bins.values()) if bins else 0
    kinds = sum(1 for v in bins.values() if gaps and v / len(gaps) >= GAP_KIND_SHARE)
    cv = (st.pstdev(gaps) / st.fmean(gaps)) if len(gaps) >= 2 and st.fmean(gaps) > 0 else None

    wide = [(dx, dy) for o, dx, dy, d, _dt in legs
            if radius and d / radius >= WIDE_R]
    axis = sum(1 for dx, dy in wide
               if min(abs(math.degrees(math.atan2(abs(dy), abs(dx)))),
                      abs(90.0 - math.degrees(math.atan2(abs(dy), abs(dx))))) <= AXIS_DEG)
    angled = [o for o in objs if o.get("angle_deg") is not None]
    pingpong = sum(1 for o in angled
                   if o["angle_deg"] >= PINGPONG_DEG
                   and (o.get("spacing_r") or 0.0) >= WIDE_R)

    sliders = [o for o in objs if o.get("kind") == "Slider"]
    slider_speed, slider_len_r = [], []
    for o in sliders:
        dur = (o.get("end") or o["t"]) - o["t"]
        path = o.get("slider_path_px") or 0.0
        if dur > 0 and path > 0:
            slider_speed.append(path * (o.get("repeats") or 1) / dur)
            if radius:
                slider_len_r.append(path / radius)

    return {
        "snap_chain_max": longest,
        "snap_chain_share": _share(in_chain, n),
        "speed_p90": round(_pct(speeds, 90), 4) if speeds else None,
        "speed_p95": round(_pct(speeds, 95), 4) if speeds else None,
        "speed_fast_share": _share(sum(1 for s in speeds if s >= FAST_PX_PER_MS), len(speeds)),
        "gap_mode_share": _share(mode_n, len(gaps)),
        "gap_kinds": kinds if gaps else None,
        "gap_cv": round(cv, 4) if cv is not None else None,
        "pingpong_share": _share(pingpong, len(angled)),
        "axis_share": _share(axis, len(wide)),
        "slider_speed_med": (round(st.median(slider_speed), 4) if slider_speed else None),
        "slider_len_r_med": (round(st.median(slider_len_r), 3) if slider_len_r else None),
    }
