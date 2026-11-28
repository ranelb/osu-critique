"""A per-owner "aim slop" taste score: how much a map looks like the maps you collected.

The repository ships **code only**. What counts as aim slop is the owner's call, so
the tag exists only after the owner supplies a collection and trains a model:

1. a sidecar ``out/collections/<name>.json`` — ``{"name": ..., "md5s": [...]}``, the
   beatmap md5s of an osu! collection (``scripts/export_collection.py`` or
   ``scripts/realm_collections/`` produce it; hand-written is fine);
2. ``osu-critique aimslop train`` fits a small logistic model on the map-side
   library features (``library_beatmaps``) and writes ``out/aimslop_model.json``.

Without that model file nothing in this module returns anything and the UI shows
nothing about aim slop. Both files live in ``out/`` (gitignored, derived/authored
locally); the collection is **positive-unlabelled**: members are slop, everything
else is merely unlabelled (a collection is never complete), so the score is a
ranking, not a classifier, and the tag is a *percentile* inside your own library
(:data:`TAG_PERCENTILE`), not a threshold on raw features.

The model is a ridge logistic regression on standardised features, in plain numpy:
a handful of weights the owner can read, and the three features that pushed a
map's score up are quoted next to its badge. Quality is measured with grouped
cross-validation — folds split by beatmapset, because a collection is made of
whole sets and a random split would leak.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from datetime import datetime
from pathlib import Path

import numpy as np

from . import library

MODEL_VERSION = 1
TAG = "aimslop"
#: a map is tagged when its score is at or above this percentile of the library
TAG_PERCENTILE = 80.0
#: CV folds, grouped by beatmapset
FOLDS = 5
#: ridge strength on standardised features
RIDGE = 1.0
#: standardised values are clipped here so one freak map cannot dominate a weight
CLIP_Z = 5.0
#: fewer positives than this and a model would be noise
MIN_POSITIVES = 30
#: how many "why" features a badge quotes
WHY_TOP = 3


def _get(d, *path):
    for key in path:
        if not isinstance(d, dict):
            return None
        d = d.get(key)
    return d


def _f(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _ratio(a, b):
    a, b = _f(a), _f(b)
    return math.log((a + 1e-6) / (b + 1e-6)) if a and b and a > 0 and b > 0 else None


def _log(v):
    v = _f(v)
    return math.log1p(v) if v is not None and v >= 0 else None


#: ``key -> (label, getter, formatter)``. The getter reads the feature dict of one
#: map (``library_beatmaps.features_json``) and returns a float or None.
def _pct(v):
    return f"{100.0 * v:.0f}%"


FEATURES = {
    "flow_share": ("flow", lambda f: _f(f.get("flow_share")), lambda v: _pct(v)),
    "anti_flow_share": ("anti-flow", lambda f: _f(f.get("anti_flow_share")), _pct),
    "jump_share": ("jumps", lambda f: _f(f.get("jump_share")), _pct),
    "bigjump_share": ("big jumps", lambda f: _f(f.get("bigjump_share")), _pct),
    "dense_share": ("dense", lambda f: _f(f.get("dense_share")), _pct),
    "stream_share": ("stream", lambda f: _f(f.get("stream_share")), _pct),
    "length": ("length", lambda f: _log((_f(f.get("length_ms")) or 0.0) / 1000.0),
               None),                      # shown as seconds, special-cased below
    "aim_speed": ("aim/speed", lambda f: _ratio(_get(f, "rosu", "aim"),
                                                _get(f, "rosu", "speed")),
                  lambda v: f"x{math.exp(v):.2f}"),
    "any_walk": ("walks", lambda f: _f(_get(f, "classes", "any_walk")), _pct),
    "any_shape": ("shapes", lambda f: _f(_get(f, "classes", "any_shape")), _pct),
    "slider_ratio": ("sliders", lambda f: _f(f.get("slider_ratio")), _pct),
    "sr": ("stars", lambda f: _f(f.get("sr")), lambda v: f"{v:.1f}*"),
    "snap_chain_max": ("snap chain", lambda f: _log(_get(f, "slop", "snap_chain_max")),
                       lambda v: f"{math.expm1(v):.0f} in a row"),
    "snap_chain_share": ("snap chains", lambda f: _f(_get(f, "slop", "snap_chain_share")), _pct),
    "speed_p90": ("cursor speed p90", lambda f: _f(_get(f, "slop", "speed_p90")),
                  lambda v: f"{v:.2f} px/ms"),
    "speed_fast_share": ("fast legs", lambda f: _f(_get(f, "slop", "speed_fast_share")), _pct),
    "gap_mode_share": ("one rhythm", lambda f: _f(_get(f, "slop", "gap_mode_share")), _pct),
    "gap_kinds": ("rhythm kinds", lambda f: _f(_get(f, "slop", "gap_kinds")),
                  lambda v: f"{v:.0f}"),
    "gap_cv": ("rhythm variance", lambda f: _f(_get(f, "slop", "gap_cv")),
               lambda v: f"{v:.2f}"),
    "pingpong_share": ("back-and-forth", lambda f: _f(_get(f, "slop", "pingpong_share")), _pct),
    "axis_share": ("axis-aligned snaps", lambda f: _f(_get(f, "slop", "axis_share")), _pct),
    "slider_speed": ("slider speed", lambda f: _f(_get(f, "slop", "slider_speed_med")),
                     lambda v: f"{v:.2f} px/ms"),
}
KEYS = tuple(FEATURES)


def vector(feats: dict) -> list:
    """Raw feature values of one map in :data:`KEYS` order (None where unknown)."""
    return [FEATURES[k][1](feats) for k in KEYS]


def has_slop_block(feats: dict) -> bool:
    return isinstance(feats.get("slop"), dict) and bool(feats["slop"])


# ---------------------------------------------------------------- sidecars --

def collections_dir(outdir) -> Path:
    return Path(outdir) / "collections"


def model_path(outdir) -> Path:
    return Path(outdir) / "aimslop_model.json"


def load_collection(spec, outdir=None) -> dict:
    """``{"name", "md5s": set}`` from a path or a name under ``out/collections/``."""
    p = Path(spec)
    if not p.suffix and outdir is not None:
        p = collections_dir(outdir) / f"{spec}.json"
    raw = json.loads(p.read_text())
    md5s = raw.get("md5s") if isinstance(raw, dict) else raw
    if not isinstance(md5s, list):
        raise ValueError(f"{p}: expected {{\"name\": ..., \"md5s\": [...]}}")
    return {"name": (raw.get("name") if isinstance(raw, dict) else None) or p.stem,
            "md5s": {str(m).strip().lower() for m in md5s if m}}


# -------------------------------------------------------------- the model --

def _design(vectors, medians=None):
    """Matrix with None imputed by the column median (computed unless given)."""
    x = np.array([[np.nan if v is None else v for v in row] for row in vectors],
                 dtype=float)
    if medians is None:
        with np.errstate(all="ignore"):
            medians = np.nanmedian(x, axis=0)
        medians = np.where(np.isnan(medians), 0.0, medians)
    idx = np.where(np.isnan(x))
    x[idx] = np.take(medians, idx[1])
    return x, medians


def _standardise(x, mean, std):
    return np.clip((x - mean) / std, -CLIP_Z, CLIP_Z)


def fit_logistic(z, y, ridge=RIDGE, iters=60):
    """Ridge logistic regression by Newton steps. ``z`` is already standardised.

    Returns ``(weights, bias)``. The bias is not penalised.
    """
    n, d = z.shape
    a = np.hstack([z, np.ones((n, 1))])
    w = np.zeros(d + 1)
    pen = np.diag([ridge] * d + [0.0])
    for _ in range(iters):
        p = 1.0 / (1.0 + np.exp(-np.clip(a @ w, -30, 30)))
        grad = a.T @ (p - y) + pen @ w
        hess = (a * (p * (1 - p))[:, None]).T @ a + pen + 1e-8 * np.eye(d + 1)
        step = np.linalg.solve(hess, grad)
        w -= step
        if np.max(np.abs(step)) < 1e-7:
            break
    return w[:-1], float(w[-1])


def _fold_of(group) -> int:
    return int(hashlib.sha1(str(group).encode()).hexdigest()[:8], 16) % FOLDS


def auc(score, y) -> float:
    """Rank AUC (ties averaged)."""
    score, y = np.asarray(score, float), np.asarray(y, float)
    pos, neg = int(y.sum()), int(len(y) - y.sum())
    if not pos or not neg:
        return float("nan")
    order = np.argsort(score, kind="mergesort")
    ranks = np.empty(len(score))
    sorted_s = score[order]
    i = 0
    while i < len(sorted_s):
        j = i
        while j + 1 < len(sorted_s) and sorted_s[j + 1] == sorted_s[i]:
            j += 1
        ranks[order[i:j + 1]] = (i + j) / 2.0 + 1.0
        i = j + 1
    return float((ranks[y == 1].sum() - pos * (pos + 1) / 2.0) / (pos * neg))


def average_precision(score, y) -> float:
    order = np.argsort(-np.asarray(score, float), kind="mergesort")
    hits = np.asarray(y, float)[order]
    if hits.sum() == 0:
        return float("nan")
    prec = np.cumsum(hits) / np.arange(1, len(hits) + 1)
    return float((prec * hits).sum() / hits.sum())


def recall_at_top(score, y, frac=0.2) -> float:
    """Share of positives inside the top ``frac`` of the ranking."""
    y = np.asarray(y, float)
    k = max(1, int(round(frac * len(y))))
    order = np.argsort(-np.asarray(score, float), kind="mergesort")[:k]
    return float(y[order].sum() / y.sum()) if y.sum() else float("nan")


def cross_validate(vectors, y, groups) -> dict:
    """Out-of-fold quality, folds grouped by beatmapset. Deterministic."""
    y = np.asarray(y, float)
    folds = np.array([_fold_of(g) for g in groups])
    oof = np.zeros(len(y))
    for k in range(FOLDS):
        test = folds == k
        train = ~test
        if not test.any() or not y[train].sum():
            continue
        xtr, med = _design([v for v, t in zip(vectors, train) if t])
        mean, std = xtr.mean(0), np.where(xtr.std(0) < 1e-9, 1.0, xtr.std(0))
        w, b = fit_logistic(_standardise(xtr, mean, std), y[train])
        xte, _ = _design([v for v, t in zip(vectors, test) if t], med)
        oof[test] = _standardise(xte, mean, std) @ w + b
    return {"auc": round(auc(oof, y), 4),
            "average_precision": round(average_precision(oof, y), 4),
            "recall_top10": round(recall_at_top(oof, y, 0.1), 4),
            "recall_top20": round(recall_at_top(oof, y, 0.2), 4),
            "recall_top30": round(recall_at_top(oof, y, 0.3), 4),
            "base_rate": round(float(y.mean()), 4),
            "folds": FOLDS, "n": int(len(y)), "n_positive": int(y.sum())}


def training_rows(conn) -> list[tuple[str, object, dict]]:
    """``(md5, set_id, features)`` of every standard map that has the slop block."""
    out = []
    for r in conn.execute("SELECT beatmap_md5, set_id, features_json "
                          "FROM library_beatmaps WHERE mode = 0"):
        feats = library.features(r)
        if has_slop_block(feats):
            out.append((r["beatmap_md5"], r["set_id"] if r["set_id"] is not None
                        else r["beatmap_md5"], feats))
    return out


def train(conn, collection: dict, outdir=None, write: bool = True) -> dict:
    """Fit the model on a collection (positives) against the rest (unlabelled)."""
    rows = training_rows(conn)
    total_std = conn.execute(
        "SELECT COUNT(*) FROM library_beatmaps WHERE mode = 0").fetchone()[0]
    if not rows:
        raise ValueError("no library rows carry the slop features: run "
                         "`osu-critique library scan --rebuild` (FEATURE_VERSION "
                         f"{library.FEATURE_VERSION}) first")
    y = np.array([1.0 if md5 in collection["md5s"] else 0.0 for md5, _g, _f in rows])
    if y.sum() < MIN_POSITIVES:
        raise ValueError(f"only {int(y.sum())} collection maps are in the scanned "
                         f"library (need {MIN_POSITIVES}); is the collection's md5 "
                         f"list from this install?")
    vectors = [vector(f) for _m, _g, f in rows]
    cv = cross_validate(vectors, y, [g for _m, g, _f in rows])
    x, med = _design(vectors)
    mean, std = x.mean(0), np.where(x.std(0) < 1e-9, 1.0, x.std(0))
    w, b = fit_logistic(_standardise(x, mean, std), y)
    model = {
        "version": MODEL_VERSION,
        "tag": TAG,
        "name": collection["name"],
        "trained_at": datetime.now().isoformat(timespec="seconds"),
        "feature_version": library.FEATURE_VERSION,
        "tag_percentile": TAG_PERCENTILE,
        "features": list(KEYS),
        "median": [round(float(v), 6) for v in med],
        "mean": [round(float(v), 6) for v in mean],
        "std": [round(float(v), 6) for v in std],
        "weights": [round(float(v), 6) for v in w],
        "bias": round(b, 6),
        "n_positive": int(y.sum()),
        "n_library": int(total_std),
        "n_trained": len(rows),
        "cv": cv,
    }
    if write:
        if outdir is None:
            raise ValueError("outdir required to write the model")
        _atomic_write(model_path(outdir), model)
    return model


def _atomic_write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n")
    os.replace(tmp, path)


def load_model(outdir) -> dict | None:
    """The trained model, or None when absent / unreadable / for another feature set."""
    if outdir is None:
        return None
    try:
        model = json.loads(model_path(outdir).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(model, dict) or model.get("version") != MODEL_VERSION:
        return None
    if model.get("feature_version") != library.FEATURE_VERSION:
        return None
    k = len(model.get("features") or ())
    if not k or any(len(model.get(f) or ()) != k for f in ("mean", "std", "weights", "median")):
        return None
    if [x for x in model["features"] if x not in FEATURES]:
        return None
    return model


# ------------------------------------------------------------- applying --

def _score_one(model, feats):
    """``(raw score, per-feature contribution list)`` of one map."""
    getters = [FEATURES[k][1] for k in model["features"]]
    raw = [g(feats) for g in getters]
    total = model["bias"]
    contrib = []
    for key, v, m, mean, std, w in zip(model["features"], raw, model["median"],
                                       model["mean"], model["std"], model["weights"]):
        val = m if v is None else v
        z = max(-CLIP_Z, min(CLIP_Z, (val - mean) / std))
        total += w * z
        contrib.append((key, w * z, None if v is None else v))
    return total, contrib


def _describe(key, value) -> str:
    label, _g, fmt = FEATURES[key]
    if key == "length":
        return f"{math.expm1(value):.0f} s"
    return f"{label} {fmt(value)}"


def _percentiles(scores: list) -> list:
    """Percentile rank 0-100 of each score within the list (ties share the mean rank)."""
    arr = np.asarray(scores, float)
    n = len(arr)
    if not n:
        return []
    out = np.empty(n)
    order = np.argsort(arr, kind="mergesort")
    i = 0
    while i < n:
        j = i
        while j + 1 < n and arr[order[j + 1]] == arr[order[i]]:
            j += 1
        out[order[i:j + 1]] = ((i + j) / 2.0 + 0.5) / n * 100.0
        i = j + 1
    return [float(v) for v in out]


def annotate(rows, model) -> dict:
    """``{md5: {"percentile", "tag", "why"}}`` for the maps that carry the features.

    ``rows`` are library rows (dicts or sqlite rows with ``features_json``). The
    percentile is the map's rank among *these* rows, so pass the whole standard
    library, not a filtered subset.
    """
    if not model:
        return {}
    items = []
    for r in rows:
        feats = library.features(r)
        if not has_slop_block(feats):
            continue
        score, contrib = _score_one(model, feats)
        items.append((r["beatmap_md5"], score, contrib))
    items.sort(key=lambda t: t[0])                      # stable, md5-ordered
    pcts = _percentiles([s for _m, s, _c in items])
    threshold = float(model.get("tag_percentile", TAG_PERCENTILE))
    out = {}
    for (md5, _s, contrib), pct in zip(items, pcts):
        top = sorted((c for c in contrib if c[1] > 0 and c[2] is not None),
                     key=lambda c: -c[1])[:WHY_TOP]
        out[md5] = {"percentile": round(pct, 1), "tag": pct >= threshold,
                    "why": ", ".join(_describe(k, v) for k, _c, v in top)}
    return out


def status(outdir) -> dict:
    """What the CLI/UI may say about the model (never about the collection itself)."""
    model = load_model(outdir)
    return {"available": model is not None,
            "model": None if model is None else {
                k: model[k] for k in ("name", "trained_at", "n_positive", "n_library",
                                      "cv", "tag_percentile")}}


def top_features(model, n=8) -> list:
    """The model's heaviest standardised weights, for ``aimslop status``."""
    pairs = sorted(zip(model["features"], model["weights"]), key=lambda p: -abs(p[1]))
    return [(FEATURES[k][0], w) for k, w in pairs[:n]]
