"""View models for the web frontend.

Templates get plain dicts; this module is the only place that knows SQL and the
artifact layout. Nothing here computes analysis: numbers come from the index
(a projection of the artifacts) or straight out of one metrics JSON.
"""
from __future__ import annotations

import json
from pathlib import Path

from .. import timeutil
from ..index import get_beatmap, get_library_beatmap, get_run, map_sr, runs_for_map

#: cards per /maps page (the pager does the rest; 800 covers is a phone-killer)
MAPS_PER_PAGE = 60

#: Every ordering the list page offers, as (key, SQL, label).
SORTS = {
    "recent": ("last_played DESC", "recent"),
    "accuracy": ("best_acc DESC", "accuracy"),
    "sr": ("sr DESC", "star rating"),
    "attempts": ("attempts DESC", "attempts"),
    "pp": ("best_pp DESC", "pp"),
}


def _fmt_when(iso):
    """A ``played_at`` (naive UTC) in local time."""
    return timeutil.play_label(iso) or "—"


def _row_dict(row) -> dict:
    return {k: row[k] for k in row.keys()}


def _metrics_at(path):
    """Load one artifact; None when it vanished (the index can be stale)."""
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _decorate_run(run: dict) -> dict:
    run["when"] = _fmt_when(run.get("played_at"))
    run["acc_pct"] = (run["accuracy"] or 0) * 100 if run.get("accuracy") is not None else None
    run["miss"] = _misses(run.get("counts_recorded_json"))
    return run


def _misses(counts_json):
    try:
        return int((json.loads(counts_json or "{}") or {}).get("miss") or 0)
    except (ValueError, TypeError):
        return 0


# ------------------------------------------------------------------- list ----

def list_maps(conn, q=None, sort="recent", status=None, trust_only=False,
              limit=MAPS_PER_PAGE, offset=0, player=None) -> dict:
    """One card per beatmap, aggregated over its canonical plays.

    ``player`` (the pinned one) restricts every figure to that player. Best and
    average are over completed non-Relax plays; Relax has its own best. The SR
    is the map's NM SR, never a DT play's.
    """
    order_sql, order_label = SORTS.get(sort, SORTS["recent"])
    where = ["r.beatmap_md5 <> ''"]
    args = []
    if player is not None:
        where.append("r.player = ?")
        args.append(player)
    if q:
        needle = f"%{q.strip()}%"
        where.append("(b.title LIKE ? OR b.artist LIKE ? OR b.title_unicode LIKE ? "
                     "OR b.artist_unicode LIKE ? OR r.map_name LIKE ?)")
        args += [needle] * 5
    if status:
        where.append("r.rank_status = ?")
        args.append(status)
    if trust_only:
        where.append("r.trust_ok = 1")

    latest = ("(SELECT r2.rank_status FROM runs r2 WHERE r2.beatmap_md5 = r.beatmap_md5 "
              " ORDER BY r2.played_at DESC, r2.mtime DESC LIMIT 1)")
    normal = "COALESCE(r.is_relax, 0) = 0 AND COALESCE(r.failed, 0) = 0"
    relax = "COALESCE(r.is_relax, 0) = 1 AND COALESCE(r.failed, 0) = 0"
    sql = f"""
        SELECT r.beatmap_md5 AS md5,
               b.title, b.title_unicode, b.artist, b.artist_unicode, b.version,
               b.creator, b.set_id, b.metadata_missing,
               COUNT(*) AS attempts,
               MAX(CASE WHEN {normal} THEN r.accuracy END) AS best_acc,
               AVG(CASE WHEN {normal} THEN r.accuracy END) AS avg_acc,
               MAX(CASE WHEN {relax} THEN r.accuracy END) AS relax_best_acc,
               MAX(r.played_at) AS last_played,
               MAX(CASE WHEN {normal} THEN r.pp END) AS best_pp,
               COALESCE(lb.sr, MAX(CASE WHEN r.mod_family = 'NM' THEN r.sr END)) AS sr,
               {latest} AS rank_status,
               (SELECT MAX(r3.map_name) FROM runs r3
                 WHERE r3.beatmap_md5 = r.beatmap_md5) AS map_name
        FROM plays r LEFT JOIN beatmaps b ON b.beatmap_md5 = r.beatmap_md5
             LEFT JOIN library_beatmaps lb ON lb.beatmap_md5 = r.beatmap_md5
        WHERE {' AND '.join(where)}
        GROUP BY r.beatmap_md5
        ORDER BY {order_sql}, md5
        LIMIT ? OFFSET ?
    """
    rows = [_row_dict(r) for r in conn.execute(sql, (*args, limit, offset))]
    total = conn.execute(
        f"SELECT COUNT(DISTINCT r.beatmap_md5) FROM plays r "
        f"LEFT JOIN beatmaps b ON b.beatmap_md5 = r.beatmap_md5 "
        f"WHERE {' AND '.join(where)}", args).fetchone()[0]
    for row in rows:
        row["title_display"] = _title(row)
        row["acc_pct"] = (row["best_acc"] or 0) * 100 if row["best_acc"] is not None else None
        row["relax_pct"] = (100 * row["relax_best_acc"]
                            if row["relax_best_acc"] is not None else None)
        row["last"] = _fmt_when(row["last_played"])
    _attach_first_last(conn, rows, player)
    return {"maps": rows, "total": total, "limit": limit, "offset": offset,
            "has_next": offset + len(rows) < total,
            "sort": sort if sort in SORTS else "recent", "sort_label": order_label}


def _attach_first_last(conn, rows, player) -> None:
    """Each card's latest completed non-Relax accuracy and the change since the first.

    ``last_acc_pct`` is the newest such play; ``delta_pp`` (latest minus first, in
    percentage points) only when there are at least two of them.
    """
    md5s = [r["md5"] for r in rows]
    for r in rows:
        r["last_acc_pct"] = r["delta_pp"] = None
        r["n_scored"] = 0
    if not md5s:
        return
    sql = ("SELECT beatmap_md5, accuracy FROM plays WHERE accuracy IS NOT NULL "
           "AND COALESCE(is_relax, 0) = 0 AND COALESCE(failed, 0) = 0 "
           f"AND beatmap_md5 IN ({','.join('?' * len(md5s))})")
    args = list(md5s)
    if player is not None:
        sql += " AND player = ?"
        args.append(player)
    sql += " ORDER BY played_at, run_id"
    seq: dict[str, list] = {}
    for md5, acc in conn.execute(sql, args):
        seq.setdefault(md5, []).append(acc)
    for r in rows:
        accs = seq.get(r["md5"]) or []
        r["n_scored"] = len(accs)
        if accs:
            r["last_acc_pct"] = 100 * accs[-1]
        if len(accs) >= 2:
            r["delta_pp"] = 100 * (accs[-1] - accs[0])


def _title(row) -> str:
    """``Artist - Title`` from the .osu metadata, falling back to the metrics."""
    artist = row.get("artist_unicode") or row.get("artist")
    title = row.get("title_unicode") or row.get("title")
    if artist and title:
        return f"{artist} - {title}"
    return row.get("map_name") or "unknown map"


# -------------------------------------------------------------------- map ----

def map_page(conn, md5: str, sort: str = "played_at",
             player: str | None = None) -> dict | None:
    """One map: the (pinned) player's attempts, best over completed non-Relax
    plays, the Relax best apart, and the map's NM SR."""
    bm_row = get_beatmap(conn, md5)
    attempts = [_decorate_run(_row_dict(r))
                for r in runs_for_map(conn, md5, order=sort, player=player)]
    others = 0
    if player is not None:
        others = conn.execute("SELECT COUNT(*) FROM plays WHERE beatmap_md5 = ? "
                              "AND player IS NOT ?", (md5, player)).fetchone()[0]
    # ``beatmaps`` holds played maps only: one you never played is known from
    # the library scan
    lib = get_library_beatmap(conn, md5) if not attempts or bm_row is None else None
    if not attempts and bm_row is None and lib is None and not others:
        return None
    beatmap = _row_dict(bm_row) if bm_row is not None else {
        "beatmap_md5": md5, "title": None, "artist": None, "version": None,
        "creator": None, "set_id": None, "metadata_missing": 1,
        "background": None, "beatmap_id": None, "mode": None, "map_path": None,
        **({k: lib[k] for k in ("title", "artist", "version", "creator", "set_id",
                                "beatmap_id", "mode")} if lib is not None else {}),
    }
    normal = [a for a in attempts if a.get("accuracy") is not None
              and not a.get("is_relax") and not a.get("failed")]
    relax = [a for a in attempts if a.get("accuracy") is not None
             and a.get("is_relax") and not a.get("failed")]
    best = max(normal, key=lambda a: a["accuracy"], default=None)
    relax_best = max(relax, key=lambda a: a["accuracy"], default=None)
    accs = [a["accuracy"] for a in normal]
    sr = map_sr(conn, md5)
    status = attempts[0]["rank_status"] if attempts else (
        lib["rank_status"] if lib is not None else None)
    page = {
        "beatmap": beatmap,
        "md5": md5,
        "attempts": attempts,
        "n_attempts": len(attempts),
        "best": best,
        "relax_best": relax_best,
        "other_players": others,
        "avg_acc": sum(accs) / len(accs) if accs else None,
        "sr": sr,
        "status": status,
        "untrusted": sum(1 for a in attempts if not a["trust_ok"]),
        "title_display": _title(beatmap),
        "sort": sort if sort in ("played_at", "accuracy", "ur") else "played_at",
        "cross_attempt": None,
        "annotations": [],          # 0.14.0
    }
    if len(attempts) >= 2:
        page["cross_attempt"] = _cross_attempt(attempts)
    page["progress"] = progress_plot(normal)
    return page


def progress_plot(normal: list, w: int = 640, h: int = 180) -> dict | None:
    """Accuracy per completed non-Relax attempt, oldest first, as SVG coordinates.

    ``None`` below two attempts. The y range is padded to whole percent so the
    axis labels are round; the best attempt is flagged. ``first``/``latest``/
    ``delta_pp`` give the first→latest change in percentage points. ``xp`` is a
    point's place in percent of the plot's width: the map page stretches the
    spacing, never the drawing.
    """
    import math

    seq = sorted(normal, key=lambda a: (a.get("played_at") or "", a.get("run_id") or ""))
    if len(seq) < 2:
        return None
    accs = [100 * a["accuracy"] for a in seq]
    lo, hi = math.floor(min(accs)), math.ceil(max(accs))
    if hi - lo < 2:
        lo, hi = hi - 2, hi
    pad_l, pad_r, pad_t, pad_b = 44, 10, 10, 22
    iw, ih = w - pad_l - pad_r, h - pad_t - pad_b
    n = len(seq)
    best_i = max(range(n), key=lambda i: accs[i])

    def x(i):
        return pad_l + (iw * i / (n - 1))

    def y(v):
        return pad_t + ih * (hi - v) / (hi - lo)

    points = [{"x": round(x(i), 1), "y": round(y(v), 1), "acc": v,
               "run_id": seq[i].get("run_id"), "when": seq[i].get("when"),
               "best": i == best_i, "mods": seq[i].get("mod_string"),
               "xp": round(100 * i / (n - 1), 2), "miss": seq[i].get("miss") or 0}
              for i, v in enumerate(accs)]
    step = max(1, (hi - lo) // 4)
    ticks = [{"y": round(y(v), 1), "label": f"{v}%"} for v in range(lo, hi + 1, step)]
    return {"w": w, "h": h, "pad_l": pad_l, "pad_r": pad_r, "pad_t": pad_t,
            "bottom": h - pad_b, "points": points, "ticks": ticks,
            "path": " ".join(f"{p['x']},{p['y']}" for p in points),
            "first": accs[0], "latest": accs[-1],
            "delta_pp": accs[-1] - accs[0], "n": n}


def _cross_attempt(attempts: list[dict]) -> dict | None:
    from ..metrics.attempts import build

    rows = []
    for a in attempts:
        metrics = _metrics_at(a["json_path"])
        if metrics is not None:
            rows.append((a["json_path"], metrics))
    if len(rows) < 2:
        return None
    try:
        block = build(rows)
    except Exception:  # a shape change in one artifact must not kill the page
        return None
    mp = next((m for m in block["maps"] if m["n_attempts"] >= 2), None)
    if mp is not None:
        # the three biggest moves between first and latest attempt, either way
        reported = [r for r in (mp.get("families") or []) + (mp.get("shapes") or [])
                    if r.get("reported") and r.get("delta_pts") is not None]
        reported.sort(key=lambda r: (-abs(r["delta_pts"]), r["name"]))
        mp["top"] = reported[:3]
    return mp


# -------------------------------------------------------------------- run ----

def _target(report_sections: list) -> dict | None:
    """The one actionable thing: the critique's primary-target line, plus the
    few pattern rows behind it. Both are lifted out of the ``patterns`` section,
    so the page and ``osu-critique report`` can never disagree."""
    sec = next((x for x in report_sections if x["id"] == "patterns"), None)
    if sec is None:
        return None
    note = next((i for i in sec["items"] if i["kind"] == "note"), None)
    table = next((i for i in sec["items"] if i["kind"] == "table"), None)
    if note is None:
        return None
    return {"note": note,
            "columns": table["columns"] if table else [],
            "rows": table["rows"][:4] if table else []}


#: The object table shows the rows worth looking at, not 900 300s.
INTERESTING = ("miss", "100", "50")


def run_page(conn, run_id: str) -> dict | None:
    row = get_run(conn, run_id)
    if row is None:
        return None
    run = _decorate_run(_row_dict(row))
    metrics = _metrics_at(run["json_path"]) or {}
    objects = _objects(run)
    interesting = [o for o in objects if o.get("result") in INTERESTING]
    report_sections = []
    if metrics:
        try:
            from ..report_sections import sections as build_sections
            from ..report_sections import to_text
            report_sections = build_sections(metrics)
        except Exception:
            report_sections = []
    beatmap = _row_dict(get_beatmap(conn, run["beatmap_md5"])) if run["beatmap_md5"] else None
    title = _title(beatmap) if beatmap else None
    if title and beatmap.get("version"):
        title = f"{title} [{beatmap['version']}]"
    from .boards import build as build_boards

    boards = (build_boards(metrics, objects) if objects else
              {"playfield": {"w": 512.0, "h": 384.0}, "misses": [],
               "heat": [], "good": []})
    duration = max((o.get("t") or 0) for o in objects) if objects else 0
    return {
        "run": run,
        "target": _target(report_sections),
        "metrics": metrics,
        "beatmap": beatmap,
        "title_display": title or run.get("map_name") or "run",
        "rows_scale": float((metrics.get("time_base") or {}).get("rows_scale") or 1.0),
        "duration_ms": duration,
        "boards": boards,
        "report_sections": report_sections,
        "report_text": (to_text(metrics, report_sections)
                        if report_sections else ""),
        "n_report_sections": sum(1 for sec in report_sections
                                 if any(item.get("tone") != "headline"
                                        for item in sec["items"])),
        "objects": objects,
        "interesting": interesting,
        "n_interesting": len(interesting),
        "n_objects": len(objects),
        "objects_available": bool(objects),
        "trust": run["trust_ok"] == 1,
        "annotations": [],          # 0.14.0
        "critique": None,           # 0.15.0
    }


#: One rail entry per block a reader might want to jump to. The counts are what
#: the block holds, never a metric that is already on the cards above.
def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def run_neighbours(conn, run: dict) -> dict:
    """The same player's previous and next run (by time), and this run's place
    among their completed non-Relax plays of this map, by accuracy."""
    out = {"prev": None, "next": None, "rank": None, "of": 0, "rank_label": None}
    player, when, rid = run.get("player"), run.get("played_at"), run.get("run_id")
    if when is not None:
        for key, cmp, order in (("prev", "<", "DESC"), ("next", ">", "ASC")):
            row = conn.execute(
                f"SELECT run_id, map_name FROM plays WHERE player IS ? AND "
                f"(played_at {cmp} ? OR (played_at = ? AND run_id {cmp} ?)) "
                f"ORDER BY played_at {order}, run_id {order} LIMIT 1",
                (player, when, when, rid)).fetchone()
            if row:
                out[key] = {"run_id": row[0], "map": row[1]}
    md5 = run.get("beatmap_md5")
    if md5:
        accs = conn.execute(
            "SELECT run_id, accuracy FROM plays WHERE beatmap_md5 = ? AND player IS ? "
            "AND accuracy IS NOT NULL AND COALESCE(is_relax, 0) = 0 "
            "AND COALESCE(failed, 0) = 0 ORDER BY accuracy DESC, played_at",
            (md5, player)).fetchall()
        out["of"] = len(accs)
        ids = [r[0] for r in accs]
        if rid in ids and len(ids) > 1:
            out["rank"] = ids.index(rid) + 1
            out["rank_label"] = ("best" if out["rank"] == 1
                                 else f"{_ordinal(out['rank'])} best")
    return out


def run_toc(page: dict) -> list:
    notes = page.get("notes") or {}
    entries = [{"id": "stats", "label": "summary"}]
    if page.get("target"):
        entries.append({"id": "target", "label": "what to work on"})
    entries.append({"id": "chart", "label": "hit error"})
    if page.get("boards", {}).get("misses"):
        entries.append({"id": "boards", "label": "near-misses",
                        "count": len(page["boards"]["misses"])})
    if page.get("objects_available"):
        entries.append({"id": "objects", "label": "every note",
                        "count": page.get("n_interesting") or 0})
    entries.append({"id": "critique", "label": "ask a model"})
    if page.get("n_report_sections"):
        entries.append({"id": "report", "label": "full text report",
                        "count": page["n_report_sections"]})
    n_notes = len(notes.get("map") or []) + len(notes.get("run") or [])
    entries.append({"id": "annotations", "label": "notes", "count": n_notes})
    return entries


def map_tabs(page: dict) -> list:
    """The map page's tabs (``mapview.TABS``), with the counts worth a glance."""
    notes = page.get("notes") or {}
    return [{"id": "overview", "label": "overview"},
            {"id": "attempts", "label": "attempts", "count": page.get("n_attempts") or 0},
            {"id": "patterns", "label": "patterns"},
            {"id": "notes", "label": "notes", "count": len(notes.get("map") or [])}]


# --------------------------------------------------------------- critique --

def critique_candidates(conn, picked_runs: set, picked_maps: set, query: str = "",
                        limit: int = 40, runs_offset: int = 0,
                        maps_offset: int = 0, min_attempts: int = 0) -> dict:
    """What the pickers offer: replays and maps, paged, minus what is picked.

    Paging is by offset and the picked ids are excluded *in SQL*, so a page
    boundary cannot repeat a row that a previous page already showed. One extra
    row is fetched to answer "is there more" without a COUNT.
    """
    like = f"%{query.strip()}%" if query.strip() else "%"

    def not_in(values):
        if not values:
            return "", ()
        return f" AND run_id NOT IN ({','.join('?' * len(values))})", tuple(values)

    clause, args = not_in(sorted(picked_runs))
    # ``plays`` has one row per run id, so a duplicate export of a replay is
    # offered once and paging never spends offsets on it.
    runs = [dict(row) for row in conn.execute(
        "SELECT run_id, beatmap_md5, map_name, played_at, mod_string, accuracy "
        "FROM plays WHERE map_name LIKE ?" + clause +
        " ORDER BY played_at DESC, run_id LIMIT ? OFFSET ?",
        (like, *args, limit + 1, max(0, runs_offset)))]
    runs_more = len(runs) > limit
    runs = runs[:limit]
    for doc in runs:
        doc["when"] = timeutil.play_label(doc.get("played_at"))

    clause, args = (f" AND beatmap_md5 NOT IN ({','.join('?' * len(picked_maps))})",
                    tuple(sorted(picked_maps))) if picked_maps else ("", ())
    having = " HAVING COUNT(*) >= ?" if min_attempts and min_attempts >= 2 else ""
    having_args = (min_attempts,) if having else ()
    maps = [dict(row) for row in conn.execute(
        "SELECT beatmap_md5 AS md5, COUNT(*) AS plays, "
        "MAX(CASE WHEN COALESCE(is_relax, 0) = 0 AND COALESCE(failed, 0) = 0 "
        "THEN accuracy END) AS best, "
        "MAX(played_at) AS last, MAX(map_name) AS name FROM plays "
        "WHERE beatmap_md5 != '' AND map_name LIKE ?" + clause +
        " GROUP BY beatmap_md5" + having +
        " ORDER BY plays DESC, last DESC, md5 LIMIT ? OFFSET ?",
        (like, *args, *having_args, limit + 1, max(0, maps_offset)))]
    maps_more = len(maps) > limit
    maps = maps[:limit]
    for doc in maps:
        doc["when"] = timeutil.play_label(doc.get("last"), with_time=False)

    return {"runs": runs, "maps": maps,
            "runs_more": runs_more, "maps_more": maps_more}


def answers(conn, limit: int = 50) -> list[dict]:
    """Stored answers, newest first — the metadata mirror, not the files."""
    try:
        rows = conn.execute(
            "SELECT hash, created, model, question, n_runs, n_maps, first_played, "
            "last_played, bytes FROM answers ORDER BY created DESC, hash LIMIT ?",
            (limit,)).fetchall()
    except Exception:      # an index from before the answers table existed
        return []
    out = []
    for row in rows:
        doc = dict(row)
        doc["span"] = " → ".join(timeutil.play_label(x, with_time=False)
                                 for x in (doc.get("first_played"),
                                           doc.get("last_played")) if x)
        out.append(doc)
    return out


def report_text(run_row: dict) -> str | None:
    """The deterministic report as the CLI prints it, for the copy button."""
    metrics = _metrics_at(run_row.get("json_path") or "") or {}
    if not metrics:
        return None
    from ..report_sections import sections, to_text
    return to_text(metrics, sections(metrics))


def _objects(run: dict) -> list:
    path = run.get("objects_path")
    if not path or not Path(path).is_file():
        return []
    try:
        with open(path) as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return []
    rows = doc.get("objects") if isinstance(doc, dict) else doc
    return rows if isinstance(rows, list) else []
