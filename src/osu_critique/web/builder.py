"""The form behind ``/collections``: HTML fields <-> a saved-filter document.

The builder only writes filters of one shape, so a form can show them without
JSON:

    {"all": [ <leaves> | {"any": [<leaves>]}, {"set_dedupe": "best"}? ]}

A saved filter that is anything else (nested ``not``, ``in``, ``relax_only``,
two ops on one leaf, a hand-made ``any`` of ``all``...) is *advanced*: the page
shows it as read-only JSON and keeps it byte for byte on save; only the name and
the sort are editable. :func:`from_filter` returning ``None`` is that signal.

No validation of meaning lives here: ``filters.validate`` is the one judge, and
its message is shown as is.
"""
from __future__ import annotations

import json

from .. import filters, tags

SORT_KEYS = ("sr", "bpm", "length_ms", "ar", "od", "cs", "hp", "density",
             "n_objects", "sustained_nps", "sustained_share", "jump_share",
             "flow_share")
STAT_ROWS = ("sr", "bpm", "length_ms", "ar", "od", "cs", "hp", "density",
             "n_objects", "slider_ratio", "stream_share", "jump_share",
             "bigjump_share", "flow_share", "anti_flow_share",
             "sustained_share", "sustained_nps", "kiai_share",
             "strain_aim_max", "strain_speed_max")
#: the owner types seconds for length; the library stores milliseconds
SCALE = {"length_ms": 1000.0}
LABELS = {
    "sr": "star rating", "bpm": "BPM", "length_ms": "length (seconds)",
    "ar": "AR", "od": "OD", "cs": "CS", "hp": "HP", "density": "density",
    "n_objects": "object count", "slider_ratio": "slider share (0-1)",
    "stream_share": "stream share (0-1)", "jump_share": "jump share (0-1)",
    "bigjump_share": "big-jump share (0-1)", "flow_share": "flow share (0-1)",
    "anti_flow_share": "snap share (0-1)",
    "sustained_share": "sustained-run share (0-1)",
    "sustained_nps": "sustained notes/s", "kiai_share": "kiai share (0-1)",
    "strain_aim_max": "peak aim strain", "strain_speed_max": "peak speed strain",
}
TAG_OPS = (("yes", "is flagged"), ("no", "is not flagged"),
           ("gte", "percentile at least"), ("lte", "percentile at most"),
           ("is", "is (label)"))
STAT_OPS = (("gte", "at least"), ("lte", "at most"), ("between", "between"),
            ("comfort", "within ± of your comfort"))
PLAYED = (("", "any"), ("no", "never played"), ("yes", "played"))
MORE_ROWS = 6          # the form never grows past this many rows of one kind


class BuilderError(ValueError):
    """The form says something that cannot become a filter."""


def blank() -> dict:
    return {"name": "", "id": "", "new_id": "", "sort_key": "sr", "sort_dir": "desc",
            "match": "all", "dedupe": True, "status": [], "played": "",
            "tag_rows": [], "stat_rows": [], "advanced": False}


def tag_choices() -> list[dict]:
    return [{"id": t.id, "label": t.id, "kind": t.type,
             "title": t.title} for t in tags.REGISTRY.values()]


def sort_choices() -> list[dict]:
    out = [{"value": "sr", "label": "star rating"}]
    out += [{"value": k, "label": LABELS.get(k, k)} for k in SORT_KEYS if k != "sr"]
    out += [{"value": f"tag:{t.id}", "label": f"tag: {t.id}"}
            for t in tags.REGISTRY.values() if t.type != "label"]
    return out


def stat_choices() -> list[dict]:
    return [{"value": k, "label": LABELS.get(k, k)} for k in STAT_ROWS]


def label_values() -> list[str]:
    return [lab for _top, lab in tags.BPM_BANDS]


# ------------------------------------------------------------ form -> state --

def _clean(v) -> str:
    return str(v).strip() if v is not None else ""


def parse_form(form) -> dict:
    """``form`` is anything with ``get`` and ``getlist`` (a starlette form/query).

    The name is kept exactly as typed: it is validated at save time, never
    trimmed here.
    """
    st = blank()
    st["name"] = str(form.get("name") or "")
    st["id"] = _clean(form.get("id"))
    st["new_id"] = _clean(form.get("new_id"))
    st["advanced"] = bool(form.get("adv"))
    sort = _clean(form.get("sort_key")) or "sr"
    st["sort_key"] = sort
    st["sort_dir"] = "asc" if form.get("sort_dir") == "asc" else "desc"
    st["match"] = "any" if form.get("match") == "any" else "all"
    st["dedupe"] = bool(form.get("dedupe"))
    st["status"] = [s for s in form.getlist("status") if s in filters.RANK_STATUSES]
    st["played"] = form.get("played") if form.get("played") in ("no", "yes") else ""
    st["tag_rows"] = _zip(form, ("t_tag", "t_op", "t_val"),
                          ("tag", "op", "val"))
    st["stat_rows"] = _zip(form, ("s_stat", "s_op", "s_a", "s_b"),
                           ("stat", "op", "a", "b"))
    return st


def _zip(form, names, keys) -> list[dict]:
    cols = [list(form.getlist(n)) for n in names]
    n = max((len(c) for c in cols), default=0)
    rows = []
    for i in range(n):
        rows.append({k: (_clean(c[i]) if i < len(c) else "")
                     for k, c in zip(keys, cols)})
    return rows


def with_blank_rows(st: dict, add: str | None = None) -> dict:
    """The rows the page draws: the filled ones, and one empty row of each kind
    to type into (two when the owner asked for more)."""
    out = dict(st)
    tr = [r for r in st["tag_rows"] if r["tag"]]
    sr = [r for r in st["stat_rows"] if r["stat"]]
    tr += [{"tag": "", "op": "yes", "val": ""}] * (2 if add == "tag" else 1)
    sr += [{"stat": "", "op": "gte", "a": "", "b": ""}] * (2 if add == "stat" else 1)
    out["tag_rows"] = [dict(r) for r in tr[:MORE_ROWS + 4]]
    out["stat_rows"] = [dict(r) for r in sr[:MORE_ROWS + 4]]
    return out


# ------------------------------------------------------------ state -> filter --

def _num(text: str, what: str) -> float:
    try:
        v = float(text.replace(",", "."))
    except ValueError:
        raise BuilderError(f"{what}: '{text}' is not a number") from None
    if v != v or v in (float("inf"), float("-inf")):
        raise BuilderError(f"{what}: '{text}' is not a number")
    return v


def _clean_num(v: float):
    return int(v) if float(v).is_integer() else round(v, 6)


def sort_spec(st: dict) -> str:
    return f"{st['sort_key']}:{st['sort_dir']}"


def to_filter(st: dict) -> dict | None:
    """The filter the form describes, or ``None`` when it has no condition yet."""
    leaves = []
    for i, r in enumerate(st["tag_rows"], 1):
        if not r["tag"]:
            continue
        where = f"tag row {i} ({r['tag']})"
        t = tags.REGISTRY.get(r["tag"])
        op = r["op"]
        if t is None:
            raise BuilderError(f"{where}: unknown tag")
        if op in ("yes", "no"):
            leaves.append({"tag": r["tag"], "is": op == "yes"})
        elif op in ("gte", "lte"):
            v = _num(r["val"], where + " percentile")
            if not 0 <= v <= 100:
                raise BuilderError(f"{where}: a percentile is 0 to 100")
            leaves.append({"tag": r["tag"], op: _clean_num(v / 100.0)})
        elif op == "is":
            if not r["val"]:
                raise BuilderError(f"{where}: type the label")
            leaves.append({"tag": r["tag"], "is": r["val"]})
        else:
            raise BuilderError(f"{where}: unknown test '{op}'")
    for i, r in enumerate(st["stat_rows"], 1):
        if not r["stat"]:
            continue
        where = f"stat row {i} ({r['stat']})"
        scale = SCALE.get(r["stat"], 1.0)
        op = r["op"]
        if op in ("gte", "lte"):
            leaves.append({"stat": r["stat"],
                           op: _clean_num(_num(r["a"], where) * scale)})
        elif op in ("between", "comfort"):
            lo, hi = _num(r["a"], where + " low"), _num(r["b"], where + " high")
            if lo > hi:
                raise BuilderError(f"{where}: low is above high")
            if op == "comfort":
                if r["stat"] != "sr":
                    raise BuilderError(f"{where}: comfort only applies to star rating")
                leaves.append({"stat": "sr",
                               "around_comfort": [_clean_num(lo), _clean_num(hi)]})
            else:
                leaves.append({"stat": r["stat"], "between":
                               [_clean_num(lo * scale), _clean_num(hi * scale)]})
        else:
            raise BuilderError(f"{where}: unknown test '{op}'")
    if st["status"]:
        leaves.append({"status": [s for s in filters.RANK_STATUSES
                                  if s in st["status"]]})
    if st["played"]:
        leaves.append({"played": st["played"] == "yes"})
    if not leaves:
        return None
    kids = leaves
    if st["match"] == "any" and len(leaves) > 1:
        kids = [{"any": leaves}]
    if st["dedupe"]:
        kids = kids + [{"set_dedupe": "best"}]
    return {"all": kids}


# ------------------------------------------------------------ filter -> state --

def _leaf_rows(leaf: dict, st: dict) -> bool:
    """Add one simple leaf to ``st``; False when the form cannot show it."""
    keys = set(leaf)
    if "tag" in keys:
        ops = keys - {"tag"}
        if len(ops) != 1:
            return False
        op = next(iter(ops))
        v = leaf[op]
        t = tags.REGISTRY.get(leaf["tag"])
        if t is None:
            return False
        if op == "is":
            if isinstance(v, bool):
                st["tag_rows"].append({"tag": leaf["tag"],
                                       "op": "yes" if v else "no", "val": ""})
            else:
                st["tag_rows"].append({"tag": leaf["tag"], "op": "is", "val": str(v)})
        elif op in ("gte", "lte"):
            st["tag_rows"].append({"tag": leaf["tag"], "op": op,
                                   "val": str(_clean_num(round(v * 100, 4)))})
        else:
            return False
        return True
    if "stat" in keys:
        ops = keys - {"stat"}
        if len(ops) != 1:
            return False
        op = next(iter(ops))
        s = leaf["stat"]
        if s not in STAT_ROWS:
            return False
        scale = SCALE.get(s, 1.0)
        v = leaf[op]
        if op in ("gte", "lte"):
            st["stat_rows"].append({"stat": s, "op": op, "b": "",
                                    "a": str(_clean_num(v / scale))})
        elif op == "between":
            st["stat_rows"].append({"stat": s, "op": op,
                                    "a": str(_clean_num(v[0] / scale)),
                                    "b": str(_clean_num(v[1] / scale))})
        elif op == "around_comfort":
            st["stat_rows"].append({"stat": s, "op": "comfort",
                                    "a": str(_clean_num(v[0])),
                                    "b": str(_clean_num(v[1]))})
        else:
            return False
        return True
    if keys == {"status"}:
        if st["status"]:
            return False
        st["status"] = list(leaf["status"])
        return True
    if keys == {"played"} and not st["played"]:
        st["played"] = "yes" if leaf["played"] else "no"
        return True
    return False


def from_filter(flt, name: str = "", cid: str = "", sort=None) -> dict | None:
    """Form state for a saved filter, or ``None`` when it is not builder-shaped
    (the page then treats it as advanced)."""
    st = blank()
    st.update(name=name, id=cid, dedupe=False)
    try:
        st["sort_key"], st["sort_dir"] = filters.parse_sort(sort)
    except filters.FilterError:
        return None
    if st["sort_key"] not in {c["value"] for c in sort_choices()}:
        return None
    if not (isinstance(flt, dict) and set(flt) == {"all"}
            and isinstance(flt["all"], list)):
        return None
    kids = flt["all"]
    anys = [k for k in kids if isinstance(k, dict) and set(k) == {"any"}]
    if len(anys) > 1:
        return None
    for k in kids:
        if not isinstance(k, dict):
            return None
        if set(k) == {"set_dedupe"}:
            if k["set_dedupe"] == "best":
                st["dedupe"] = True
            continue                      # "all" is the default
        if set(k) == {"any"}:
            if len(kids) - sum(1 for x in kids if set(x) == {"set_dedupe"}) != 1:
                return None               # an any beside other leaves
            if not isinstance(k["any"], list):
                return None
            st["match"] = "any"
            for leaf in k["any"]:
                if not isinstance(leaf, dict) or not _leaf_rows(leaf, st):
                    return None
        elif not _leaf_rows(k, st):
            return None
    if norm(to_filter_safe(st)) != norm(flt):
        return None                       # the form would not reproduce it
    return st


def norm(flt):
    """Order-insensitive form of a builder-shaped filter, for the round trip."""
    if not (isinstance(flt, dict) and isinstance(flt.get("all"), list)):
        return flt
    def one(k):
        if isinstance(k, dict) and set(k) == {"any"} and isinstance(k["any"], list):
            return {"any": sorted(json.dumps(x, sort_keys=True) for x in k["any"])}
        return json.dumps(k, sort_keys=True)
    return {"all": sorted(json.dumps(one(k), sort_keys=True) for k in flt["all"])}


def to_filter_safe(st: dict):
    try:
        return to_filter(st)
    except BuilderError:
        return None


def advanced(name: str = "", cid: str = "", sort=None) -> dict:
    st = blank()
    st.update(name=name, id=cid, advanced=True)
    try:
        st["sort_key"], st["sort_dir"] = filters.parse_sort(sort)
    except filters.FilterError:
        pass
    return st
