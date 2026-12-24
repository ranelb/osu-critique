"""High-level analysis: replay + map -> metrics dict (JSON-serialisable).

``analyze()`` is the package's core API. It ports the validated pipeline:
frame building (time-sorted), press detection, press-order (osu!-style) assignment,
OD-window classification, time-scale auto-calibration (some lazer exports and
mod flags are misleading), pattern/region/quarter/stream/tapping stats, and
version/failed-play sanity flags.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys

import numpy as np

import slider as _slider  # noqa: F401  (re-exported for convenience; used by circle_radius)

from .io.beatmap import (build_objects, circle_radius, cs_for, load_beatmap,
                         mod_scale, mod_string, od_for, od_windows, rate_label)
from .io.replay import (build_frames, cursor_at, find_presses, load_replay,
                        read_score_meta)
from .metrics.assignment import MISS_WINDOW_MS, judge
from .metrics.aim import build_aim
from .metrics.autopsy import build as build_autopsy
from .metrics.breakdown import build as build_breakdown
from .metrics.patterns import add_pattern_labels, pattern_stats
from .metrics.profile import build_profile, primary_target
from .metrics.sequences import build as build_sequences
from .metrics.sequences import console_lines as sequence_lines
from .metrics import class_miss, classes as pattern_classes
from .metrics.difficulty import attach_section_strains, section_strains
from .metrics.sliders import annotate as annotate_sliders
from .metrics.structure import SCHEMA_VERSION, annotate, beat_at_fn, object_records
from .metrics.sections import quarter_stats, region_stats
from .metrics.streams import stream_stats, summarise as summarise_streams
from .metrics.tapping import key_usage, tapping_stats
from .config import outdir as _default_outdir


def count_distance(detected, recorded):
    """Weighted L1 over the whole count vector (300/100/50/miss).

    Calibration used to score a candidate time scale on |miss delta| alone, which
    a wrong scale can match by luck while mis-splitting the 300s and 100s: the
    four counts always sum to the judged total, so every 300 that should have
    been a 100 hides a compensating error somewhere else.
    """
    return (2.0 * abs(detected["miss"] - recorded["miss"])
            + 1.0 * abs(detected["100"] - recorded["100"])
            + 1.0 * abs(detected["50"] - recorded["50"])
            + 0.5 * abs(detected["300"] - recorded["300"]))


def failed_object_count(replay, meta, judged, total):
    """Return a map-order prefix length, or None for a completed replay.

    The header counts one judgement per head. Frames can continue after death
    and life samples are optional. A rank resolves even a last-object fail.
    Keep the old two-object allowance for ambiguous legacy headers.
    """
    rank = (meta or {}).get("rank")
    if rank == "F":
        return min(judged, total)
    if rank or replay.no_fail:
        return None
    life = replay.life_bar_graph
    if judged < total - 2 or (judged < total and life and life[-1][1] == 0):
        return judged
    return None


def played_objects(objs, limit, meta, last_frame):
    """Return the objects to judge and whether their timing looks inconsistent."""
    # A recorded F explains an early end. For inferred failures keep the
    # whole-map version check, since a different map can also look short.
    played = objs if limit is None else objs[:limit]
    expected = played if (meta or {}).get("rank") == "F" else objs
    return played, bool(expected) and expected[-1]["t"] > last_frame + 1000


def build_trust(detected, recorded, scale, mod_scale_value, judged,
                map_version_mismatch, failed_play, relax=False):
    """How far the judgement can be trusted on this play.

    When the count vector disagrees with the game, the per-object analysis is
    still informative but every pattern/miss number is approximate, and every
    consumer (report, coach, the agent skill) must say so instead of presenting
    it as fact.
    """
    deltas = {k: detected[k] - recorded[k] for k in ("300", "100", "50", "miss")}
    abs_total = sum(abs(v) for v in deltas.values())
    miss_tol = max(3.0, 0.02 * judged)
    total_tol = max(5.0, 0.05 * judged)
    within = abs(deltas["miss"]) <= miss_tol and abs_total <= total_tol
    notes = []
    if not within:
        notes.append(f"judgement differs from the game on {abs_total} of {judged} "
                     f"objects (miss {deltas['miss']:+d})")
    if map_version_mismatch:
        notes.append("replay ends before the map does or the map version differs")
    if failed_play:
        notes.append("failed play - only the played part is analysed, with an approximate boundary")
    if relax:
        notes.append("relax/autopilot: the game taps, so press-time aim is not "
                     "meaningful - read the cursor-arrival aim block (aim_mode) "
                     "instead")
    return {
        "count_deltas": deltas,
        "abs_delta_total": abs_total,
        "abs_delta_pct": 100.0 * abs_total / max(1, judged),
        "judged": judged,
        "miss_tolerance": miss_tol,
        "total_tolerance": total_tol,
        "within_tolerance": bool(within),
        "calibrated_scale": scale,
        "mod_scale": mod_scale_value,
        "scale_overridden": bool(scale != mod_scale_value),
        "trustworthy": bool(judged and within and not map_version_mismatch),
        "notes": notes,
    }


def _time_base_note(scale, player_scale, factor, w300, rate=None):
    """Say, in words, which clock the milliseconds in this file are in.

    Some exports store frames in one clock while the score claims another (a DT
    replay whose frames are in map time), so the same hit window is two different
    numbers depending on who is reading it. Everything in the metrics is the
    *frames'* base unless it says "player"; only the map profile converts.

    ``player_scale`` comes from the lazer score block when it has one, so a
    custom DT at 1.2x is described as 1.2x, not as the legacy 1.5x flag.
    """
    if abs(factor - 1.0) < 1e-9:
        return None
    claim = rate or ("DT" if player_scale < scale else "HT")
    return (f"the replay is {claim} but its frames are in another clock: every "
            f"ms here is the frames' base unless it says 'player'. The 300-window "
            f"is {w300:.0f} ms of frames = {w300 * factor:.0f} ms of real play "
            f"(x{factor:.3f}); metrics.profile is already player time.")


def slider_truth(score_meta, slider_block):
    """Aggregate slider ground truth from the lazer score-info block.

    ``maximum_statistics.slider_tail_hit`` is the number of slider tails the map
    offered and ``statistics.slider_tail_hit`` the number hit, which makes the
    existing frame-based tail measurement comparable per play. The other
    categories are kept raw on purpose: lazer's tick names do not map 1:1 to
    ticks/repeats, and pretending they do would be a new unvalidated model.
    """
    if not score_meta:
        return None
    stats = score_meta.get("statistics") or {}
    maximum = score_meta.get("maximum_statistics") or {}
    if not stats or not maximum:
        return None
    total = maximum.get("slider_tail_hit")
    hit = stats.get("slider_tail_hit")
    measured = slider_block or {}
    categories = {}
    for key in sorted(set(stats) | set(maximum)):
        categories[key] = {"hit": stats.get(key),
                           "maximum": maximum.get(key)}
    return {
        "tail_total": total,
        "tail_hit": hit,
        "tail_missed": (total - hit)
        if isinstance(total, (int, float)) and isinstance(hit, (int, float)) else None,
        "measured_tail_off": measured.get("tail_off"),
        "categories": categories,
        "source": "lazer score-info statistics / maximum_statistics",
        "note": ("aggregate per-play category counts, not per-object results; "
                 "use the tail row to calibrate metrics.sliders"),
    }


MAX_CURSOR_SPEED = 50.0     # px/ms; above this it is an export artefact, not a flick


def aim_velocity(pairs, min_n=8):
    """Aim error (circle radii) conditioned on how fast the cursor was moving.

    The static thresholds ("0.30-0.45r is good") ignore that a 9r flick and a 1r
    nudge are not the same task. Fitting error against cursor speed gives a
    slope: shallow means precision holds as speed rises (a strong aim ceiling),
    steep means it collapses under movement. cursor_speed was already computed
    per object and then thrown away before this existed.
    """
    pts = [(v, a) for v, a in pairs
           if v is not None and a is not None and np.isfinite(v) and np.isfinite(a)
           and 0.0 <= v <= MAX_CURSOR_SPEED]
    if len(pts) < min_n:
        return {"n": len(pts), "slope_r_per_px_ms": None, "r2": None, "bins": []}
    v = np.array([p[0] for p in pts], dtype=float)
    a = np.array([p[1] for p in pts], dtype=float)
    # closed-form least squares: no LAPACK, and it cannot blow up on the huge
    # speeds a dropped-frame export can produce
    v_bar, a_bar = float(v.mean()), float(a.mean())
    dv = v - v_bar
    var = float((dv ** 2).mean())
    if var <= 0.0:
        return {"n": len(pts), "slope_r_per_px_ms": None, "r2": None, "bins": []}
    slope = float((dv * (a - a_bar)).mean()) / var
    pred = a_bar + slope * dv
    ss_res = float(((a - pred) ** 2).sum())
    ss_tot = float(((a - a_bar) ** 2).sum())
    edges = np.percentile(v, [0, 25, 50, 75, 100])
    bins = []
    for i in range(4):
        sel = (v >= edges[i]) & (v <= edges[i + 1])
        in_bin = a[sel]
        bins.append({"v_lo": round(float(edges[i]), 3),
                     "v_hi": round(float(edges[i + 1]), 3),
                     "n": int(sel.sum()),
                     "mean_aim_r": (round(float(in_bin.mean()), 3)
                                    if len(in_bin) else None)})
    return {"n": len(pts), "slope_r_per_px_ms": float(slope),
            "r2": (1.0 - ss_res / ss_tot) if ss_tot > 0 else None, "bins": bins}


def analyze(replay_path, map_path, tag="run", do_charts=False,
            outdir=None, hit_tol=1.0, console=True, write_objects=True,
            write_aim=True, write_autopsy=True, guard=None):
    """Analyze one replay against its map; returns the metrics dict.

    Writes ``{outdir}/{tag}_metrics.json`` and, if ``do_charts``, PNG charts
    (``{tag}_charts.png`` plus, when the aim block is computed,
    ``{tag}_aim.png``).
    """
    outdir = outdir or _default_outdir()

    r = load_replay(replay_path)
    score_meta = read_score_meta(replay_path)
    bm = load_beatmap(map_path)
    with open(map_path, "rb") as fh:
        beatmap_md5 = hashlib.md5(fh.read()).hexdigest()
    r.beatmap = bm  # enables .hits/.accuracy (needs OD)

    # hard input bounds: fail fast instead of materializing absurd sizes
    if len(bm.hit_objects()) > 100_000:
        raise RuntimeError(f"map has {len(bm.hit_objects())} objects "
                           "(> 100k) — refusing to analyze")
    frames = build_frames(r)
    if len(frames) > 2_000_000:
        raise RuntimeError(f"replay has {len(frames)} frames (> 2M) — "
                           "refusing to analyze")
    times = np.array([f[0] for f in frames])
    presses = find_presses(frames)
    press_times = [p[0] for p in presses]
    # windows and geometry come from the mod-adjusted difficulty: HR tightens
    # CS/OD (and reflects the playfield in build_objects), EZ loosens them
    player_scale = mod_scale(r, score_meta)
    od = od_for(bm, r)
    radius = circle_radius(cs_for(bm, r))

    recorded = {"300": r.count_300, "100": r.count_100,
                "50": r.count_50, "miss": r.count_miss}
    played_at = getattr(r, "timestamp", None)
    played_at = played_at.isoformat() if hasattr(played_at, "isoformat") else (
        str(played_at) if played_at else None)
    replay_md5 = getattr(r, "replay_md5", None) or None
    judged_total = sum(recorded.values())
    n_map_objects = len(bm.hit_objects())

    limit = failed_object_count(r, score_meta, judged_total, n_map_objects)
    failed_play = limit is not None

    last_frame_t = float(times[-1]) if len(times) else 0.0
    # Calibrate on the same prefix at every scale. Losing candidates
    # are dropped immediately so only one full result set is ever retained.
    candidates = [player_scale, 1.0]
    best = None
    for scale in dict.fromkeys(candidates):  # dedupe, keep order
        objs = build_objects(bm, scale, hard_rock=r.hard_rock)
        w300, w100, w50 = od_windows(od, scale)
        objs, mismatch = played_objects(objs, limit, score_meta, last_frame_t)
        candidate_presses = presses
        candidate_times = press_times
        if failed_play:
            end = objs[-1]["t"] + w50 if objs else 0
            candidate_presses = [p for p in presses if p[0] <= end] if objs else []
            candidate_times = press_times[:len(candidate_presses)]
        search = MISS_WINDOW_MS * scale
        results, detected, whiffed = judge(objs, frames, times, candidate_presses,
                                           candidate_times, w300, w100, w50,
                                           radius, search, hit_tol,
                                           spinner_od=od, scale=scale,
                                           **({"guard": guard} if guard is not None else {}))
        badness = count_distance(detected, recorded)
        cand = {"mismatch": mismatch, "presses": candidate_presses,
                "scale": scale, "objs": objs, "results": results,
                "detected": detected, "whiffed": whiffed, "badness": badness,
                "w300": w300, "w100": w100, "w50": w50}
        if best is None or badness < best["badness"]:
            if best is not None:
                del best  # free the previous best before replacing it
            best = cand
        else:
            del cand  # losing candidate: release immediately
    objs, results, detected, whiff_info = (best["objs"], best["results"],
                                           best["detected"], best["whiffed"])
    whiffed_presses = whiff_info["n"]
    scale = best["scale"]
    presses = best["presses"]
    map_version_mismatch = best["mismatch"]
    w300, w100, w50 = best["w300"], best["w100"], best["w50"]
    del best
    if scale != player_scale:
        print(f"!! calibrated time scale: mod-scale {player_scale:.3f} -> {scale:.3f} "
              f"(mod flag may be misleading)", file=sys.stderr)

    if failed_play and r.beatmap_md5 and r.beatmap_md5 != beatmap_md5:
        map_version_mismatch = True

    trust = build_trust(detected, recorded, scale, player_scale, judged_total,
                        map_version_mismatch, failed_play,
                        relax=bool(getattr(r, "relax", False)))
    if score_meta:
        if score_meta.get("paused"):
            pauses = score_meta.get("pauses_ms") or []
            trust["notes"].append(
                f"paused {len(pauses)} time(s) ({', '.join(f'{p / 1000:.1f}s' for p in pauses[:3])}"
                f"{'…' if len(pauses) > 3 else ''}); "
                "sections/quarters are wall-clock and include the pause")
        speed = score_meta.get("speed_change")
        if speed and abs(speed - 1.5) > 1e-6 and abs(speed - 0.75) > 1e-6:
            trust["notes"].append(
                f"lazer score info: rate mod at {speed:.2f}x (player time from the "
                "score block, not the legacy DT flag)")
        trust["rate_source"] = ("lazer score info" if score_meta.get("speed_change")
                                else "legacy mod flag")

    # --- metrics ---
    hits = [x for x in results if x["result"] != "miss" and x["error"] is not None]
    errs = np.array([x["error"] for x in hits])
    aims = np.array([x["aim"] for x in hits if x["aim"] is not None])
    aim_speed = aim_velocity([(x["cursor_speed"], x["aim"] / radius) for x in hits
                              if x["aim"] is not None])
    acc = float(r.accuracy) if judged_total and hasattr(r, "accuracy") else None
    ur = float(np.std(errs) * 10) if len(errs) else None

    add_pattern_labels(results, radius)
    # rhythm/geometry/difficulty per object: the frozen schema Tier 1 buckets
    custom_rate = bool(score_meta and score_meta.get("speed_change") and
                       abs(score_meta["speed_change"] - 1.5) > 1e-6 and
                       abs(score_meta["speed_change"] - 0.75) > 1e-6)
    annotate(results, bm, radius, scale,
             strain_mods={"easy": r.easy, "hard_rock": r.hard_rock,
                          "double_time": (not custom_rate
                                          and player_scale == 2.0 / 3.0),
                          "half_time": (not custom_rate
                                        and player_scale == 4.0 / 3.0)},
             bpm_scale=player_scale)
    # what each object is (shape / walk / curve / leg descriptors): map-side, in the
    # clock and radius the player actually had
    pattern_classes.label(results, radius, beat_at_fn(bm, scale))
    patterns = pattern_stats(results)
    # rows are in calibrated time; the player's time base is the mod scale, so
    # when calibration overrides a mod flag every ms in the profile is converted
    # rows are in the frames' clock; the player's clock is the mod scale. They
    # differ exactly when calibration overrode a misleading mod flag, and every
    # ms in this file is the former unless a consumer says otherwise.
    time_factor = (player_scale / scale) if scale else 1.0
    profile = build_profile(results, bm, scale,
                            windows={"300": w300, "100": w100, "50": w50},
                            radius=radius, time_factor=time_factor)
    regions = region_stats(results)
    quarters = quarter_stats(results, include_last=failed_play)

    slider_block = annotate_sliders(results, bm.hit_objects()[:limit], frames,
                                    times, radius, scale,
                                    cursor_at=lambda t: cursor_at(frames, times, t))
    segs = stream_stats(results)
    tap = tapping_stats(results)
    keys = key_usage(results)

    is_relax = bool(getattr(r, "relax", False) or getattr(r, "auto_pilot", False))
    # per-class miss rates, controlled for rosu-pp's section strain when the extra is there
    if is_relax:
        class_block = class_miss.build(results, unavailable="Relax/Autopilot: taps (and so "
                                       "judged misses) are not the player's")
    else:
        hr_ez = "HR" if r.hard_rock else ("EZ" if r.easy else "")
        attach_section_strains(results, section_strains(map_path, 1.0 / scale, hr_ez))
        class_block = class_miss.build(results, len(results))
    aim_block, aim_rows = (build_aim(objs, frames, times, radius,
                                     is_relax=is_relax)
                           if write_aim else (None, None))
    autopsy_block = (build_autopsy(objs, results, frames, times, radius,
                                   aim_rows=aim_rows, presses=presses, w50=w50,
                                   is_relax=is_relax)
                     if write_autopsy else None)
    sequences = build_sequences(results)
    # Lazer maximum_statistics includes tails beyond the fail.
    truth = None if failed_play else slider_truth(score_meta, slider_block)
    records = object_records(results, radius)

    metrics = {
        "schema_version": SCHEMA_VERSION,
        "tag": tag,
        "beatmap_md5": beatmap_md5,
        "replay_md5": replay_md5,
        "played_at": played_at,
        "player": r.player_name,
        "map": f"{bm.title} [{bm.version}]",
        "mods": {"DT": r.double_time, "HT": r.half_time, "HD": r.hidden,
                 "HR": r.hard_rock, "NF": r.no_fail, "FL": r.flashlight,
                 "EZ": r.easy, "RX": bool(getattr(r, "relax", False)),
                 "AP": bool(getattr(r, "auto_pilot", False))},
        "mod_string": mod_string(r),
        "score_meta": score_meta,
        "time_scale": scale,
        "windows_ms": {"300": w300, "100": w100, "50": w50},
        "time_base": {
            "overridden": bool(scale != player_scale),
            "rows_scale": scale,
            "player_scale": player_scale,
            "rows_to_player": time_factor,
            "windows_ms_player": {"300": w300 * time_factor,
                                  "100": w100 * time_factor,
                                  "50": w50 * time_factor},
            "note": _time_base_note(scale, player_scale, time_factor, w300,
                                    rate=rate_label(r, score_meta)),
        },
        "difficulty": {"CS": cs_for(bm, r),
                       "AR": bm.ar(easy=r.easy, hard_rock=r.hard_rock),
                       "OD": od, "HP": bm.hp()},
        "counts_recorded": recorded,
        "counts_detected": detected,
        "trust": trust,
        "profile": profile,
        "aim_mode": aim_block,
        "autopsy": autopsy_block,
        "map_version_mismatch": map_version_mismatch,
        "failed_play": failed_play,
        "n_objects_map": n_map_objects,
        "whiffed_presses": whiffed_presses,
        "whiffs": whiff_info,
        "accuracy": acc,
        "max_combo": r.max_combo,
        "full_combo": r.full_combo,
        "n_objects": len(results),
        "hit_error_ms": {"mean": float(np.mean(errs)) if len(errs) else None,
                         "std": float(np.std(errs)) if len(errs) else None,
                         "p10": float(np.percentile(errs, 10)) if len(errs) else None,
                         "p90": float(np.percentile(errs, 90)) if len(errs) else None,
                         "abs_mean": float(np.mean(np.abs(errs))) if len(errs) else None},
        "ur": ur,
        "ur_pct_of_300_window": (float(ur / 10.0 / w300 * 100.0)
                                 if ur is not None else None),
        "early_pct": float(np.mean(errs < 0)) if len(errs) else None,
        "aim_px": {"mean": float(np.mean(aims)) if len(aims) else None,
                   "p90": float(np.percentile(aims, 90)) if len(aims) else None,
                   "mean_norm": float(np.mean(aims) / radius) if len(aims) else None},
        "aim_vs_speed": aim_speed,
        "key_usage": keys,
        "spacing_radius": radius,
        "patterns": {p: {"n": d["n"], "miss_rate": d["miss"] / d["n"],
                         "miss": d["miss"],
                         "mean_err": float(np.mean(d["errs"])) if d["errs"] else None,
                         "std_err": float(np.std(d["errs"])) if d["errs"] else None}
                     for p, d in patterns.items()},
        "regions": {q: {"n": d["n"], "miss_rate": d["miss"] / d["n"] if d["n"] else None,
                        "miss": d["miss"],
                        "mean_aim": float(np.mean(d["aims"])) if d["aims"] else None}
                    for q, d in regions.items()},
        "quarters": quarters,
        "sliders": slider_block,
        "slider_truth": truth,
        "sequences": sequences,
        "spinners": {"n": sum(1 for x in results if x["kind"] == "Spinner")},
        "streams": {"n_segments": len(segs), "segments": segs,
                    **summarise_streams(segs)},
        "breakdown": build_breakdown(records),
        "tapping": tap,
        "class_miss": class_block,
    }

    if failed_play:
        metrics["played_only"] = True

    outdir = os.fspath(outdir)
    os.makedirs(outdir, exist_ok=True)
    out_json = os.path.join(outdir, f"{tag}_metrics.json")
    with open(out_json, "w") as f:
        json.dump(metrics, f, indent=2, default=float)

    out_objects = None
    if write_objects:
        out_objects = os.path.join(outdir, f"{tag}_objects.json")
        with open(out_objects, "w") as f:
            json.dump({"schema_version": SCHEMA_VERSION, "tag": tag,
                       "player": r.player_name, "map": metrics["map"],
                       "beatmap_md5": beatmap_md5,
                       "mod_string": metrics["mod_string"],
                       "counts_recorded": recorded, "counts_detected": detected,
                       "trust": trust, "objects": records},
                      # compact: this is the bulk of out/ (a long map runs to MBs)
                      # and only programs read it
                      f, separators=(",", ":"), allow_nan=False)

    # derived index: a projection of what was just written. Best-effort by
    # design -- a locked or read-only index must never lose an analysis.
    from .index import index_run
    index_run(metrics, out_json, objects_path=out_objects,
              replay_path=replay_path, map_path=map_path, outdir=outdir)

    if do_charts and len(errs):
        from .charts import render_charts
        render_charts(results, errs, aims, w300, w100, w50, ur, radius, tag, outdir)
    if do_charts and aim_rows:
        from .charts import render_aim_charts
        render_aim_charts(aim_rows, radius, aim_block["window_ms"], tag, outdir,
                          title=f"{metrics['map']} [{metrics['mod_string']}]")
        from .charts import render_worst_windows
        render_worst_windows(aim_rows, objs, frames, times, radius, tag, outdir,
                             title=f"{metrics['map']} [{metrics['mod_string']}]")

    if console:
        console_summary(metrics, out_json, out_objects)
    return metrics


def console_summary(metrics, out_json=None, out_objects=None):
    """Human-readable summary of a metrics dict (mirrors the original CLI output)."""
    acc = metrics["accuracy"]
    ur = metrics["ur"]
    recorded = metrics["counts_recorded"]
    detected = metrics["counts_detected"]
    tap = metrics["tapping"]
    key_usage = metrics["key_usage"]
    stream_stats = metrics["streams"]["segments"]

    print(f"=== {metrics['map']} ({metrics['tag']}) ===")
    print(f"player={metrics['player']} mods={[k for k, v in metrics['mods'].items() if v]}")
    if metrics.get("map_version_mismatch"):
        print("!! WARNING: replay ends before map's last object (failed play or version mismatch)", file=sys.stderr)
    acc_text = f"{acc:.2%}" if acc is not None else "n/a"
    print(f"acc={acc_text} max_combo={metrics['max_combo']}  |  recorded 300/100/50/miss={recorded}  detected={detected}")
    tr = metrics.get("trust") or {}
    if metrics.get("failed_play"):
        print("  ! failed play - only the played part is analysed")
    if tr and not tr.get("trustworthy", True) and tr["abs_delta_total"]:
        print(f"  ! distrust: judgement differs from the game on {tr['abs_delta_total']} "
              f"of {tr['judged']} objects (miss {tr['count_deltas']['miss']:+d}) - "
              f"per-pattern numbers are approximate")
    tb = metrics.get("time_base") or {}
    if tb.get("note"):
        print(f"  ! time base: {tb['note']}")
    sm = metrics.get("score_meta") or {}
    if sm.get("online_id") is not None:
        rate = sm.get("speed_change")
        extra = []
        if rate and abs(rate - 1.5) > 1e-6 and abs(rate - 0.75) > 1e-6:
            extra.append(f"rate {rate:.2f}x")
        if sm.get("paused"):
            extra.append(f"paused {len(sm.get('pauses_ms') or [])}x")
        print(f"  score info: online {sm['online_id']}"
              + (f" ({', '.join(extra)})" if extra else ""))
    truth = metrics.get("slider_truth") or {}
    if truth.get("tail_total") is not None:
        print(f"  slider truth (lazer): tails {truth.get('tail_hit')}/{truth.get('tail_total')} "
              f"= {truth.get('tail_missed')} missed; frame model says "
              f"{truth.get('measured_tail_off')} tail_off")
    print(f"whiffed presses (hit nothing): {metrics['whiffed_presses']}")
    w = metrics.get("whiffs") or {}
    if w.get("n"):
        print(f"  whiff causes: mash {w['mash']}  off_target {w['off_target']} "
              f"(mean {(w['off_target_mean_r'] or 0):.1f}r)  slider_head {w['slider_head']}  "
              f"lost {w['lost']}  after_end {w['after_end']}")
    if ur:
        h = metrics["hit_error_ms"]
        print(f"UR={ur:.1f}  mean_err={h['mean']:+.1f}ms  std={h['std']:.1f}ms  early={metrics['early_pct']:.0%}")
        ur_pct = metrics.get("ur_pct_of_300_window")
        if ur_pct is not None:
            base = ""
            tb = metrics.get("time_base") or {}
            if tb.get("overridden"):
                base = (f" [frames' base; the player felt "
                        f"{tb['windows_ms_player']['300']:.0f}ms]")
            print(f"  timing std is {ur_pct:.0f}% of the 300-window "
                  f"({metrics['windows_ms']['300']:.0f}ms at OD "
                  f"{metrics['difficulty']['OD']:.1f})" + base)
    aim = metrics["aim_px"]
    if aim["mean"] is not None:
        print(f"aim: mean={aim['mean']:.1f}px ({aim['mean_norm']:.2f}r) p90={aim['p90']:.1f}px")
    am = metrics.get("aim_mode") or {}
    if am.get("n"):
        d = am["distance_at_note_r"]
        ca = am["closest_approach_r"]
        pk = am["peak_offset_ms"]
        rn = am["reached_not_on_time"]
        print(f"aim (cursor arrival, n={am['n']}): at the note {d['mean']:.2f}r "
              f"(inside {d['inside_pct']:.0f}%) | closest {ca['median']:.2f}r | "
              f"peak {pk['median']:+.0f}ms | reached not on time {rn['pct']:.0f}%")
        if am.get("ceiling"):
            print("  ceiling (px/ms -> r at the note): "
                  + "  ".join(f"{b['v_lo']:.1f}-{b['v_hi']:.1f} {b['mean_r']:.2f}"
                              for b in am["ceiling"]))
    au = metrics.get("autopsy") or {}
    if au.get("shapes"):
        from .metrics.autopsy import console_lines
        for line in console_lines(au):
            print(line)
    print("patterns:")
    for p, d in sorted(metrics["patterns"].items(), key=lambda kv: -kv[1]["n"]):
        print(f"  {p:8s} n={d['n']:4d} miss={d['miss']:3d} ({d['miss_rate']:.1%})  "
              f"err={('%.1f' % d['mean_err']) if d['mean_err'] is not None else '--':>6}ms "
              f"std={('%.1f' % d['std_err']) if d['std_err'] is not None else '--'}")
    for line in sequence_lines(metrics.get("sequences")):
        print(line)
    print("regions:")
    for q, d in metrics["regions"].items():
        rate = f"{d['miss_rate']:.1%}" if d["miss_rate"] is not None else "--"
        mean_aim = f"{d['mean_aim']:.1f}px" if d["mean_aim"] is not None else "--"
        print(f"  {q} n={d['n']:4d} miss={d['miss']:3d} ({rate})  mean_aim={mean_aim}")
    print("quarters (miss / mean_err / std):")
    for k, q in enumerate(metrics["quarters"]):
        print(f"  Q{k + 1} n={q['n']:3d} miss={q['miss']:3d} "
              f"err={q['mean_err'] and round(q['mean_err'], 1)}ms std={q['std_err'] and round(q['std_err'], 1)}ms")
    print(f"keys: {key_usage}  |  same-key adjacencies: {tap['same_key_pct']:.0%} (alt_ratio {tap['alt_ratio']:.0%})")
    st_sum = metrics["streams"]
    print(f"streams: {len(stream_stats)} runs, "
          f"{st_sum.get('notes', sum(s['n'] for s in stream_stats))} notes, "
          f"{st_sum.get('misses', sum(s['miss'] for s in stream_stats))} misses"
          + (f" | gap {st_sum['gap_ms_median']:.0f}ms, {st_sum['notes_per_s_p50']:.1f} n/s"
             f" at {st_sum['velocity_r_ms_p50']:.3f} r/ms (median run)"
             if st_sum.get("gap_ms_median") is not None
             and st_sum.get("notes_per_s_p50") is not None
             and st_sum.get("velocity_r_ms_p50") is not None else ""))
    for s in sorted(stream_stats, key=lambda s: -(s["std_err"] or 0))[:3]:
        material = ""
        if s.get("gap_ms"):
            kinds = "+".join(f"{k[0]}{v}" for k, v in (s.get("kinds") or {}).items())
            material = (f" {kinds} {round(s['gap_ms'])}ms "
                        f"{round(s['notes_per_s'], 1) if s.get('notes_per_s') else '-'}n/s")
        print(f"  t={s['t_start']:.0f}-{s['t_end']:.0f}ms n={s['n']} miss={s['miss']} "
              f"std={s['std_err'] and round(s['std_err'], 1)}ms "
              f"alt={s['alt_ratio']:.0%}{material}")
    prof = metrics.get("profile") or {}
    rate = prof.get("rate") or {}
    if rate.get("note_gap_ms", {}).get("p10"):
        bpm, gap = rate["effective_bpm"], rate["note_gap_ms"]
        win = rate.get("gap_vs_300_window") or {}
        player = " (player time)" if tb.get("overridden") else ""
        print(f"profile: {bpm['median']:.0f} bpm effective ({bpm['min']:.0f}-{bpm['max']:.0f}) | real note gap "
              f"p10 {gap['p10']:.0f} / median {gap['median']:.0f} / p90 {gap['p90']:.0f} ms{player}"
              + (f" | tightest gaps {win['p10_ratio']:.1f}x the 300-window" if win.get("p10_ratio") else ""))
    comp = [f for f in prof.get("composition", []) if f["reported"]]
    if comp:
        print("  composition (share, hit rate) - n >= 10 only:")
        for f in sorted(comp, key=lambda f: -f["non300_rate"])[:6]:
            print(f"     {f['family']:26s} {f['share']*100:5.1f}%  n={f['n']:4d}  non-300 {f['non300_rate']*100:5.1f}%"
                  + (f"  err {f['mean_err_ms']:+.1f}ms" if f["mean_err_ms"] is not None else ""))
    stam = prof.get("stamina") or {}
    if stam.get("peak_notes_per_second"):
        run = stam.get("longest_sustained") or {}
        print(f"  stamina: peak {stam['peak_notes_per_second']:.1f} n/s, {stam['seconds_above_6nps']:.0f}s above 6 n/s"
              + (f", longest run {run['notes']} notes (~{run['seconds']:.0f}s)" if run else "")
              + (f", {len(stam['breaks'])} break(s)" if stam.get("breaks") else ""))
    ch = prof.get("chains") or {}
    if ch.get("n_chains"):
        pos = " ".join(f"{p['notes']}:{p['non300_rate']*100:.0f}%" for p in ch["by_position"])
        print(f"  chains: {ch['n_chains']} runs / {ch['notes']} notes, non-300 by position {pos}")
    for tf in (prof.get("timing_by_family") or [])[:3]:
        print(f"  timing {tf['family']:24s} bias {tf['bias_ms']:+6.1f}ms (n={tf['n']})")
    if prof.get("context"):
        print("  context: " + " | ".join(f"{c['after']} {c['non300_rate']*100:.1f}% (n={c['n']})"
                                         for c in prof["context"]))
    if out_json:
        print(f"json: {out_json}")
    if out_objects:
        print(f"objects: {out_objects}")
