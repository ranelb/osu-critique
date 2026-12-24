"""The digest: what happened since your last visit, written without an LLM.

Two jobs, both mechanical:

1. **ingest** — every exported ``.osr`` newer than the last digest is paired,
   analysed and indexed. Only new files: a re-run is a no-op, which is what
   makes it safe to wire to a timer.
2. **digest** — a markdown summary of the runs in that window: the plays
   themselves, how a typical one compares with the player's own history, and
   which maps deserve another attempt. Deterministic; no model, no keys.

The window is defined by ``out/digests/.last`` (an ISO timestamp plus the file's
own mtime for the ingest side).
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import labels, timeutil

MARKER_NAME = ".last"
INGEST_MARKER_NAME = ".ingest"
FAILED_NAME = ".failed"
WINDOW_NAME = ".window"


# ------------------------------------------------------------------ helpers --

def digests_dir(outdir) -> Path:
    return Path(outdir) / "digests"


def marker_path(outdir) -> Path:
    return digests_dir(outdir) / MARKER_NAME


def last_digest(outdir) -> tuple[str | None, float]:
    """``(iso_timestamp, epoch)`` of the previous digest, or ``(None, 0)``."""
    path = marker_path(outdir)
    try:
        text = path.read_text().strip()
        epoch = path.stat().st_mtime
    except OSError:
        return None, 0.0
    return (text or None), epoch


def window_path(outdir) -> Path:
    return digests_dir(outdir) / WINDOW_NAME


def last_window(outdir) -> dict:
    """What the previous digest covered: ``{"played_at": <newest play seen>}``.

    Deliberately the newest **play** in the corpus at that moment, not the time
    the digest ran: a digest that ran at 22:34 over plays whose newest was from
    the 24th must leave the window at the 24th, so the 25th's plays (exported
    afterwards) still count as new.
    """
    try:
        doc = json.loads(window_path(outdir).read_text())
        if isinstance(doc, dict):
            return doc
    except (OSError, ValueError):
        pass
    return {}


def ingest_marker_path(outdir) -> Path:
    return digests_dir(outdir) / INGEST_MARKER_NAME


def last_ingest(outdir) -> float:
    """The newest exported-file mtime that a previous ingest has already seen.

    Deliberately **not** "when the last digest ran": a digest that only
    summarised (``--no-ingest``) used to move the marker to *now* and thereby
    skip every file exported before it — which is exactly how a night of plays
    went missing. Falls back to the old marker's mtime for existing folders.
    """
    path = ingest_marker_path(outdir)
    try:
        return float(path.read_text().strip())
    except (OSError, ValueError):
        return last_digest(outdir)[1]


def _write_ingest_marker(outdir, epoch: float) -> None:
    path = ingest_marker_path(outdir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{epoch:.3f}\n")


def failed_path(outdir) -> Path:
    return digests_dir(outdir) / FAILED_NAME


def load_failed(outdir) -> dict[str, str]:
    """Replays the last ingest could not analyse: ``{path: "ErrClass: msg"}``.

    The watermark moves past them like any other file, so without this list a
    replay that failed once (a parser bug, say) would never be looked at again.
    """
    try:
        data = json.loads(failed_path(outdir).read_text())
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def _write_failed(outdir, failed: dict[str, str]) -> None:
    path = failed_path(outdir)
    if not failed:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(failed, indent=1, sort_keys=True) + "\n")


def _now() -> datetime:
    """Naive UTC: it must compare lexicographically with ``played_at``,
    which is naive UTC (see ``timeutil``)."""
    return timeutil.utc_now()


def _fmt(iso: str | None) -> str:
    """A ``played_at`` watermark in local time."""
    return timeutil.play_label(iso) or "the beginning"


# ------------------------------------------------------------------- ingest --

def ingest(outdir=None, since_epoch: float = 0.0, limit: int | None = None,
           quiet: bool = False) -> dict:
    """Analyse every exported replay newer than ``since_epoch``.

    "Known" means the replay's md5 is already in the index, so a re-export or a
    second run costs nothing beyond the file mtime check.
    """
    from . import index
    from .config import outdir as _outdir
    from .io import pairing
    from .report import analyze

    out = Path(outdir or _outdir())
    started = time.time()
    stats = {"candidates": 0, "analysed": 0, "known": 0, "failed": 0,
             "retried": 0, "seconds": 0.0, "tags": [], "errors": {}}
    if limit is not None and limit <= 0:
        stats["seconds"] = round(time.time() - started, 1)
        return stats

    known = _known_replay_md5(out)
    previously_failed = load_failed(out)

    def is_new(path):
        if str(path) in previously_failed:
            return os.path.exists(path)
        try:
            return os.path.getmtime(path) > since_epoch
        except OSError:
            return False

    pairs = pairing.pair_all(replay_filter=is_new)
    candidates = list(pairs if limit is None else pairs[:limit])
    stats["candidates"] = len(candidates)
    # advance the watermark only to the newest file that exists, never to "now":
    # a file written after this pass stays newer than the watermark and is
    # picked up next time, while a file exported *before* an earlier marker can
    # no longer be skipped by it
    # (with a limit, only as far as the files actually looked at, or the rest
    # of the backlog would be skipped the same way). Failures are carried in
    # ``.failed`` instead of holding the watermark back.
    if limit is None:
        stats["watermark"] = max([since_epoch] + [_mtime(r) for _s, r, _m in pairs]
                                 + _export_mtimes())
    else:
        stats["watermark"] = max([since_epoch]
                                 + [_mtime(r) for _s, r, _m in candidates])
    failed_now: dict[str, str] = {}
    if limit is not None:   # unseen old failures stay queued
        seen = {str(r) for _s, r, _m in candidates}
        failed_now.update({p: e for p, e in previously_failed.items()
                           if p not in seen and os.path.exists(p)})

    taken: set[str] = set()
    map_paths: dict[str, str] = {}
    for _source, replay_path, map_path in candidates:
        if str(replay_path) in previously_failed:
            stats["retried"] += 1
        md5 = _replay_md5(replay_path)
        if md5 and md5 in known:
            stats["known"] += 1
            continue
        tag = _tag(replay_path, taken)
        taken.add(tag)
        try:
            analyze(replay_path, map_path, tag=tag, outdir=out, console=False,
                    do_charts=False)
            stats["analysed"] += 1
            stats["tags"].append(tag)
            map_paths[tag] = str(map_path)
            if not quiet:
                print(f"  analysed {tag}", file=sys.stderr)
        except Exception as exc:  # one bad replay must not stop the digest
            stats["failed"] += 1
            kind = type(exc).__name__
            stats["errors"][kind] = stats["errors"].get(kind, 0) + 1
            failed_now[str(replay_path)] = f"{kind}: {exc}"[:300]
            stats.setdefault("first_error", failed_now[str(replay_path)][:200])
            if not quiet:
                print(f"  ! skipped {os.path.basename(replay_path)}: "
                      f"{type(exc).__name__}: {exc}", file=sys.stderr)
    _write_failed(out, failed_now)
    if stats["analysed"]:
        stats["rated"] = _rate(out, map_paths, quiet)
        index.sweep(out, quiet=True)
    stats["seconds"] = round(time.time() - started, 1)
    return stats


def _rate(out: Path, map_paths: dict[str, str], quiet: bool) -> dict:
    """SR and pp for the runs just analysed, before the sweep reads the caches.

    Without this nothing computed pp after ingest (0 of 350 runs since
    November had one). Optional: no rosu-pp, or any failure, leaves the
    caches as they were and says so in the stats.
    """
    from .metrics import difficulty

    rows, paths = [], {}
    for tag, map_path in map_paths.items():
        try:
            m = json.loads((out / f"{tag}_metrics.json").read_text())
        except (OSError, ValueError):
            continue
        rows.append(m)
        if m.get("beatmap_md5"):
            paths[m["beatmap_md5"]] = map_path
    log = (lambda *_a, **_k: None) if quiet else (
        lambda msg: print(f"  {msg}", file=sys.stderr))
    try:
        return difficulty.refresh(out, rows, paths, log=log)
    except Exception as exc:  # noqa: BLE001  rating must never fail an ingest
        return {"error": f"{type(exc).__name__}: {exc}"[:200]}


def _mtime(path) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _export_mtimes() -> list[float]:
    """mtime of every exported .osr (one stat per file, no parsing)."""
    from .config import lazer_exports

    try:
        with os.scandir(lazer_exports()) as entries:
            return [_mtime(e.path) for e in entries if e.name.endswith(".osr")]
    except OSError:
        return []


def _known_replay_md5(out: Path) -> set[str]:
    from . import index

    db = out / index.DB_FILENAME
    if not db.exists():
        index.sweep(out, quiet=True)
    with index.readonly(out) as conn:
        if conn is None:
            return set()
        return {r[0] for r in conn.execute(
            "SELECT replay_md5 FROM runs WHERE replay_md5 IS NOT NULL")}


def _replay_md5(path) -> str | None:
    try:
        from .io.replay import load_replay
        replay = load_replay(path)
        return getattr(replay, "replay_md5", None)
    except Exception:  # noqa: BLE001  any unparsable file just has no md5
        return None


def _tag(replay_path, taken) -> str:
    from .cli import _tag_from_replay

    return _tag_from_replay(replay_path, taken)


# ------------------------------------------------------------------- digest --

def _miss_rate(row) -> float | None:
    from .metrics.baseline import miss_per_100

    return miss_per_100(row["counts_recorded_json"], row["n_objects"])


def _player(conn) -> str | None:
    """Whose history the window is compared with: the pinned player."""
    from . import dashboard

    try:
        return dashboard.player_for(conn, dashboard.load())
    except sqlite3.Error:      # load() already falls back on a broken settings file
        return None


def _comparison(conn, rows) -> dict:
    """The window against the player's earlier, same-band, same-mod runs.

    Only the player's own completed, trusted, non-Relax runs are scored; each is
    ranked inside its (mod family, star band) cell against strictly earlier runs
    (``metrics.baseline``), and the window gets the median of those figures once
    at least ``MIN_SESSION`` runs could be scored."""
    from .metrics import baseline

    player = _player(conn)
    base = baseline.load(conn, player)
    mine = [r for r in rows
            if (player is None or r["player"] == player) and r["trust_ok"] == 1
            and not r["is_relax"] and not r["failed"]]
    s = base.session(mine)
    return {
        "player": player,
        "n": s["n_history"],
        "n_runs": s["n_runs"],
        "min_session": s["min_session"],
        "min_band": s["min_band"],
        "band_stars": s["band_stars"],
        "timing_pct": s["timing"]["pct"],
        "timing_n": s["timing"]["n"],
        "timing_residual": s["timing"]["residual"],
        "miss_pct": s["miss"]["pct"],
        "miss_n": s["miss"]["n"],
        "miss_residual": s["miss"]["residual"],
    }


def _acc_medians(conn, player) -> dict:
    """The player's median accuracy per 0.25-star band (completed NoMod-family runs)."""
    from . import recommend
    from .index import comparable

    where, args = comparable(player=player)
    rows = conn.execute("SELECT sr, accuracy FROM plays WHERE trust_ok = 1" + where,
                        args).fetchall()
    return recommend.band_medians(rows)


def best_worst(runs: list, medians: dict) -> tuple[dict | None, dict | None]:
    """Best and worst run of a window, by accuracy against the band median.

    Raw accuracy would make the best run "the easiest map" every night. A run
    gets ``vs_band_pp`` (accuracy minus the player's median at its star band)
    when its band has a median; best/worst rank only those runs, and fall back
    to raw accuracy (``vs_band_pp`` None) when no run in the window has one.
    """
    from . import recommend

    scored = [r for r in runs if r.get("accuracy") is not None]
    for r in scored:
        band = recommend._band(r.get("sr"))
        median = medians.get(band) if band is not None and not r.get("failed") else None
        r["vs_band_pp"] = (round((r["accuracy"] - median) * 100, 2)
                           if median is not None else None)
    corrected = [r for r in scored if r["vs_band_pp"] is not None]
    if corrected:
        return (max(corrected, key=lambda r: r["vs_band_pp"]),
                min(corrected, key=lambda r: r["vs_band_pp"]))
    if scored:
        return (max(scored, key=lambda r: r["accuracy"]),
                min(scored, key=lambda r: r["accuracy"]))
    return None, None


def _new_rows(conn, since_played: str | None, fresh_tags: list[str]) -> list:
    """Plays after the window, plus whatever this run just ingested.

    The tags matter for the case the timestamp cannot see: a replay exported
    tonight for a play from last night. Ingest knows exactly which runs it just
    analysed, so those are included regardless of their ``played_at``.
    """
    where, args = [], []
    if since_played:
        where.append("(played_at IS NOT NULL AND played_at > ?)")
        args.append(since_played)
    fresh = [t for t in (fresh_tags or []) if t]
    if fresh:
        where.append("tag IN (" + ",".join("?" * len(fresh)) + ")")
        args.extend(fresh)
    sql = "SELECT * FROM plays" + (" WHERE " + " OR ".join(where) if where else "")
    sql += " ORDER BY played_at DESC"
    return conn.execute(sql, tuple(args)).fetchall()


def build(outdir=None, since: str | None = None, ingest_first: bool = True,
          write: bool = True, quiet: bool = False,
          export_first: bool | None = None) -> dict:
    """Produce the digest for the window since the last one.

    ``export_first`` (default: ``export.enabled``, and only when ingesting) pulls new
    replays out of the osu! database before ingesting, so "digest now" means
    "get my latest plays and summarise them" rather than "read whatever someone
    else exported".
    """
    from . import export, index

    from .config import outdir as _outdir

    out = Path(outdir or _outdir())
    marker_iso, marker_epoch = last_digest(out)
    window = last_window(out)
    if since is None:
        since = window.get("played_at") or marker_iso

    export_stats = None
    if export_first is None:   # exporting without ingesting would read nothing
        export_first = ingest_first and export.enabled()
    if export_first:
        try:
            export_stats = export.run()
        except export.ExportError as exc:
            export_stats = {"ok": False, "error": str(exc)}
        if not quiet:
            if export_stats.get("ok"):
                print(f"  exported {export_stats.get('exported', 0)} new replays",
                      file=sys.stderr)
            else:
                print(f"  ! export failed: {export_stats.get('error')}",
                      file=sys.stderr)

    ingest_stats = {"candidates": 0, "analysed": 0, "known": 0, "failed": 0,
                    "seconds": 0.0, "tags": [], "watermark": 0.0}
    if ingest_first:
        ingest_stats = ingest(out, since_epoch=last_ingest(out), quiet=quiet)

    conn = index.open_readonly(out)
    if conn is None:
        index.sweep(out, quiet=True)
        conn = index.open_readonly(out)
    try:
        if since is None:
            # first digest: 24 hours if there is older history, else everything
            cutoff = (_now() - timedelta(hours=24)).isoformat(timespec="seconds")
            older = conn.execute(
                "SELECT 1 FROM runs WHERE played_at IS NOT NULL AND played_at < ? "
                "LIMIT 1", (cutoff,)).fetchone()
            if older:
                since = cutoff
        rows = _new_rows(conn, since, ingest_stats.get("tags") or [])
        history = _comparison(conn, rows)
        acc_medians = _acc_medians(conn, history.get("player"))
        maps = _map_blocks(conn, rows)
        # the window only advances over plays this digest actually reported;
        # a window over the whole corpus would silently swallow a play that was
        # in the index but not shown (that is how a night went missing)
        window_to = max((r["played_at"] for r in rows if r["played_at"]),
                        default=None)
    finally:
        if conn is not None:
            conn.close()

    now = datetime.now()                 # the app's own stamp: local
    digest = {
        "generated": now.isoformat(timespec="seconds"),
        "window_from": since,
        "n_runs": len(rows),
        "n_maps": len({r["beatmap_md5"] for r in rows}),
        "runs": [_row_brief(r) for r in rows],
        "history": history,
        "maps": maps,
        "window_to": window_to,
        "ingest": ingest_stats,
        "export": export_stats,
        "export_enabled": bool(export_first),
    }
    digest["best"], digest["worst"] = best_worst(digest["runs"], acc_medians)
    digest["window_label"] = _fmt(since)
    text = render(digest)
    digest["markdown"] = text
    if write:
        path = _write(out, now, text, digest)
        digest["path"] = str(path)
        marker_path(out).parent.mkdir(parents=True, exist_ok=True)
        marker_path(out).write_text(digest["generated"] + "\n")
        if digest.get("window_to"):
            window_path(out).write_text(json.dumps({
                "played_at": digest["window_to"],
            }, indent=1) + "\n")
        if ingest_first:
            _write_ingest_marker(out, float(ingest_stats.get("watermark") or 0.0))
    return digest


def _history_lines(h: dict) -> list[str]:
    """The comparison block: a figure only where enough runs back it."""
    basis = (f"each run against your earlier runs in the same mod family and "
             f"{h.get('band_stars', 0.5)}★ band (Relax, failed and untrusted plays "
             f"excluded; a band needs {h.get('min_band', 5)} earlier runs)")
    lines = []
    for key, label, unit in (("timing", "timing spread", "pts of the 300-window"),
                             ("miss", "miss rate", "misses per 100 objects")):
        pct, n = h.get(f"{key}_pct"), h.get(f"{key}_n") or 0
        if pct is None:
            lines.append(f"- {label}: too few comparable runs ({n} scored, "
                         f"{h.get('min_session', 8)} needed).")
            continue
        res = h.get(f"{key}_residual")
        if res is None:   # a digest written before the band baseline
            lines.append(f"- {label}: better than **{pct:.0f}%** of earlier runs.")
            continue
        side = "below" if res <= 0 else "above"
        lines.append(f"- {label}: a typical run beat **{pct:.0f}%** of its band "
                     f"(n = {n}; {abs(res):.1f} {unit} {side} the band median).")
    lines.append(f"- basis: {basis}.")
    lines.append("- aim-at-demand is not part of the digest: it needs the banded "
                 "per-object data, which `report --history <metrics>` computes for "
                 "one run at a time.")
    return lines


def _miss_count(row) -> int:
    try:
        counts = json.loads(row["counts_recorded_json"] or "{}")
    except ValueError:
        return 0
    return int(counts.get("miss") or 0)


def _row_brief(row) -> dict:
    return {
        "when": timeutil.play_label(row["played_at"]),
        "map": row["map_name"],
        "mods": row["mod_string"],
        "accuracy": row["accuracy"],
        "ur": row["ur"],
        "miss": _miss_count(row),
        "trust": bool(row["trust_ok"]),
        "run_id": row["run_id"],
        "beatmap_md5": row["beatmap_md5"],
        "sr": row["sr"],
        "failed": bool(row["failed"]),
    }


def _map_blocks(conn, rows) -> list[dict]:
    """For maps in the window: is there a structure worth naming?

    Only maps with at least two stored attempts can say anything — with one
    attempt the digest says so instead of inventing a pattern.
    """
    from .metrics.attempts import build as build_attempts

    seen, blocks = set(), []
    for row in rows:
        md5 = row["beatmap_md5"]
        if not md5 or md5 in seen:
            continue
        seen.add(md5)
        attempts = conn.execute(
            "SELECT * FROM plays WHERE beatmap_md5 = ? ORDER BY played_at",
            (md5,)).fetchall()
        beatmap = conn.execute(
            "SELECT title, artist, creator, version, set_id FROM beatmaps "
            "WHERE beatmap_md5 = ?", (md5,)).fetchone()
        block = {"md5": md5, "map": row["map_name"], "n_attempts": len(attempts),
                 "new": 0, "stable": [], "volatile": [], "verdict": None,
                 "title": None, "artist": None, "creator": None,
                 "version": None, "set_id": None,
                 "sr": next((a["sr"] for a in attempts if a["sr"] is not None), None)}
        if beatmap is not None:
            block.update({k: beatmap[k] for k in
                          ("title", "artist", "creator", "version", "set_id")})
        block["new"] = sum(1 for a in attempts
                           if a["run_id"] in {r["run_id"] for r in rows})
        if len(attempts) >= 2:
            loaded = []
            for a in attempts:
                try:
                    with open(a["json_path"]) as fh:
                        loaded.append((a["json_path"], json.load(fh)))
                except (OSError, ValueError):
                    continue
            if len(loaded) >= 2:
                try:
                    cmp = build_attempts(loaded)["maps"][0]
                    block["stable"] = cmp.get("stable_weaknesses") or []
                    block["volatile"] = cmp.get("volatile") or []
                    block["verdict"] = cmp.get("verdict")
                except Exception as exc:  # noqa: BLE001  optional block, but never silent
                    print(f"  ! attempts comparison skipped: {type(exc).__name__}: {exc}",
                          file=sys.stderr)
        blocks.append(block)
    return blocks


def _write(out: Path, now: datetime, text: str, data: dict) -> Path:
    """Markdown for humans/CLIs, JSON for the feed to render as a page."""
    directory = digests_dir(out)
    directory.mkdir(parents=True, exist_ok=True)
    stem = now.strftime("%Y-%m-%d_%H%M")
    path = directory / f"{stem}.md"
    path.write_text(text)
    stored = {k: v for k, v in data.items() if k not in ("markdown", "path")}
    (directory / f"{stem}.json").write_text(
        json.dumps(stored, indent=1, default=str, ensure_ascii=False) + "\n")
    return path


# ------------------------------------------------------------------ render --

def health_line(ingest: dict | None) -> str | None:
    """The headline when an ingest lost replays, or None when it did not.

    A digest whose ingest failed used to open with "Nothing new" and bury the
    count (OVERHAUL R4: 48 of 65 failed on 12-07 and the page said nothing)."""
    ingest = ingest or {}
    n = ingest.get("failed") or 0
    if not n:
        return None
    of = ingest.get("candidates") or 0
    errors = ingest.get("errors") or {}
    why = ", ".join(f"{k} ×{v}" for k, v in
                    sorted(errors.items(), key=lambda kv: (-kv[1], kv[0])))
    head = (f"{n} of {of} replays failed to analyse" if of
            else f"{n} replay{'' if n == 1 else 's'} failed to analyse")
    return head + (f" ({why})" if why else "") + "; they are retried on the next digest"


def live_health(ingest: dict | None, outdir) -> str | None:
    """``health_line`` for the newest digest, only while it is still true.

    The digest is a record; the warning on a page is about now. No warning once
    the retry queue is empty, nor for a digest without ``errors``: it predates
    the queue, so nothing says its failures are still outstanding.
    """
    if not ingest or "errors" not in ingest or not load_failed(outdir):
        return None
    return health_line(ingest)


def pending(outdir=None) -> dict:
    """What a digest would pick up now, without running one (read-only).

    ``exported``: exported .osr files newer than the ingest watermark (one stat
    per file, no parsing, so a re-export of a known replay counts too: the
    wording says "exported", not "new plays"). ``failed``: replays queued for
    retry. ``last``: the newest digest's ingest stats, its health line and the
    reason its export failed, if it did.
    """
    from .config import outdir as _outdir

    out = Path(outdir or _outdir())
    since = last_ingest(out)
    exported = sum(1 for m in _export_mtimes() if m > since)
    failed = load_failed(out)
    last = None
    directory = digests_dir(out)
    if directory.is_dir():
        for path in sorted(directory.glob("*.json"), reverse=True):
            try:
                doc = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(doc, dict):
                last = {"stem": path.stem, "generated": doc.get("generated"),
                        "ingest": doc.get("ingest") or {},
                        "health": live_health(doc.get("ingest"), out),
                        "export_error": export_error(doc)}
                break
    return {"exported": exported, "failed": len(failed),
            "failed_kinds": sorted({v.split(":", 1)[0] for v in failed.values()}),
            "last": last}


def export_error(doc: dict) -> str | None:
    """The first line of what went wrong with this digest's export, if it did."""
    exported = doc.get("export") or {}
    if not exported or exported.get("ok"):
        return None
    lines = (exported.get("error") or "").splitlines()
    return lines[0] if lines else f"exit code {exported.get('exit_code')}"


def render(d: dict) -> str:
    lines = [f"# Digest — {d['generated'][:16].replace('T', ' ')}", ""]
    ingest = d.get("ingest") or {}
    health = health_line(ingest)
    if health:
        lines.append(f"**⚠ {health}**")
        if ingest.get("first_error"):
            lines.append(f"First error: `{ingest['first_error']}`")
        lines.append("")
    if d["n_runs"]:
        lines.append(f"**{d['n_runs']} new play{'' if d['n_runs'] == 1 else 's'} "
                     f"over {d['n_maps']} map{'' if d['n_maps'] == 1 else 's'}** "
                     f"since {_fmt(d['window_from'])}.")
    elif export_error(d):
        lines.append(f"**No plays read** since {_fmt(d['window_from'])}.")
    elif health:
        lines.append(f"No new play could be read since {_fmt(d['window_from'])}.")
    else:
        lines.append(f"**Nothing new** since {_fmt(d['window_from'])}.")
    exported = d.get("export") or {}
    if export_error(d):
        lines.append("")
        lines.append(f"**⚠ Export from osu! failed**, so newer plays may be "
                     f"missing: {export_error(d)}")
    if exported.get("exported"):
        lines.append(f"Exported {exported['exported']} replay"
                     f"{'' if exported['exported'] == 1 else 's'} from osu! first.")
    if ingest.get("analysed") or ingest.get("failed") or ingest.get("candidates"):
        lines.append("")
        lines.append(f"Ingest: {ingest.get('analysed', 0)} analysed, "
                     f"{ingest.get('known', 0)} already known, "
                     f"{ingest.get('failed', 0)} failed "
                     f"({ingest.get('seconds', 0)}s).")
        rated = ingest.get("rated") or {}
        if rated.get("error"):
            lines.append(f"_Star rating / pp not refreshed: {rated['error']}_")
        elif rated.get("pp") or rated.get("stars"):
            lines.append(f"Rated {rated.get('pp', 0)} new plays (pp) and "
                         f"{rated.get('stars', 0)} new maps (stars).")
    if not d["n_runs"] and not ingest.get("candidates") and not export_error(d):
        lines.append("")
        if not d.get("export_enabled"):
            lines.append("_No new exported replays, and pulling them out of osu! is "
                         "off. Run `osu-critique export --run`, or set "
                         "`export.enabled: true` so every digest fetches them._")
        else:
            lines.append("_osu! had no new scores to export since the last digest — "
                         "nothing was played, or the game was not running when the "
                         "export ran._")
    if not d["n_runs"]:
        return "\n".join(lines) + "\n"

    lines += ["", "## Plays", "",
              "| when | map | mods | acc | UR | miss | trust |",
              "|---|---|---|---|---|---|---|"]
    for r in d["runs"][:20]:
        lines.append(
            f"| {r['when']} | {r['map']} | {r['mods']} | "
            f"{r['accuracy'] * 100:.2f}% | {r['ur'] or 0:.0f} | {r['miss']:.0f} | "
            f"{'ok' if r['trust'] else 'differs'} |")
    if len(d["runs"]) > 20:
        lines.append(f"| … | {len(d['runs']) - 20} more | | | | | |")

    best, worst = d.get("best"), d.get("worst")
    if best and worst:
        def _vs(r):
            v = r.get("vs_band_pp")
            return f", {v:+.2f} pp vs your band median" if v is not None else ""
        lines += ["", f"Best: **{best['accuracy'] * 100:.2f}%** — {best['map']} "
                      f"({best['mods']}{_vs(best)})  ",
                  f"Worst: **{worst['accuracy'] * 100:.2f}%** — {worst['map']} "
                  f"({worst['mods']}{_vs(worst)})"]

    h = d["history"]
    lines += ["", "## Against your history", ""]
    lines += _history_lines(h)

    interesting = [b for b in d["maps"]
                   if b["stable"] or b["volatile"] or b["n_attempts"] > 1]
    lines += ["", "## Worth another look", ""]
    if not interesting:
        lines.append("- everything in this window was a first attempt: nothing "
                     "structural to compare yet.")
    for b in interesting[:8]:
        bits = []
        if b["stable"]:
            bits.append("consistent weakness: " + _names(b["stable"]))
        if b["volatile"]:
            bits.append("swings: " + _names(b["volatile"]))
        detail = "; ".join(bits) or "no structural signal"
        lines.append(f"- **{b['map']}** — {b['n_attempts']} attempt"
                     f"{'' if b['n_attempts'] == 1 else 's'} on record, "
                     f"{b['new']} new: {detail}")
    lines.append("")
    lines.append("_Deterministic digest: no model was called._")
    return "\n".join(lines) + "\n"


def _names(names, limit: int = 4) -> str:
    names = [labels.name(n) for n in names]
    if len(names) <= limit:
        return ", ".join(names)
    return ", ".join(names[:limit]) + f" (+{len(names) - limit} more)"


def load_digests(outdir) -> list[dict]:
    """The written digests, newest first (for the web feed)."""
    directory = digests_dir(outdir)
    if not directory.is_dir():
        return []
    out = []
    for path in sorted(directory.glob("*.md"), reverse=True):
        try:
            text = path.read_text()
            mtime = path.stat().st_mtime
        except OSError:
            continue
        data = None
        sidecar = path.with_suffix(".json")
        if sidecar.is_file():
            try:
                data = json.loads(sidecar.read_text())
            except (OSError, ValueError):
                data = None
        if data:
            data["worth"] = [b for b in data.get("maps", [])
                             if b.get("stable") or b.get("volatile")
                             or (b.get("n_attempts") or 0) > 1][:8]
        out.append({"name": path.name, "stem": path.stem, "text": text,
                    "mtime": mtime, "data": data})
    return out
