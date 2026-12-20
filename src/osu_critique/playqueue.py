"""The play-next queue: maps you picked to play, in your order.

A recommendation is gone as soon as the build moves on. The queue holds the
picks you actually mean to play, so they survive the next rebuild. Each entry
tracks itself against your plays: after an attempt it shows the result and
offers a retry (through ``/open``) or "done".

Authored data, so it lives in a sidecar, ``out/queue.json``, the same way the
blacklist does. ``added`` is naive UTC, the clock ``played_at`` uses
(:mod:`timeutil`). "Played since queued" is then a plain string comparison.

The file is the whole truth. Nothing is mirrored into the index, because no
query joins on it.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import timeutil
from .fsutil import write_json_atomic

SIDECAR_VERSION = 1
#: a queue longer than this is a backlog, not a plan; adds past it are refused
MAX_ITEMS = 50
_MD5 = re.compile(r"[0-9a-f]{32}")


def path(outdir) -> Path:
    return Path(outdir) / "queue.json"


def _now() -> str:
    return timeutil.utc_now().isoformat(timespec="seconds")


def valid_md5(value) -> bool:
    return bool(_MD5.fullmatch(str(value or "")))


def load(outdir) -> list[dict]:
    """The entries, in order. A missing or malformed file is an empty queue."""
    try:
        raw = json.loads(path(outdir).read_text())
    except (OSError, ValueError):
        return []
    items = raw.get("items") if isinstance(raw, dict) else None
    out, seen = [], set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        md5 = str(item.get("md5") or "")
        if not valid_md5(md5) or md5 in seen:
            continue
        seen.add(md5)
        out.append({"md5": md5, "added": str(item.get("added") or ""),
                    "why": str(item.get("why") or "")[:300]})
    return out[:MAX_ITEMS]


def save(outdir, items: list[dict]) -> Path:
    """Write atomically: a half-written queue would drop picks without a trace."""
    target = path(outdir)
    doc = {"schema_version": SIDECAR_VERSION, "items": items[:MAX_ITEMS],
           "updated": _now()}
    write_json_atomic(target, doc)
    return target


def add(outdir, md5: str, why: str = "") -> bool:
    """Append ``md5``. False when it is invalid, already queued, or the queue is full."""
    items = load(outdir)
    if not valid_md5(md5) or any(i["md5"] == md5 for i in items) \
            or len(items) >= MAX_ITEMS:
        return False
    items.append({"md5": md5, "added": _now(), "why": (why or "")[:300]})
    save(outdir, items)
    return True


def remove(outdir, md5: str) -> None:
    save(outdir, [i for i in load(outdir) if i["md5"] != md5])


def move(outdir, md5: str, where: str) -> None:
    """``up`` one place, or to the ``top``."""
    items = load(outdir)
    idx = next((n for n, i in enumerate(items) if i["md5"] == md5), None)
    if idx is None or idx == 0:
        return
    item = items.pop(idx)
    items.insert(0 if where == "top" else idx - 1, item)
    save(outdir, items)


def requeue(outdir, md5: str) -> None:
    """Restart an entry's clock: what follows is a fresh try at the map."""
    items = load(outdir)
    for i in items:
        if i["md5"] == md5:
            i["added"] = _now()
    save(outdir, items)


def clear_played(outdir, conn, player) -> int:
    """Drop every entry with a play since it was queued; returns how many."""
    items = load(outdir)
    keep = [i for i in items if not _plays_since(conn, player, i)]
    if len(keep) != len(items):
        save(outdir, keep)
    return len(items) - len(keep)


# ------------------------------------------------------------- the view --

def _plays_since(conn, player, item) -> list:
    if conn is None or player is None:
        return []
    return conn.execute(
        "SELECT run_id, accuracy, failed, is_relax, mod_family, played_at "
        "FROM plays WHERE player = ? AND beatmap_md5 = ? AND played_at > ? "
        "ORDER BY played_at, run_id",
        (player, item["md5"], item["added"])).fetchall()


def _best_before(conn, player, item) -> float | None:
    row = conn.execute(
        "SELECT MAX(accuracy) FROM plays WHERE player = ? AND beatmap_md5 = ? "
        "AND played_at <= ? AND accuracy IS NOT NULL AND NOT is_relax "
        "AND NOT failed AND mod_family = 'NM'",
        (player, item["md5"], item["added"])).fetchone()
    return row[0] if row else None


def _map_row(conn, md5):
    row = conn.execute(
        "SELECT artist, title, version, sr, beatmap_id, set_id "
        "FROM library_beatmaps WHERE beatmap_md5 = ?", (md5,)).fetchone()
    if row is not None:
        return dict(row)
    run = conn.execute("SELECT map_name, sr FROM plays WHERE beatmap_md5 = ? "
                       "ORDER BY played_at DESC LIMIT 1", (md5,)).fetchone()
    return {"map_name": run["map_name"] if run else None,
            "sr": run["sr"] if run else None,
            "beatmap_id": None, "set_id": None}


def view(outdir, conn, player) -> dict:
    """The queue as the page shows it.

    Each entry carries its map, and from your plays since it was queued: the
    count, the best and latest completed NM accuracy, and the change against
    your best before you queued it (pp). ``next`` is the first entry not played
    yet, the one the big button opens.
    """
    rows = []
    for item in load(outdir):
        info = _map_row(conn, item["md5"]) if conn is not None else {}
        name = (f"{info['artist']} — {info['title']} [{info['version']}]"
                if info.get("title") else info.get("map_name") or item["md5"][:8])
        since = _plays_since(conn, player, item)
        judged = [r["accuracy"] for r in since
                  if r["accuracy"] is not None and not r["is_relax"]
                  and not r["failed"] and r["mod_family"] == "NM"]
        before = _best_before(conn, player, item) if (conn is not None and player) else None
        best = max(judged) if judged else None
        rows.append({
            **item, "name": name, "sr": info.get("sr"),
            "playable": bool(info.get("beatmap_id") or info.get("set_id")),
            "n_since": len(since),
            "n_failed": sum(1 for r in since if r["failed"]),
            "best": best, "latest": judged[-1] if judged else None,
            "before": before,
            "delta_pp": (round((best - before) * 100, 2)
                         if best is not None and before is not None else None),
            "last_run": since[-1]["run_id"] if since else None,
            "played": bool(since),
        })
    nxt = next((r for r in rows if not r["played"]), None)
    return {"items": rows, "next": nxt,
            "n_played": sum(1 for r in rows if r["played"]),
            "queued": [r["md5"] for r in rows], "max": MAX_ITEMS}
