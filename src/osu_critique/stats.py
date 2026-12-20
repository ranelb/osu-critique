"""The two order statistics the project kept re-deriving.

``median`` is the statistics-module median as a float, None on no values.
``percentile`` is nearest-rank on the sorted values (index rounded from
``pct/100 * (n-1)``), not interpolated: every caller wants a value that was
actually observed. Both are the exact definitions the copies used, so moving a
caller here changes no number.
"""

from __future__ import annotations

import statistics as _st


def median(values) -> float | None:
    """Median of ``values`` as a float; None when there are none."""
    return float(_st.median(values)) if values else None


def percentile(values, pct: float):
    """Nearest-rank ``pct``-th percentile (0..100) of a non-empty sequence."""
    ordered = sorted(values)
    i = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[i]
