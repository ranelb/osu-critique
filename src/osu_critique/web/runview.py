"""What the run page draws on top of ``data.run_page``.

Wording and drawing data only, like ``mapview`` for the map page: the lead
sentence, the comparison with the player's best run on the map, and the strip
of attempts the page can switch between in place. No new metric.
"""
from __future__ import annotations

import json

from .. import index, labels
from ..metrics.profile import primary_target
from . import boards, mapview
from .mapview import _s

TABS = ("overview", "misses", "answer", "report", "notes")

#: a mean offset below this is noise next to a normal spread
OFFSET_MS = 6.0


def _attempts(conn, run: dict) -> list[dict]:
    """The same player's runs on this map, oldest first, this one included."""
    from .data import _decorate_run, _row_dict

    md5, rows = run.get("beatmap_md5"), []
    if md5:
        rows = [_decorate_run(_row_dict(r)) for r in index.runs_for_map(
            conn, md5, order="played_at", player=run.get("player"))
            if r["player"] == run.get("player")]
    # a duplicate export is hidden from the list, but its own page still opens
    if run["run_id"] not in {r["run_id"] for r in rows}:
        rows.append(run)
    rows.sort(key=lambda a: (a.get("played_at") or "", a.get("run_id") or ""))
    return rows


def _counts_as_play(a: dict) -> bool:
    return (a.get("accuracy") is not None and not a.get("is_relax")
            and not a.get("failed"))


def _versus(run: dict, attempts: list[dict]) -> dict:
    """This run next to the best other one with the same mods."""
    family = run.get("mod_family") or "NM"
    out = {"rows": None, "other": None, "title": "compared"}
    if run.get("failed"):
        return {**out, "note": "A failed run is not compared with completed ones."}
    if run.get("is_relax"):
        return {**out, "note": "The game taps or aims here, so this run is not "
                               "compared with the others."}
    if run.get("accuracy") is None:
        return {**out, "note": "This run has no accuracy to compare."}
    others = [a for a in attempts if a is not run and _counts_as_play(a)
              and (a.get("mod_family") or "NM") == family]
    if not others:
        only = len(attempts) == 1
        return {**out, "note": "Your only run on this map. Play it again and this shows "
                               "what changed." if only else
                               f"Your only completed {family} run here, so there is "
                               "nothing like it to compare with."}
    ref = max(others, key=lambda a: a["accuracy"])
    ur = {}
    if ref.get("ur") is not None and run.get("ur") is not None:
        ur = {"label": "UR", ref["run_id"]: round(ref["ur"]), run["run_id"]: round(run["ur"])}
    ahead = run["accuracy"] >= ref["accuracy"]
    return {"rows": mapview._compare(run, ref, ur), "other": ref, "note": None,
            "title": f"{'next best' if ahead else 'your best'} (attempt {ref['no']}) → this run"}


def _never_reached(n: int | None) -> str:
    # a play only counts as failed when it stops at least three objects short
    return f"the {n} objects you never reached" if n else "objects you never reached"


def lead(run: dict, metrics: dict, unreached: int | None = None,
         missed: list | None = None) -> dict:
    """What went wrong in this run and what to try: ``{"parts", "todo", "how"}``.

    The first rule that applies wins, strongest evidence first. ``missed`` is
    every missed object; without it only the 25 the sidecar keeps are seen."""
    counts = metrics.get("counts_recorded") or {}
    n_map = run.get("n_objects_map")
    misses = run.get("miss")
    trust = metrics.get("trust") or {}
    if not metrics:
        return {"parts": [("The metrics file of this run is missing", True),
                          (", so only the numbers above are left.", False)],
                "todo": "Digest the replay again to get the analysis back.", "how": None}
    if run.get("failed"):
        seen = sum(v for v in counts.values() if isinstance(v, (int, float)))
        at = (f" after {seen:.0f} of {_s(n_map, 'object')}" if seen and n_map else "")
        detail = ("The analysis covers only the part you played. The boundary is approximate."
                  if metrics.get("played_only") else
                  f"The counts above cover the part you played. The pattern table and the "
                  f"chart also count {_never_reached(unreached)} as misses.")
        return {"parts": [("This run failed", True), (f"{at}. {detail}", False)],
                "todo": "Reach the end once, with No Fail if you need it. A full run shows "
                        "which section costs you the most.", "how": None}
    if run.get("is_relax"):
        mods = mapview.mod_list(run.get("mod_string"))
        if "AP" in mods:
            return {"parts": [("The game aimed for you", True),
                              (" (Autopilot). This run says how you tap, not how you aim.",
                               False)],
                    "todo": "Read the hit error below. Play it once without Autopilot to get "
                            "a run that counts.", "how": None}
        aim = (metrics.get("aim_px") or {}).get("mean_norm")
        far = (f" On average the cursor was {aim:.2f} circle radii from the centre."
               if isinstance(aim, (int, float)) else "")
        return {"parts": [("The game tapped for you", True),
                          (f" (Relax). This run says how you aim, not how you tap.{far}", False)],
                "todo": "Use the misses tab to see where the cursor arrived late. Play it once "
                        "without Relax to get a run that counts.", "how": None}
    if metrics.get("map_version_mismatch"):
        return {"parts": [("The map has changed since this run", True),
                          (", so its objects no longer line up with what you played.", False)],
                "todo": "Go by the counts above. Play the current version for a run whose "
                        "misses can be placed.", "how": None}
    if not run.get("trust_ok"):
        return {"parts": [("The places below are approximate", True),
                          (": this run was judged differently from the game.", False)],
                "todo": "Go by the counts above, and compare with another attempt before you "
                        "practise a section.",
                "how": f"{trust.get('abs_delta_total')} of {trust.get('judged')} objects got "
                       "another result here than in the game."
                       if trust.get("judged") is not None else None}
    doc = {**metrics, "autopsy": {"misses": {"rows": missed}}} if missed else metrics
    hot = mapview.hot_section([doc], n_map or metrics.get("n_objects"))
    if hot:
        where = f"{hot['start']}–{hot['end']}"
        return {"parts": [("Most of it went wrong in ", False), ("one place", True),
                          (f": {where}, {hot['misses']} of {hot['pooled']} misses.", False)],
                "todo": f"Play {where} once at a lower rate and judge only that section, then "
                        "do a normal run.", "hot": hot,
                "how": f"The 10 to 20 s stretch with the most misses. It is named only when it "
                       f"holds at least {mapview.SECTION_SHARE:.0%} of them and "
                       f"{mapview.SECTION_LIFT}× its share of the objects "
                       f"(here {_s(hot['objects'], 'object')})."}
    if misses is not None and misses <= 2:
        offs = sum(counts.get(k) or 0 for k in ("100", "50"))
        head = ("Full combo" if run.get("full_combo") else "No misses" if not misses
                else f"Only {_s(misses, 'miss', 'misses')}")
        offset = _offset(metrics)
        if offset:
            return {"parts": [(head, True), (f". What is left is timing: {offset['text']}.", False)],
                    "todo": offset["todo"], "how": offset["how"]}
        return {"parts": [(head, True), (f", and {_s(offs, 'hit')} worth less than 300." if offs
                                         else ", and every hit a 300.", False)],
                "todo": "Repeat it for steadier timing, or move on to a harder map of the same "
                        "kind." if offs else "Move on to a harder map of the same kind.",
                "how": None}
    worst = None
    try:
        worst = primary_target(metrics.get("profile") or {}, metrics.get("n_objects") or 0)
    except (KeyError, TypeError):
        pass  # a sidecar from an older version
    if worst:
        return {"parts": [("What cost you most: ", False), (labels.name(worst["family"]), True),
                          (f". {worst['non300_rate'] * 100:.0f}% of its {worst['n']} objects were "
                           "not a 300, clearly worse than the rest of the run.", False)],
                "todo": "Watch those objects on the next run, and leave the rest of the map alone.",
                "how": "The pattern with the highest share of hits below 300, named only when it "
                       "has enough objects and is at least 1.5× the run's own rate."}
    offset = _offset(metrics)
    if offset:
        return {"parts": [("Your timing leans one way", True), (f": {offset['text']}.", False)],
                "todo": offset["todo"], "how": offset["how"]}
    return {"parts": [("No single place or pattern", True),
                      (f" stands out. The {_s(misses, 'miss', 'misses')} are spread over the map."
                       if misses else " stands out.", False)],
            "todo": "Play for a steady run instead of one section, or pick an easier map of the "
                    "same kind.", "how": None}


def _offset(metrics: dict) -> dict | None:
    err = metrics.get("hit_error_ms") or {}
    mean, std = err.get("mean"), err.get("std")
    if not isinstance(mean, (int, float)) or abs(mean) < OFFSET_MS:
        return None
    side = "early" if mean < 0 else "late"
    return {"text": f"you hit {abs(mean):.0f} ms {side} on average",
            "todo": f"Try to hit a little {'later' if mean < 0 else 'earlier'}. If every map "
                    "shows the same, set the audio offset in the game instead.",
            "how": "The mean of all hit errors"
                   + (f", with a spread of ±{std:.0f} ms" if isinstance(std, (int, float)) else "")
                   + f". Below {OFFSET_MS:.0f} ms it is not mentioned."}


def _number(value, digits: int):
    return round(float(value), digits) if isinstance(value, (int, float)) else None


def roll(a: dict, doc: dict | None) -> str:
    """The numbers the results panel rolls to (``app.js:resultPanel``)."""
    doc = doc or {}
    g = a["grade"]
    return json.dumps({
        "acc": _number(a["accuracy"] * 100, 3)
        if a.get("accuracy") is not None else None, "300": a["counts"]["300"],
        "100": a["counts"]["100"], "50": a["counts"]["50"], "miss": a.get("miss"),
        "combo": a.get("max_combo"), "letter": g["letter"], "est": g["est"],
        "lz": _number(g["lazer"] * 100, 3) if g["lazer"] is not None else None,
        "cls": f"rk-{g['key'] or 'none'}{' silver' if g['silver'] else ''}",
        "ur": _number(a.get("ur"), 0),
        "mean": _number((doc.get("hit_error_ms") or {}).get("mean"), 1),
        "std": _number((doc.get("hit_error_ms") or {}).get("std"), 1),
        "aim": _number((doc.get("aim_px") or {}).get("mean_norm"), 2)})


def tabs(page: dict) -> list[dict]:
    """``TABS`` with counts of what each holds, never a metric's value."""
    notes = page.get("notes") or {}
    return [{"id": "overview", "label": "overview"},
            {"id": "misses", "label": "misses", "count": len(page["boards"].get("heat") or [])},
            {"id": "answer", "label": "answer"},
            {"id": "report", "label": "report"},
            {"id": "notes", "label": "notes",
             "count": len(notes.get("map") or []) + len(notes.get("run") or [])}]


def build(conn, page: dict, tab: str | None = None) -> dict:
    """``data.run_page``'s dict plus everything only the page draws."""
    attempts = _attempts(conn, page["run"])
    deco = mapview.decorate({"attempts": attempts, "best": max(
        (a for a in attempts if _counts_as_play(a)), key=lambda a: a["accuracy"], default=None)})
    me = next(a for a in attempts if a["run_id"] == page["run"]["run_id"])
    for a in attempts:
        a["roll"] = roll(a, deco["docs"][a["run_id"]])
    page["attempts"], page["me"] = attempts, me
    page["versus"] = _versus(me, attempts)
    page["lead"] = lead(me, page["metrics"], page["unreached"], boards.missed(page["objects"]))
    if me.get("failed") and not page["metrics"].get("played_only") and page["target"]:
        # the worst pattern would be whatever the end of the map is made of
        who = _never_reached(page["unreached"])
        page["target"] = {**page["target"], "note": {
            "tone": "warn", "text": f"No pattern is named for a failed run: {who} count "
                                    "as misses here."}}
    page["tab"] = tab if tab in TABS else "overview"
    return page
