"""Smart collections: a saved JSON filter evaluated in SQL over the library.

``docs/collections.md`` section 2 is the design; ``docs/filters.md`` is what is built. A filter is data, never code: a tree of ``all`` / ``any`` /
``not`` nodes over a closed set of leaves, compiled to one parameterised SQL
statement over ``library_beatmaps`` joined to ``map_tags`` and a ``play_facts``
CTE (per md5, for one player). There is no free-text eval, and every column or
tag name that reaches the SQL text was checked against a whitelist first, so a
filter file cannot inject anything.

Rules that make the result trustworthy:

- an unknown tag, stat, operator or key is a :class:`FilterError`, never an
  empty result;
- NULL never matches (``sr`` missing is "cannot rank", not 0);
- the order is a named sort key then md5, so one corpus + one filter gives one
  list, byte for byte;
- members are never stored: they are this evaluation.

The sidecar a saved collection lives in is ``out/filters/<id>.json``
(``{"name", "filter", "sort"?}``); ``save_collection`` writes it (the /collections page), the rest reads it.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import blacklist, recommend, tags

#: first-class ``library_beatmaps`` columns a ``stat`` leaf (and a sort) may name
STATS = (
    "sr", "bpm", "length_ms", "ar", "od", "cs", "hp", "n_objects", "n_circles",
    "n_sliders", "n_spinners", "slider_ratio", "density", "dense_share",
    "stream_share", "jump_share", "bigjump_share", "anti_flow_share",
    "flow_share", "kiai_share", "strain_aim_max", "strain_speed_max",
    "sustained_share", "sustained_max", "sustained_nps",
)
STAT_OPS = ("gte", "lte", "between", "in", "around_comfort")
TAG_OPS = ("gte", "lte", "is")
LEAF_KINDS = ("tag", "stat", "status", "played", "relax_only", "blacklisted",
              "mode", "set_dedupe")
NODE_KINDS = ("all", "any", "not")
RANK_STATUSES = ("ranked", "approved", "loved", "qualified", "pending", "wip",
                 "graveyard")
DEFAULT_SORT = "sr:desc"

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class FilterError(ValueError):
    """A filter that cannot be evaluated; the message names the path."""


def filters_dir(outdir) -> Path:
    return Path(outdir) / "filters"


# ---------------------------------------------------------------- sidecars --

def load_collection(spec: str, outdir) -> dict:
    """``{"id", "name", "filter", "sort"}`` from an id under ``out/filters/`` or
    a path to a JSON file."""
    if ID_RE.match(spec) and not Path(spec).exists():
        path = filters_dir(outdir) / f"{spec}.json"
        cid = spec
    else:
        path = Path(spec)
        cid = path.stem
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise FilterError(f"cannot read {path}: {exc.strerror or exc}") from None
    except ValueError as exc:
        raise FilterError(f"{path}: not valid JSON ({exc})") from None
    if not isinstance(doc, dict) or "filter" not in doc:
        raise FilterError(f"{path}: expected an object with a 'filter' key")
    return {"id": cid, "name": doc.get("name") or cid, "filter": doc["filter"],
            "sort": doc.get("sort")}


#: ids the web routes use as path words
RESERVED_IDS = ("new", "exports", "save", "tags")


def check_name(name) -> str:
    """A collection name is exported byte for byte, so it is checked, never
    trimmed or defaulted. Same rules as ``collection_export._check_name``."""
    if not isinstance(name, str) or not name:
        raise FilterError("a collection needs a name")
    if name != name.strip():
        raise FilterError("the name has a leading or trailing space; it is "
                          "exported exactly as typed")
    if any(ord(c) < 32 for c in name):
        raise FilterError("the name contains a control character")
    return name


def slug(name: str) -> str:
    """A file id suggested by a name: lowercase ascii, ``-`` between words.
    Only the file is named this way; the collection keeps the typed name."""
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s[:48].strip("-")


def save_collection(outdir, cid: str, name: str, flt, sort=None, *,
                    overwrite: bool = False) -> Path:
    """Write ``out/filters/<cid>.json``. The filter is validated first; the
    name is the owner's, exact. Refuses an id that exists unless ``overwrite``,
    and a name another saved filter already uses (an export would refuse it)."""
    if not ID_RE.match(cid or "") or cid in RESERVED_IDS:
        raise FilterError(f"{cid!r} is not a usable id (lowercase letters, "
                          "digits, '-' and '_'; not a reserved word)")
    check_name(name)
    validate(flt)
    parse_sort(sort)
    for other in list_collections(outdir):
        if other["id"] != cid and other.get("name") == name and "error" not in other:
            raise FilterError(f"the filter {other['id']!r} already uses the "
                              f"name {name!r}")
    path = filters_dir(outdir) / f"{cid}.json"
    if path.exists() and not overwrite:
        raise FilterError(f"a saved filter with the id {cid!r} exists; pick "
                          "another file id")
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"name": name, "sort": sort or DEFAULT_SORT, "filter": flt}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n",
                   encoding="utf-8")
    tmp.replace(path)
    return path


def list_collections(outdir) -> list[dict]:
    """The saved filter sidecars (``tags.json`` is the tag overrides, not one)."""
    out = []
    d = filters_dir(outdir)
    for path in sorted(d.glob("*.json")) if d.is_dir() else ():
        if path.name == "tags.json":
            continue
        try:
            out.append(load_collection(str(path), outdir))
        except FilterError as exc:
            out.append({"id": path.stem, "name": path.stem, "error": str(exc)})
    return out


# -------------------------------------------------------------- validation --

def _fail(path, msg):
    raise FilterError(f"{path or 'filter'}: {msg}")


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _walk(node, path, visit):
    """Validate the tree and call ``visit(kind, node, path)`` on every leaf."""
    if not isinstance(node, dict) or not node:
        _fail(path, "expected a non-empty object")
    nodes = [k for k in NODE_KINDS if k in node]
    if nodes:
        if len(node) != 1:
            _fail(path, f"'{nodes[0]}' must be the only key (got {sorted(node)})")
        kind = nodes[0]
        if kind == "not":
            _walk(node["not"], f"{path}.not", visit)
            return
        kids = node[kind]
        if not isinstance(kids, list) or not kids:
            _fail(f"{path}.{kind}", "expected a non-empty list")
        for i, kid in enumerate(kids):
            _walk(kid, f"{path}.{kind}[{i}]", visit)
        return
    kinds = [k for k in LEAF_KINDS if k in node]
    if len(kinds) != 1:
        _fail(path, f"a leaf needs exactly one of {', '.join(LEAF_KINDS)} "
                    f"(got {sorted(node) or 'nothing'})")
    visit(kinds[0], node, path)


def _check_leaf(kind, node, path, known_tags):
    extra = set(node) - {kind}
    if kind == "tag":
        extra -= set(TAG_OPS)
        tag = node["tag"]
        if tag not in known_tags:
            _fail(path, f"unknown tag '{tag}' (known: {', '.join(sorted(known_tags))})")
        t = tags.REGISTRY[tag]
        for op in TAG_OPS:
            if op in node and op != "is":
                if t.type == "label":
                    _fail(path, f"'{tag}' is a label tag: use \"is\": \"<label>\"")
                if not _is_number(node[op]) or not 0 <= node[op] <= 1:
                    _fail(path, f"'{op}' needs a percentile in 0..1")
        if "is" in node:
            ok = (isinstance(node["is"], str) if t.type == "label"
                  else isinstance(node["is"], bool))
            if not ok:
                _fail(path, f"'is' must be "
                      f"{'a label string' if t.type == 'label' else 'true or false'}")
    elif kind == "stat":
        extra -= set(STAT_OPS)
        stat = node["stat"]
        if stat not in STATS:
            _fail(path, f"unknown stat '{stat}' (known: {', '.join(STATS)})")
        ops = [op for op in STAT_OPS if op in node]
        if not ops:
            _fail(path, f"stat '{stat}' needs one of {', '.join(STAT_OPS)}")
        for op in ("gte", "lte"):
            if op in node and not _is_number(node[op]):
                _fail(path, f"'{op}' must be a number")
        for op in ("between", "around_comfort"):
            if op in node:
                v = node[op]
                if not (isinstance(v, list) and len(v) == 2
                        and all(_is_number(x) for x in v) and v[0] <= v[1]):
                    _fail(path, f"'{op}' must be [lo, hi] numbers with lo <= hi")
        if "in" in node and not (isinstance(node["in"], list) and node["in"]
                                 and all(_is_number(x) for x in node["in"])):
            _fail(path, "'in' must be a non-empty list of numbers")
        if "around_comfort" in node and stat != "sr":
            _fail(path, "'around_comfort' only applies to stat 'sr'")
    elif kind == "status":
        bad = node["status"]
        if not (isinstance(bad, list) and bad
                and all(s in RANK_STATUSES for s in bad)):
            _fail(path, f"'status' must be a non-empty list of "
                        f"{', '.join(RANK_STATUSES)}")
    elif kind in ("played", "relax_only", "blacklisted"):
        if not isinstance(node[kind], bool):
            _fail(path, f"'{kind}' must be true or false")
    elif kind == "mode":
        if node["mode"] not in (0, 1, 2, 3) or isinstance(node["mode"], bool):
            _fail(path, "'mode' must be 0, 1, 2 or 3")
    elif kind == "set_dedupe":
        if node["set_dedupe"] not in ("best", "all"):
            _fail(path, "'set_dedupe' must be \"best\" or \"all\"")
    if extra:
        _fail(path, f"unexpected key(s) {sorted(extra)} on a '{kind}' leaf")


def validate(flt) -> dict:
    """Check a filter and describe what it needs.

    Returns ``{"tags", "has_mode", "has_blacklisted", "needs_comfort",
    "set_dedupe"}`` or raises :class:`FilterError`. ``set_dedupe`` applies to the
    whole result, so it is only legal as a direct child of the root ``all`` (or
    as the root itself).
    """
    known = set(tags.REGISTRY)
    info = {"tags": [], "has_mode": False, "has_blacklisted": False,
            "needs_comfort": False, "set_dedupe": "all"}

    root_kids = ()
    if isinstance(flt, dict) and set(flt) == {"all"} and isinstance(flt["all"], list):
        root_kids = tuple(id(k) for k in flt["all"])

    def visit(kind, node, path):
        _check_leaf(kind, node, path, known)
        if kind == "tag" and node["tag"] not in info["tags"]:
            info["tags"].append(node["tag"])
        elif kind == "mode":
            info["has_mode"] = True
        elif kind == "blacklisted":
            info["has_blacklisted"] = True
        elif kind == "stat" and "around_comfort" in node:
            info["needs_comfort"] = True
        elif kind == "set_dedupe":
            if not (id(node) in root_kids or node is flt):
                _fail(path, "'set_dedupe' applies to the whole result: put it "
                            "directly under the root 'all'")
            info["set_dedupe"] = node["set_dedupe"]

    _walk(flt, "filter", visit)
    return info


def parse_sort(spec) -> tuple[str, str]:
    """``"sr:desc"`` / ``"tag:streamy"`` / ``"length_ms"`` -> (key, direction).

    Without a direction ``sr`` and tag scores sort high-first, other stats
    low-first. The tie-break is always md5, so the order is total.
    """
    spec = spec or DEFAULT_SORT
    if not isinstance(spec, str):
        raise FilterError("sort: expected a string like 'sr:desc'")
    key, direction = spec, None
    if spec.endswith((":asc", ":desc")):
        key, _, direction = spec.rpartition(":")
    if key.startswith("tag:"):
        if key[4:] not in tags.REGISTRY:
            raise FilterError(f"sort: unknown tag '{key[4:]}'")
        if tags.REGISTRY[key[4:]].type == "label":
            raise FilterError(f"sort: '{key[4:]}' is a label tag, not a score")
    elif key not in STATS:
        raise FilterError(f"sort: unknown key '{key}' (a stat or 'tag:<id>')")
    if direction is None:
        direction = "desc" if key == "sr" or key.startswith("tag:") else "asc"
    return key, direction


# ------------------------------------------------------------- compilation --

_BLOCKED = ("(l.beatmap_md5 IN (SELECT md5 FROM bm) OR "
            "l.set_id IN (SELECT sid FROM bs))")


class _Compiler:
    def __init__(self, comfort):
        self.comfort = comfort
        self.params: list = []

    def p(self, value) -> str:
        self.params.append(value)
        return "?"

    def node(self, node) -> str:
        if "all" in node or "any" in node:
            kind = "all" if "all" in node else "any"
            parts = [self.node(k) for k in node[kind]
                     if not (isinstance(k, dict) and "set_dedupe" in k)]
            if not parts:
                return "1"
            return "(" + (" AND " if kind == "all" else " OR ").join(parts) + ")"
        if "not" in node:
            return f"(NOT {self.node(node['not'])})"
        return self.leaf(node)

    def leaf(self, n) -> str:
        if "tag" in n:
            return self.tag(n)
        if "stat" in n:
            return self.stat(n)
        if "status" in n:
            return "l.rank_status IN (" + ",".join(self.p(s) for s in n["status"]) + ")"
        if "played" in n:
            return "(pf.md5 IS NOT NULL)" if n["played"] else "(pf.md5 IS NULL)"
        if "relax_only" in n:
            cond = "(pf.md5 IS NOT NULL AND pf.attempts = pf.relax_attempts)"
            return cond if n["relax_only"] else f"(NOT {cond})"
        if "blacklisted" in n:
            return _BLOCKED if n["blacklisted"] else f"(NOT {_BLOCKED})"
        if "mode" in n:
            return f"(l.mode = {self.p(n['mode'])})"
        return "1"

    def tag(self, n) -> str:
        conds = ["t.beatmap_md5 = l.beatmap_md5", f"t.tag_id = {self.p(n['tag'])}"]
        t = tags.REGISTRY[n["tag"]]
        if "gte" in n:
            conds.append(f"t.value >= {self.p(n['gte'])}")
        if "lte" in n:
            conds.append(f"t.value <= {self.p(n['lte'])}")
        if "is" in n:
            if t.type == "label":
                conds.append(f"t.label = {self.p(n['is'])}")
            else:
                conds.append(f"t.flag = {self.p(1 if n['is'] else 0)}")
        elif "gte" not in n and "lte" not in n:
            conds.append("t.flag = 1" if t.type == "bool" else "t.label IS NOT NULL")
        return "EXISTS (SELECT 1 FROM map_tags t WHERE " + " AND ".join(conds) + ")"

    def stat(self, n) -> str:
        col = f"l.{n['stat']}"                 # whitelisted in validate()
        parts = []
        if "gte" in n:
            parts.append(f"{col} >= {self.p(n['gte'])}")
        if "lte" in n:
            parts.append(f"{col} <= {self.p(n['lte'])}")
        if "between" in n:
            lo, hi = n["between"]
            parts.append(f"{col} BETWEEN {self.p(lo)} AND {self.p(hi)}")
        if "in" in n:
            parts.append(f"{col} IN (" + ",".join(self.p(v) for v in n["in"]) + ")")
        if "around_comfort" in n:
            lo, hi = n["around_comfort"]
            parts.append(f"{col} BETWEEN {self.p(self.comfort + lo)} "
                         f"AND {self.p(self.comfort + hi)}")
        return "(" + " AND ".join(parts) + ")"


def _order(sort_key, direction, alias_value="sort_value") -> str:
    d = "ASC" if direction == "asc" else "DESC"
    return f"({alias_value} IS NULL), {alias_value} {d}, beatmap_md5 ASC"


def compile_query(flt, *, comfort=None, player=None, blocked_maps=(),
                  blocked_sets=(), sort=None, limit=None) -> tuple[str, list, dict]:
    """``(sql, params, info)``; ``info`` is :func:`validate`'s result."""
    info = validate(flt)
    key, direction = parse_sort(sort)
    if info["needs_comfort"] and comfort is None:
        raise FilterError("an 'around_comfort' leaf needs play history to resolve "
                          "your comfort star rating (none found for this player)")
    c = _Compiler(comfort)
    # the CTEs come first in the text, so their parameters do too
    ctes = []
    ctes.append("play_facts(md5, attempts, relax_attempts) AS (SELECT beatmap_md5, "
                f"COUNT(*), COALESCE(SUM(is_relax), 0) FROM runs WHERE player = "
                f"{c.p(player)} GROUP BY beatmap_md5)")
    if blocked_maps:
        ctes.append("bm(md5) AS (VALUES " + ",".join(f"({c.p(m)})"
                                                     for m in blocked_maps) + ")")
    else:
        ctes.append("bm(md5) AS (SELECT NULL WHERE 0)")
    if blocked_sets:
        ctes.append("bs(sid) AS (VALUES " + ",".join(f"({c.p(int(s))})"
                                                     for s in blocked_sets) + ")")
    else:
        ctes.append("bs(sid) AS (SELECT NULL WHERE 0)")

    # the sort-tag join sits before WHERE in the text, so its parameter goes first
    join = ""
    if key.startswith("tag:"):
        join = (" LEFT JOIN map_tags st ON st.beatmap_md5 = l.beatmap_md5 "
                f"AND st.tag_id = {c.p(key[4:])}")
        value = "st.value"
    else:
        value = f"l.{key}"                     # whitelisted in parse_sort()
    where = [f"({c.node(flt)})"]
    if not info["has_mode"]:
        where.append("l.mode = 0")
    if not info["has_blacklisted"]:
        where.append(f"NOT {_BLOCKED}")

    inner = (f"SELECT l.beatmap_md5, l.set_id, l.beatmap_id, l.title, l.artist, "
             f"l.version, l.creator, l.sr, l.bpm, l.length_ms, l.n_objects, "
             f"l.rank_status, {value} AS sort_value FROM library_beatmaps l "
             f"LEFT JOIN play_facts pf ON pf.md5 = l.beatmap_md5{join} "
             f"WHERE {' AND '.join(where)}")
    if info["set_dedupe"] == "best":
        inner = ("SELECT * FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY "
                 "COALESCE(CAST(set_id AS TEXT), 'md5:' || beatmap_md5) ORDER BY "
                 f"{_order(key, direction)}) AS rn FROM ({inner})) WHERE rn = 1")
    sql = "WITH " + ", ".join(ctes) + f" SELECT * FROM ({inner}) ORDER BY " \
        + _order(key, direction)
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    return sql, c.params, info


# -------------------------------------------------------------- evaluation --

def evaluate(conn, outdir, flt, *, player=None, sort=None, limit=None) -> dict:
    """The members of a filter, in order, plus everything needed to audit them.

    ``conn`` may be read-only. The result is JSON-serialisable and
    deterministic: same index + same sidecars + same filter = the same bytes.
    """
    info = validate(flt)
    player = player or recommend.default_player(conn)
    comfort = None
    if info["needs_comfort"] and player:
        comfort = recommend.comfort_for(conn, player).get("comfort_sr")
    blocked = blacklist.load(outdir)
    sql, params, info = compile_query(
        flt, comfort=comfort, player=player,
        blocked_maps=sorted(blocked["maps"]), blocked_sets=sorted(blocked["sets"]),
        sort=sort, limit=limit)
    key, direction = parse_sort(sort)
    warnings = []
    if info["tags"]:
        if not tags.has_table(conn) or not conn.execute(
                "SELECT 1 FROM map_tags LIMIT 1").fetchone():
            warnings.append("no tags stored yet: run `osu-critique tags refresh`")
        else:
            for tid in info["tags"]:
                if not conn.execute("SELECT 1 FROM map_tags WHERE tag_id = ? "
                                    "LIMIT 1", (tid,)).fetchone():
                    why = ("no model trained" if tid == "aimslop"
                           else "no map could be scored (or run `tags refresh`)")
                    warnings.append(f"tag '{tid}' has no rows: {why}")
    rows = [dict(r) for r in conn.execute(sql, params)]
    views = _tag_views(conn, info["tags"])
    maps = []
    for r in rows:
        r.pop("rn", None)
        r.pop("sort_value", None)
        r["tags"] = {tid: views.get((r["beatmap_md5"], tid)) for tid in info["tags"]}
        maps.append(r)
    return {"filter": flt, "player": player, "comfort_sr": comfort,
            "sort": f"{key}:{direction}", "set_dedupe": info["set_dedupe"],
            "n": len(maps), "warnings": warnings, "maps": maps}


def _tag_views(conn, tag_ids) -> dict:
    if not tag_ids or not tags.has_table(conn):
        return {}
    marks = ",".join("?" for _ in tag_ids)
    return {(r[0], r[1]): {"value": r[2], "flag": r[3], "label": r[4]}
            for r in conn.execute(
                "SELECT beatmap_md5, tag_id, value, flag, label FROM map_tags "
                f"WHERE tag_id IN ({marks})", list(tag_ids))}


def render_text(result: dict, name: str | None = None) -> str:
    """The human listing; ``--json`` prints the dict itself."""
    head = f"collection {name}" if name else "filter"
    lines = [f"{head}: {result['n']} maps (sort {result['sort']}, "
             f"set_dedupe {result['set_dedupe']})"]
    if result["comfort_sr"] is not None:
        lines.append(f"  comfort {result['comfort_sr']:.2f}* for {result['player']}")
    for w in result["warnings"]:
        lines.append(f"  ! {w}")
    for m in result["maps"]:
        sr = f"{m['sr']:.2f}*" if m["sr"] is not None else "  n/a"
        mins, secs = divmod(int((m["length_ms"] or 0) / 1000), 60)
        tag_txt = " ".join(
            f"{tid}={_fmt_tag(v)}" for tid, v in sorted(m["tags"].items()))
        lines.append(f"  {m['beatmap_md5'][:8]}  {sr:>7}  {mins}:{secs:02d}  "
                     f"{m['artist'] or '?'} - {m['title'] or '?'} "
                     f"[{m['version'] or '?'}]" + (f"  {tag_txt}" if tag_txt else ""))
    return "\n".join(lines)


def _fmt_tag(v):
    if v is None:
        return "-"
    if v["label"] is not None:
        return v["label"]
    return f"{v['value']:.2f}"
