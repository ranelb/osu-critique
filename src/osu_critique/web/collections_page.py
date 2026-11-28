"""Read side of ``/collections``: the list, the preview and the export record.

Everything is computed by the library (``filters.evaluate``,
``collection_export``); this module only shapes it for a template. Nothing
here writes.
"""
from __future__ import annotations

import json
import re

from .. import collection_export as cx
from .. import filters

PREVIEW_ROWS = 10


def last_export(outdir) -> dict | None:
    """``{"folder", "date", "collections": {name: entry}}`` for LATEST, or
    ``None`` when nothing was exported (or the manifest cannot be read)."""
    folder = cx.latest(outdir)
    if folder is None:
        return None
    try:
        man = json.loads((cx.exports_dir(outdir) / folder / "manifest.json")
                         .read_text(encoding="utf-8"))
        return {"folder": folder, "date": man.get("date"),
                "version": man.get("version"),
                "collections": {c["name"]: c for c in man["collections"]}}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def evaluate(conn, outdir, doc: dict, player) -> dict:
    """``filters.evaluate`` for a saved or draft filter, errors as data."""
    try:
        res = filters.evaluate(conn, outdir, doc["filter"], player=player,
                               sort=doc.get("sort"))
    except filters.FilterError as exc:
        return {"error": str(exc)}
    return res


def export_state(entry: dict | None, doc: dict, res: dict) -> dict:
    """What the list says about a collection against its last export:
    ``never`` / ``current`` / ``changed`` (the filter or the member count moved)."""
    if entry is None:
        return {"state": "never"}
    now = cx.filter_hash(doc["filter"], doc.get("sort"))
    moved = entry.get("filter_hash") != now or entry.get("n") != res.get("n")
    return {"state": "changed" if moved else "current", "n": entry.get("n")}


def saved_rows(conn, outdir, player) -> list[dict]:
    last = last_export(outdir)
    rows = []
    for doc in filters.list_collections(outdir):
        row = {"id": doc["id"], "name": doc["name"], "error": doc.get("error")}
        if not row["error"]:
            res = evaluate(conn, outdir, doc, player)
            row["error"] = res.get("error")
            if not row["error"]:
                row["n"] = res["n"]
                row["warnings"] = res["warnings"]
                row["export"] = export_state(
                    (last or {}).get("collections", {}).get(doc["name"]), doc, res)
        rows.append(row)
    return rows


def carried_ids(outdir, cid: str) -> list[str]:
    """The ids an export of ``cid`` must carry: ``cid`` plus every collection in
    the LATEST manifest that still has a sidecar. Each version folder is then a
    full snapshot, so the next diff (``added`` / ``dropped``) is against the real
    previous members instead of "new"."""
    ids = [cid]
    folder = cx.latest(outdir)
    if folder is None:
        return ids
    try:
        man = json.loads((cx.exports_dir(outdir) / folder / "manifest.json")
                         .read_text(encoding="utf-8"))
        for c in man["collections"]:
            other = c["id"]
            if (other not in ids and filters.ID_RE.match(other)
                    and (filters.filters_dir(outdir) / f"{other}.json").is_file()):
                ids.append(other)
    except (OSError, ValueError, KeyError, TypeError):
        pass                  # plan() reports an unreadable LATEST by itself
    return ids


def export_record(outdir, folder: str) -> dict | None:
    """The manifest of one export folder, for the result page."""
    if not cx.FOLDER_RE.match(folder):
        return None
    base = cx.exports_dir(outdir) / folder
    try:
        man = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return {"folder": folder, "path": str(base), "manifest": man,
            "is_latest": cx.latest(outdir) == folder}
