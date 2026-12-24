"""Rolling baselines: how does this run compare with the ones already stored?

The report's verdicts used to be frozen strings ("UR < 120 = excellent"), which
say nothing about *this* player at *this* difficulty. Every run writes a metrics
file, and the `attempts` layer already groups them, so the honest comparison is
against the player's own history — difficulty-normalised so that maps of
different shapes are comparable:

``timing_spread``
    UR as a percentage of the 300-window (already normalised by OD and by DT/HT):
    "a 140 UR on OD 9.2" and "a 140 UR on OD 7" are not the same achievement.
``miss_rate``
    misses per 100 objects, so a 1000-object map does not look worse than a
    200-object one for the same play quality.
``aim_at_demand``
    the mean distance at the note in the 1.0-1.5 px/ms required-speed band: the
    same *demand* on every map, instead of an average over whatever the map
    happened to contain.

Each metric gets a percentile against the stored runs ("better than 78 % of your
42 stored runs"), and a verdict sentence built from it. With fewer than
``MIN_RUNS`` comparable runs the block says so and reports nothing: a percentile
over five runs is not a baseline.
"""
from __future__ import annotations

from ..stats import median

MIN_RUNS = 8                # below this, "your history" is not a baseline
AIM_BAND = (0.5, 2.0)       # the required-speed band aim is compared at, px/ms
                            # (the "usable range" the reference data ends at)

METRICS = ("timing_spread", "miss_rate", "aim_at_demand")


def _timing_spread(m):
    """UR as a % of the 300-window (OD- and mod-normalised)."""
    v = m.get("ur_pct_of_300_window")
    if v is None:
        ur, w = m.get("ur"), (m.get("windows_ms") or {}).get("300")
        v = (ur / 10.0 / w * 100.0) if (ur is not None and w) else None
    return v


def _miss_rate(m):
    det = m.get("counts_detected") or {}
    n = m.get("n_objects")
    if not n or det.get("miss") is None:
        return None
    return 100.0 * det["miss"] / n


def _aim_at_demand(m):
    """Mean distance at the note pooled over the reference demand band.

    Pooling the ceiling bins that fall inside ``AIM_BAND`` (weighted by n) keeps
    the demand identical across maps - the point of the normalisation - while
    surviving the small maps where a single bin has too few objects to be
    reported at all.
    """
    lo, hi = AIM_BAND
    num = den = 0.0
    for b in ((m.get("aim_mode") or {}).get("ceiling") or []):
        if b.get("mean_r") is None or b["v_lo"] < lo or b["v_hi"] > hi:
            continue
        num += b["mean_r"] * b["n"]
        den += b["n"]
    return (num / den) if den else None


NORMALISERS = {"timing_spread": _timing_spread,
               "miss_rate": _miss_rate,
               "aim_at_demand": _aim_at_demand}

BETTER_IS_LOWER = {"timing_spread": True, "miss_rate": True, "aim_at_demand": True}

LABELS = {
    "timing_spread": ("timing spread (UR as % of the 300-window)", "%"),
    "miss_rate": ("miss rate (misses per 100 objects)", "%"),
    "aim_at_demand": (f"aim at {AIM_BAND[0]:.1f}-{AIM_BAND[1]:.1f} px/ms demand (radii)", "r"),
}


def normalise(metrics):
    return {k: fn(metrics) for k, fn in NORMALISERS.items()}


def better_than_pct(value, values, lower_is_better=True):
    """Share of stored runs this one beats (0-100)."""
    vs = [v for v in values if v is not None]
    if not vs or value is None:
        return None
    worse = sum(1 for v in vs if (v > value if lower_is_better else v < value))
    return 100.0 * worse / len(vs)


def _ident(m):
    return (m.get("replay_md5") or m.get("tag"), m.get("played_at"))


def mod_family(m) -> str:
    """The metrics-dict twin of the ``plays.mod_family`` column (index.py)."""
    mods = m.get("mods") or {}
    rate = "DT" if (mods.get("DT") or mods.get("NC")) else ("HT" if mods.get("HT") else "")
    size = "HR" if mods.get("HR") else ("EZ" if mods.get("EZ") else "")
    return (rate + size) or "NM"


def _relax(m) -> bool:
    mods = m.get("mods") or {}
    return bool(mods.get("RX") or mods.get("AP")
                or (m.get("aim_mode") or {}).get("is_relax"))


def _comparable_to(metrics, others, srs):
    """The stored runs this one may be ranked against (the shared rule above):
    same player, earlier, completed non-Relax, same mod family, same star band
    when both stars are known."""
    me_player, me_when = metrics.get("player"), metrics.get("played_at")
    me_family = mod_family(metrics)
    me_sr = (srs or {}).get(_ident(metrics)[0])
    keep = []
    for m in others:
        if me_player and m.get("player") and m["player"] != me_player:
            continue
        if _relax(m) or m.get("failed_play"):
            continue
        if me_when and (not m.get("played_at") or m["played_at"] >= me_when):
            continue
        if mod_family(m) != me_family:
            continue
        if me_sr is not None:
            sr = (srs or {}).get(_ident(m)[0])
            if sr is None or band_of(sr) != band_of(me_sr):
                continue
        keep.append(m)
    return keep, me_sr


def history_report(metrics, runs, min_runs=MIN_RUNS, srs=None):
    """Compare one run against the stored ones. ``runs`` is [(name, metrics)].

    ``srs`` maps a run's replay md5 (or tag) to its star rating; with it the
    comparison is also restricted to this run's star band."""
    me = _ident(metrics)
    others = [m for _n, m in runs if _ident(m) != me]
    others, me_sr = _comparable_to(metrics, others, srs)
    block = {"n_runs": len(others), "min_runs": min_runs, "metrics": {},
             "family": mod_family(metrics),
             "band": band_of(me_sr) if me_sr is not None else None}
    for key in METRICS:
        value = NORMALISERS[key](metrics)
        values = [NORMALISERS[key](m) for m in others]
        values = [v for v in values if v is not None]
        if value is None or len(values) < min_runs:
            block["metrics"][key] = {"value": value, "n": len(values),
                                     "enough": False}
            continue
        block["metrics"][key] = {
            "value": value,
            "n": len(values),
            "enough": True,
            "better_than_pct": better_than_pct(value, values, BETTER_IS_LOWER[key]),
            "median": float(sorted(values)[len(values) // 2]),
            "p10": float(sorted(values)[max(0, int(0.10 * len(values)))]),
            "p90": float(sorted(values)[min(len(values) - 1, int(0.90 * len(values)))]),
        }
    block["verdict"] = _verdict(block)
    return block


def _verdict(block):
    ready = {k: v for k, v in block["metrics"].items() if v.get("enough")}
    if not ready:
        return (f"not enough stored runs to compare ({block['n_runs']} stored, "
                f"{block['min_runs']} needed)")
    bits = []
    for k, v in ready.items():
        label, _unit = LABELS[k]
        bits.append(f"{label}: better than {v['better_than_pct']:.0f}% of "
                    f"{v['n']} runs (median {v['median']:.1f})")
    return "; ".join(bits) + "."


def describe(block):
    """Human-readable lines for the comparison block."""
    scope = f"earlier {block.get('family', 'NM')} runs"
    if block.get("band") is not None:
        scope += f" at {block['band']:.1f}★ ±{BAND_STARS / 2:.2f}"
    else:
        scope += ", any star rating (this run has no SR)"
    lines = [f"AGAINST YOUR HISTORY ({block['n_runs']} {scope}, "
             f"min {block['min_runs']})"]
    for key, v in block["metrics"].items():
        label, unit = LABELS[key]
        if not v.get("enough"):
            lines.append(f"  {label}: {v['value'] if v['value'] is not None else 'n/a'}"
                         f" — only {v['n']} comparable run(s)")
            continue
        lines.append(f"  {label}: {v['value']:.2f}{unit} — better than "
                     f"{v['better_than_pct']:.0f}% of {v['n']} runs "
                     f"(median {v['median']:.2f}, p10 {v['p10']:.2f}, p90 {v['p90']:.2f})")
    lines.append(f"  verdict: {block['verdict']}")
    return lines


# ------------------------------------------------ the shared band baseline --
#
# One population rule for every "compared with your history" number (digest,
# CLI report, dashboard, recommend; OVERHAUL R3). A run is compared only with
#
# - the same player's **earlier** runs (never later ones, never itself),
# - completed, trusted, non-Relax plays (the game taps for Relax),
# - in the same mod family (a DT play is another map as far as timing goes),
# - in the same star band (median misses per 100 objects roughly double from
#   3★ to 5★, so an unbanded percentile mostly measures what you chose to play).
#
# Every figure carries its n. Below ``MIN_BAND`` earlier runs in a band a run
# gets no percentile; below ``MIN_SESSION`` scored runs a session gets none.

BAND_STARS = 0.5            # star band width; the recommender's miss bands
MIN_BAND = 5                # earlier runs a band needs before a run is scored
MIN_SESSION = 8             # scored runs a session needs before it gets a figure

#: the scalars every consumer compares, lower is better for both
SCALARS = ("timing", "miss")
SCALAR_LABELS = {"timing": "timing spread (UR as % of the 300-window)",
                 "miss": "misses per 100 objects"}


def band_of(value, width: float = BAND_STARS) -> float:
    """The star band ``value`` falls in (nearest multiple of ``width``)."""
    return round(float(value) / width) * width


def band_medians(pairs, width: float, min_n: int) -> dict:
    """``{band: median}`` over ``(sr, value)`` pairs, bands with ``min_n`` values."""
    import statistics as st

    buckets: dict[float, list] = {}
    for sr, value in pairs:
        if sr is None or value is None:
            continue
        buckets.setdefault(band_of(sr, width), []).append(value)
    return {band: st.median(vals) for band, vals in buckets.items()
            if len(vals) >= min_n}


def miss_per_100(counts, n_objects) -> float | None:
    """Misses per 100 objects from a counts dict (or its JSON text)."""
    import json

    if isinstance(counts, str):
        try:
            counts = json.loads(counts or "{}")
        except ValueError:
            return None
    if not counts or not n_objects:
        return None
    return 100.0 * int(counts.get("miss") or 0) / n_objects


def row_scalars(row) -> dict:
    """The comparable scalars of one ``plays`` row."""
    return {"timing": row["ur_pct_of_300"],
            "miss": miss_per_100(row["counts_recorded_json"], row["n_objects"])}


_median = median


class Baseline:
    """One player's comparable history, cut into (mod family, star band) cells."""

    def __init__(self, rows, player: str | None = None):
        self.player = player
        self.n = 0
        self._cells: dict[tuple, list] = {}
        for row in rows:
            key = self.key(row)
            if key is None:
                continue
            self.n += 1
            self._cells.setdefault(key, []).append(
                (row["played_at"], row["run_id"], row_scalars(row)))
        for entries in self._cells.values():
            entries.sort(key=lambda e: (e[0], e[1]))
        self._whens = {k: [e[0] for e in v] for k, v in self._cells.items()}

    @staticmethod
    def key(row):
        if row["sr"] is None or row["played_at"] is None:
            return None
        return (row["mod_family"] or "NM", band_of(row["sr"]))

    def compare(self, row) -> dict:
        """This run against the earlier runs of its cell, per scalar."""
        import bisect

        key = self.key(row)
        out = {"band": key[1] if key else None, "family": key[0] if key else None}
        earlier = []
        if key is not None and key in self._cells:
            cut = bisect.bisect_left(self._whens[key], row["played_at"])
            earlier = [e for e in self._cells[key][:cut] if e[1] != row["run_id"]]
        mine = row_scalars(row)
        for name in SCALARS:
            value = mine[name]
            values = [e[2][name] for e in earlier if e[2][name] is not None]
            block = {"value": value, "n": len(values),
                     "enough": value is not None and len(values) >= MIN_BAND}
            if block["enough"]:
                median = _median(values)
                block.update(median=median, residual=value - median,
                             better_than_pct=better_than_pct(value, values, True))
            out[name] = block
        return out

    def session(self, rows, compared=None) -> dict:
        """A set of runs (a digest window) as the median of its per-run figures.

        A median of within-band percentiles is difficulty-normalised by
        construction: an evening of easy maps is scored against easy maps.
        ``compared`` is what :meth:`compare` already said about ``rows``.
        """
        if compared is None:
            compared = [self.compare(r) for r in rows]
        out = {"n_history": self.n, "n_runs": len(rows), "min_session": MIN_SESSION,
               "min_band": MIN_BAND, "band_stars": BAND_STARS}
        for name in SCALARS:
            scored = [c[name] for c in compared if c[name]["enough"]]
            enough = len(scored) >= MIN_SESSION
            out[name] = {
                "n": len(scored), "enough": enough,
                "pct": _median([s["better_than_pct"] for s in scored]) if enough else None,
                "residual": _median([s["residual"] for s in scored]) if enough else None,
            }
        return out


#: the columns :class:`Baseline` reads
BASELINE_COLUMNS = ("run_id, played_at, sr, mod_family, ur_pct_of_300, n_objects, "
                    "counts_recorded_json")


def load(conn, player: str | None) -> Baseline:
    """The player's comparable history from the index's ``plays`` view."""
    from ..index import comparable

    where, args = comparable(player=player, mod_family=None)
    rows = conn.execute(
        f"SELECT {BASELINE_COLUMNS} FROM plays WHERE trust_ok = 1" + where,
        args).fetchall()
    return Baseline(rows, player=player)
