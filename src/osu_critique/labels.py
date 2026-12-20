"""One label table: every pattern id the pages print, its display name, its anchor.

Three vocabularies describe map material, and they grew apart (OVERHAUL §2.6):

- the recommender's dimensions (``recommend.DIMENSIONS``) and the ``classes``
  keys under them (``metrics/classes.py``: ``shape:``, ``walk:``, ``curve:``,
  ``dist:``, ``leg:<dist>/<flow>``): the one vocabulary the profile measures in;
- ``patterns.bucket`` (``dense``/``stream``/``jump``/``bigjump``), the spacing
  buckets of the run report's pattern table;
- ``profile.family`` (``circle_1/2_jump``), the per-object family of the run
  report, the map page's attempt comparison and the digest.

They also cut spacing three ways: patterns at 2/4/7 circle radii, families at
2/4, legs at 1/3/6. Calling all three "jump" or "close" is how a page ended up
saying "jump" for two different things. So every name here carries its range,
the raw id is never shown on its own, and each label points at the ``/learn``
entry that defines it. ``name(id)`` is total: an id nobody taught it falls back
to itself with underscores spaced, never an error.
"""
from __future__ import annotations

import re

# ----------------------------------------------------- recommender dimensions --

#: key -> (display name, glossary anchor). ``recommend.DIMENSIONS`` takes its
#: labels from here, so the cards, the weak spots and ``/learn`` say one thing.
DIMENSIONS = {
    "aim_weight": ("aim weight", "aim-weight"),
    "speed_notes": ("speed-note share", "speed-notes"),
    "slider_factor": ("slider factor", "slider-factor"),
    "curve": ("curvy paths", "curvy-paths"),
    "polygon": ("polygon and star walks", "polygon-walks"),
    "wide_snap": ("wide snaps", "wide-snaps"),
}

# ------------------------------------------------------- spacing, three ways --

#: ``patterns.bucket``: spacing to the previous object, in circle radii
BUCKETS = {
    "first": "first object",
    "dense": "close (≤2 r)",
    "stream": "spaced (2–4 r)",
    "jump": "jump (4–7 r)",
    "bigjump": "big jump (>7 r)",
}

#: ``profile.spacing_class``, the last part of a family id
FAMILY_SPACING = {
    "dense": "close (≤2 r)",
    "spaced": "spaced (2–4 r)",
    "jump": "far (>4 r)",
    "unknown": "spacing unknown",
}

#: ``legs`` distance classes (the ``dist:`` and ``leg:`` keys)
LEG_DIST = {
    "touching": "overlapping (<1 r)",
    "close": "close (1–3 r)",
    "medium": "medium (3–6 r)",
    "wide": "wide (>6 r)",
}

LEG_FLOW = {
    "none": "no turn",
    "flow": "flowing (≤45°)",
    "angle": "angled (45–120°)",
    "snap": "snap (>120°)",
}

_CLASS_KIND = {"shape": "shape", "walk": "walk", "curve": "curve"}

#: which ``/learn`` entry defines each kind of id
ANCHOR_BUCKET = "spacing-buckets"
ANCHOR_FAMILY = "pattern-family"
ANCHOR_CLASS = "map-classes"

_FAMILY = re.compile(r"^(circle|slider)_(.+)_(dense|spaced|jump|unknown)$")


def _family_name(kind: str, gap: str, spacing: str) -> str:
    """``circle_1/2_jump`` -> "circles at 1/2, far (>4 r)"."""
    return f"{kind}s at {gap.replace('-', ' ')}, {FAMILY_SPACING[spacing]}"


def name(raw) -> str:
    """The display name for any pattern id the pages print."""
    if raw is None:
        return "—"
    key = str(raw)
    if key in DIMENSIONS:
        return DIMENSIONS[key][0]
    if key in BUCKETS:
        return BUCKETS[key]
    if key == "spinner":
        return "spinners"
    if key == "start":
        return "first object"
    m = _FAMILY.match(key)
    if m:
        return _family_name(*m.groups())
    if ":" in key:
        kind, _, value = key.partition(":")
        if kind == "dist" and value in LEG_DIST:
            return f"leg {LEG_DIST[value]}"
        if kind == "leg":
            dist, _, flow = value.partition("/")
            return (f"{LEG_DIST.get(dist, dist)} leg, "
                    f"{LEG_FLOW.get(flow, flow)}")
        if kind in _CLASS_KIND:
            return f"{value.replace('_', ' ')} {_CLASS_KIND[kind]}"
    return key.replace("_", " ")


def anchor(raw) -> str | None:
    """The ``/learn`` anchor that defines this id (None when no entry does)."""
    if raw is None:
        return None
    key = str(raw)
    if key in DIMENSIONS:
        return DIMENSIONS[key][1]
    if key in BUCKETS:
        return ANCHOR_BUCKET
    if key in ("spinner", "start") or _FAMILY.match(key):
        return ANCHOR_FAMILY
    if ":" in key and key.partition(":")[0] in ("dist", "leg", *_CLASS_KIND):
        return ANCHOR_CLASS
    return None


def anchors() -> set[str]:
    """Every anchor this table can hand out (the glossary must define all)."""
    return {a for _n, a in DIMENSIONS.values()} | {
        ANCHOR_BUCKET, ANCHOR_FAMILY, ANCHOR_CLASS}
