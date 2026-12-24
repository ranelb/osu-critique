"""The local web frontend (optional extra: ``pip install 'osu-critique[web]'``).

A second frontend, not a second implementation: every number here comes from
the index (a projection of ``out/*_metrics.json``) or from the analysis library
itself. Nothing in this package decides what a play means.

Run it with ``osu-critique serve``. It binds ``0.0.0.0:8765`` by default --
no auth, by the owner's explicit choice -- so anything on the network can read
the history. See ``docs/web.md``.
"""
from __future__ import annotations

import hashlib
import math
import re
import json
import queue
import shlex
import subprocess
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Query, Request, Response
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               PlainTextResponse, RedirectResponse,
                               StreamingResponse)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import (__version__, annotations, answers, blacklist, coach,
                collection_export, covers, critiques, dashboard, digest, filters,
                index, labels, markdown, playqueue, recommend, scope, tags)
from .. import export as export_mod
from ..config import outdir as default_outdir
from . import builder, collections_page, data, glossary, icons, mapview
from . import runview, sessionview

ROOT = Path(__file__).parent
STATIC = ROOT / "static"
TEMPLATES = ROOT / "templates"

#: How many rows the object table renders before it says "and N more".
TABLE_LIMIT = 400

#: How many picker rows arrive per page; scrolling the list asks for the next.
PICKER_PAGE = 40


def _game_uri(conn, md5: str) -> str | None:
    """``osu://b/<id>`` (or ``s/<id>``) for a known map, else None."""
    if not md5:
        return None
    row = conn.execute(
        "SELECT beatmap_id, set_id FROM library_beatmaps WHERE beatmap_md5 = ?",
        (md5,)).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT beatmap_id, set_id FROM beatmaps WHERE beatmap_md5 = ?",
            (md5,)).fetchone()
    if row is None:
        return None
    for column, prefix in (("beatmap_id", "b"), ("set_id", "s")):
        try:
            value = int(row[column])
        except (TypeError, ValueError, IndexError, KeyError):
            continue
        if value > 0:
            return f"osu://{prefix}/{value}"
    return None

def _handler_exec() -> str | None:
    """The ``Exec=`` line of whatever owns ``x-scheme-handler/osu``.

    Read, not guessed: the handler is the flatpak's exported desktop entry on
    this box, but it is a plain desktop file on any other.
    """
    try:
        default = subprocess.run(
            ["xdg-mime", "query", "default", "x-scheme-handler/osu"],
            capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    name = (default.stdout or "").strip()
    if not name:
        return None
    for directory in (Path.home() / ".local/share/applications",
                      Path("/var/lib/flatpak/exports/share/applications"),
                      Path("/usr/share/applications")):
        entry = directory / name
        if not entry.is_file():
            continue
        for line in entry.read_text(errors="replace").splitlines():
            if line.startswith("Exec="):
                return line[5:].strip()
    return None


def _flatpak_app_id(exec_line: str | None) -> str | None:
    """The flatpak app id in a desktop entry's ``Exec``, if it launches one.

    ``flatpak run --branch=stable --command=start-osu sh.ppy.osu %u`` -> the
    token that is neither an option nor the ``run`` verb.
    """
    if not exec_line:
        return None
    try:
        tokens = shlex.split(exec_line)
    except ValueError:
        return None
    if not tokens or Path(tokens[0]).name != "flatpak":
        return None
    if "run" not in tokens[1:4]:
        return None
    for token in tokens[tokens.index("run", 1) + 1:]:
        if token.startswith("-") or token in ("@@", "@@u", "@@F", "%u", "%U", "%f", "%F"):
            continue
        return token
    return None


def _launch_candidates(uri: str, exec_line: str | None = None) -> list[list[str]]:
    """Ways to hand ``uri`` to the game, best first.

    The flatpak's exported entry passes arguments through ``--file-forwarding``
    with ``@@ %F @@``, which treats a URI as a *path*: `gio open osu://b/1`
    becomes ``Failed to open ‘/tmp/osu:/b/1’`` and, being a detached launcher,
    still exits 0 (measured on osu! 2026.1005 flatpak). Calling the app id
    directly skips the rewrite, so a URL arrives intact.
    """
    candidates: list[list[str]] = []
    app_id = _flatpak_app_id(exec_line)
    if app_id:
        candidates.append(["flatpak", "run", app_id, uri])
    candidates.append(["gio", "open", uri])
    candidates.append(["xdg-open", uri])
    return candidates


def _launch_uri(uri: str, exec_line: str | None = None) -> tuple[bool, str]:
    """Launch ``uri`` and report whether the launcher actually accepted it.

    ``flatpak run`` blocks while it is the foreground process, so a still-running
    child after a couple of seconds means "starting the game with this URI" and
    counts as success. An immediate non-zero exit is a real failure and its
    stderr is worth showing: the difference between that and a silent no-op is
    the whole reason this route exists.
    """
    for argv in _launch_candidates(uri, exec_line):
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE, text=True,
                                    start_new_session=True)
        except (OSError, ValueError):
            continue
        try:
            _, err = proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            return True, ""          # still running: the game is coming up
        if proc.returncode == 0:
            return True, ""
        stderr = (err or "").strip()
        if stderr:
            return False, stderr.splitlines()[-1][:200]
    return False, "no launcher could be started"

def _pinned(conn) -> str | None:
    """The player every per-map figure is about: the dashboard pin, else the
    most-run player. Another player's replay is never "your best"."""
    try:
        return dashboard.player_for(conn, dashboard.load())
    except Exception:          # an unreadable settings file must not 500 a page
        return None


def _with_flag(url: str, flag: str) -> str:
    """``url`` plus a query flag, put before any ``#fragment`` (after it, the
    browser keeps it in the fragment and the server never sees it)."""
    base, hash_, frag = url.partition("#")
    return f"{base}{'&' if '?' in base else '?'}{flag}{hash_}{frag}"


# ------------------------------------------------------------------ filters --

def pct(value, digits: int = 2) -> str:
    return "—" if value is None else f"{value * 100:.{digits}f}%"


def num(value, digits: int = 1, dash: str = "—") -> str:
    return dash if value is None else f"{value:.{digits}f}"


def ordinal(value) -> str:
    """``1st``/``2nd``/``11th``/``81st`` for a number, ``—`` for None."""
    if value is None:
        return "—"
    n = int(round(value))
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def star(value) -> str:
    return "—" if value is None else f"{value:.1f}★"


#: lazer's ``OsuColour.STAR_DIFFICULTY_SPECTRUM``: (stars, colour) stops,
#: interpolated linearly in sRGB. Below 0.1 is the grey of an unrated map.
STAR_SPECTRUM = ((0.1, "#aaaaaa"), (0.1, "#4290fb"), (1.25, "#4fc0ff"),
                 (2.0, "#4fffd5"), (2.5, "#7cff4f"), (3.3, "#f6f05c"),
                 (4.2, "#ff8068"), (4.9, "#ff4e6f"), (5.8, "#c645b8"),
                 (6.7, "#6563de"), (7.7, "#18158e"), (9.0, "#000000"))


def star_colour(value) -> str:
    """The star-rating colour lazer paints a difficulty with, as ``#rrggbb``.

    Computed here so the page needs no script for it; ``None`` is the unrated
    grey."""
    if value is None:
        return STAR_SPECTRUM[0][1]
    v = float(value)
    if v <= STAR_SPECTRUM[0][0]:
        return STAR_SPECTRUM[0][1]
    for (a, ca), (b, cb) in zip(STAR_SPECTRUM, STAR_SPECTRUM[1:]):
        if v <= b:
            t = 1.0 if b == a else (v - a) / (b - a)
            x = [int(ca[i:i + 2], 16) for i in (1, 3, 5)]
            y = [int(cb[i:i + 2], 16) for i in (1, 3, 5)]
            return "#" + "".join(f"{round(p + (q - p) * t):02x}" for p, q in zip(x, y))
    return STAR_SPECTRUM[-1][1]


def star_ink(value) -> str:
    """Text colour on a ``star_colour`` pill: black, white from 6.2★ up.

    Lazer goes orange at 6.5★, which is under 4.5:1 on the lighter purples;
    white from this point keeps WCAG AA over the whole spectrum."""
    return "#fff" if value is not None and float(value) >= 6.2 else "#000"


#: lazer gives each overlay its own hue (``OverlayColourScheme``); a section
#: of this site does the same. The first matching prefix wins.
SECTION_HUES = (
    ("/feed", 255),                       # sessions: purple
    ("/maps", 200), ("/map/", 200), ("/run/", 200),   # maps and runs: blue
    ("/tags", 125), ("/tag/", 125), ("/collections", 125),
    ("/blacklist", 125), ("/queue", 125),             # library: green
    ("/ask", 45),                         # ask: orange
    ("/learn", 160),                      # learn: aqua
    ("/settings", 320),                   # settings: plum
)
HOME_HUE = 333                            # home: pink


def section_hue(path: str) -> int:
    for prefix, hue in SECTION_HUES:
        if path.startswith(prefix):
            return hue
    return HOME_HUE


def when(value) -> str:
    """An app-own stamp (``created`` …): naive is local already, an offset is
    converted. For ``played_at`` (naive UTC) use ``played``."""
    if not value:
        return "—"
    from datetime import datetime
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)[:16].replace("T", " ")
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt.strftime("%Y-%m-%d %H:%M")


def played(value) -> str:
    """A ``played_at`` (naive UTC) in local time."""
    from .. import timeutil
    return timeutil.play_label(value) or "—"


def ago(value) -> str:
    """'2 hours ago' for a stored ISO timestamp, '' when it cannot be read.

    Deliberately coarse: the dashboard says when you last played, not when the
    file was written.
    """
    from datetime import datetime

    try:
        then = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return ""
    secs = (datetime.now() - then).total_seconds()
    if secs < 0:
        return "just now"
    if secs < 120:
        return "just now"
    if secs < 7200:
        return f"{int(secs // 60)} min ago"
    if secs < 172800:
        return f"{int(secs // 3600)} hours ago"
    days = int(secs // 86400)
    if days < 60:
        return f"{days} days ago"
    return then.strftime("%Y-%m-%d")


def clock(seconds) -> str:
    if seconds is None:
        return "—"
    total = int(seconds)
    return f"{total // 60}:{total % 60:02d}"


def ts(epoch) -> str:
    from datetime import datetime

    try:
        return datetime.fromtimestamp(float(epoch)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return "—"


def mmss(ms) -> str:
    """Milliseconds -> ``m:ss.mmm`` (object times, window edges)."""
    if ms is None:
        return "—"
    total = max(0.0, float(ms)) / 1000.0
    minutes = int(total // 60)
    return f"{minutes}:{total - minutes * 60:06.3f}"


# --------------------------------------------------------------------- app ----

def _float_or(raw: str, default):
    """A query-string number, or ``default`` when blank or not a finite number."""
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def create_app(outdir=None, index_on_boot: bool = True) -> FastAPI:
    out = Path(outdir or default_outdir())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if index_on_boot:
            _ensure_index(out)
        yield

    app = FastAPI(title="osu-critique", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.outdir = out
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    templates = Jinja2Templates(directory=TEMPLATES)
    templates.env.filters.update(pct=pct, num=num, star=star, ordinal=ordinal, when=when, played=played, ago=ago,
                                 clock=clock, mmss=mmss, ts=ts,
                                 fmt_t=annotations.fmt_time, md=markdown.render,
                                 label=labels.name, label_anchor=labels.anchor,
                                 star_colour=star_colour, star_ink=star_ink,
                                 month_name=sessionview.month_name)
    # Static assets are busted by their own fingerprint, not the release number:
    # editing style.css and reloading used to show the old file, which reads as
    # a CSS bug. Two runs of the same build with an edited file now differ.
    h = hashlib.sha1()
    for name in ("style.css", "app.js", "htmx.min.js"):
        path = STATIC / name
        try:
            st = path.stat()
            h.update(f"{name}:{st.st_size}:{st.st_mtime_ns}".encode())
        except OSError:
            h.update(name.encode())
    asset_v = h.hexdigest()[:10]

    templates.env.globals.update(
        version=__version__,
        glossary=glossary,
        asset_v=asset_v,
        table_limit=TABLE_LIMIT,
        brand="osu-critique",
        section_hue=section_hue,
    )
    app.state.templates = templates

    def render(name: str, request: Request, status_code: int = 200, **ctx):
        return templates.TemplateResponse(
            request, name, {"request": request, "outdir": str(out), **ctx},
            status_code=status_code)

    # ------------------------------------------------------------- pages --

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request, open: str | None = None, slop: str | None = None,
             hidden: str | None = None, queued: str | None = None,
             pick: str | None = None):
        with index.readonly(out) as conn:
            if conn is None:
                return render("empty.html", request)
            settings = dashboard.load()
            slop = slop if slop in recommend.SLOP_FILTERS else None
            page = dashboard.build(conn, out, settings, slop=slop, pick=pick)
            page["slop_filter"] = slop
            page["toc"] = dashboard.toc(page)
            page["blacklist"] = blacklist.load(out)
            page["undo"] = _undo_hidden(conn, hidden)
        # the note after "+ queue"; a fixed vocabulary, never the raw parameter
        queued = queued if queued in ("added", "already", "full") else None
        return render("dashboard.html", request, open_note=open,
                      queued_note=queued, **page)

    def _undo_hidden(conn, hidden: str | None) -> dict | None:
        """``{"md5"|"set_id", "name"}`` for the undo line after a ×, or None.

        The value comes from the query string, so it is parsed strictly: a
        32-hex md5 or an integer set id, nothing else reaches the form."""
        kind, _, value = (hidden or "").partition(":")
        if kind == "map" and re.fullmatch(r"[0-9a-f]{32}", value):
            row = conn.execute("SELECT artist, title, version FROM library_beatmaps "
                               "WHERE beatmap_md5 = ?", (value,)).fetchone()
            name = (f"{row['artist']} — {row['title']} [{row['version']}]"
                    if row else value[:8])
            return {"md5": value, "name": name}
        if kind == "set" and value.isdigit():
            row = conn.execute("SELECT artist, title FROM library_beatmaps "
                               "WHERE set_id = ? LIMIT 1", (int(value),)).fetchone()
            name = f"{row['artist']} — {row['title']}" if row else f"set {value}"
            return {"set_id": int(value), "name": f"every difficulty of {name}"}
        return None

    @app.get("/learn", response_class=HTMLResponse)
    def learn(request: Request):
        return render("learn.html", request, sections=glossary.SECTIONS,
                      terms=glossary.TERMS)

    @app.get("/maps", response_class=HTMLResponse)
    def maps(request: Request, q: str | None = None,
             sort: str = "recent", status: str | None = None,
             trust: str | None = None, offset: int = 0):
        with index.readonly(out) as conn:
            if conn is None:
                return render("empty.html", request)
            page = data.list_maps(conn, q=q, sort=sort, status=status,
                                  trust_only=(trust == "ok"),
                                  offset=max(0, offset), player=_pinned(conn))
        blocked = blacklist.load(out)
        return render("maps.html", request, **page, q=q or "",
                      status=status or "", trust=trust or "",
                      blocked_maps=set(blocked["maps"]),
                      blocked_sets=set(blocked["sets"]),
                      sorts=list(data.SORTS.items()))

    # -------------------------------------------------------------- tags --

    @app.get("/tags", response_class=HTMLResponse)
    def tags_page(request: Request):
        with index.readonly(out) as conn:
            if conn is None:
                return render("empty.html", request)
            try:
                page = tags.status(conn, out)
                for t in page["tags"]:
                    t["dist"] = tags.distribution(conn, t["id"])
                    t["peak"] = max([b["n"] for b in t["dist"]["bins"]] or [0]) or 1
                page["mine"] = tags.player_view(
                    conn, dashboard.player_for(conn, dashboard.load()))
                page["plots"] = dashboard.trend_plots(list(page["mine"]["tags"].values()))
            except ValueError as exc:               # a bad out/filters/tags.json
                return render("error.html", request, status_code=500, code=500,
                              detail=str(exc))
        return render("tags.html", request, **page)

    @app.get("/tags/{tag_id}", response_class=HTMLResponse)
    def tag_page(request: Request, tag_id: str, sr_min: str = "", sr_max: str = ""):
        if tag_id not in tags.REGISTRY:
            raise HTTPException(status_code=404, detail="no such tag")
        with index.readonly(out) as conn:
            if conn is None:
                return render("empty.html", request)
            try:
                page = tags.status(conn, out)
                info = next(t for t in page["tags"] if t["id"] == tag_id)
                dist = tags.distribution(conn, tag_id)
                player = dashboard.player_for(conn, dashboard.load())
                low, high = tags.sr_window(conn, player)
                low, high = _float_or(sr_min, low), _float_or(sr_max, high)
                top = tags.top_maps(conn, tag_id, limit=25, sr_min=low, sr_max=high)
                mine = tags.player_view(conn, player, tag_ids={tag_id})
                g = mine["tags"].get(tag_id)
                plot = dashboard.trend_plots([g]).get(tag_id) if g else None
            except ValueError as exc:
                return render("error.html", request, status_code=500, code=500,
                              detail=str(exc))
        return render("tag.html", request, tag=info, dist=dist, top=top,
                      peak=max([b["n"] for b in dist["bins"]] or [0]) or 1,
                      stale=page["stale"], library_maps=page["library_maps"],
                      refreshed_at=page["refreshed_at"],
                      small_library=page["small_library"],
                      sr_min=low, sr_max=high, mine=g, plot=plot, player=player)

    # ------------------------------------------------------- collections --

    def _saved_doc(cid: str | None):
        """The sidecar as ``{"id","name","filter","sort"}``, 404 when absent."""
        if cid is None:
            return None
        if not filters.ID_RE.match(cid) or cid in filters.RESERVED_IDS \
                or not (filters.filters_dir(out) / f"{cid}.json").is_file():
            raise HTTPException(status_code=404, detail="no such collection")
        try:
            return filters.load_collection(cid, out)
        except filters.FilterError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from None

    def _resolve(form, cid: str | None, saved: dict | None, from_form: bool):
        """The builder's state, the filter it means and the sort, or an error."""
        error = None
        if from_form:
            st = builder.parse_form(form)
            if st["advanced"] and saved is None:
                st["advanced"] = False
        elif saved is not None:
            st = builder.from_filter(saved["filter"], saved["name"], saved["id"],
                                     saved["sort"]) \
                or builder.advanced(saved["name"], saved["id"], saved["sort"])
            if not saved_has_name(saved):
                st["name"] = ""
        else:
            st = builder.blank()
        if cid:
            st["id"] = cid
        flt = None
        if st["advanced"] or (saved is not None and not from_form):
            flt = saved["filter"]
        else:
            try:
                flt = builder.to_filter(st)
            except builder.BuilderError as exc:
                error = str(exc)
        return st, flt, builder.sort_spec(st), error

    def saved_has_name(saved: dict) -> bool:
        """``load_collection`` falls back to the id as a name; the form must not
        pre-fill that, since a collection is never named for the owner."""
        try:
            raw = json.loads((filters.filters_dir(out) / f"{saved['id']}.json")
                             .read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return bool(raw.get("name"))

    def _builder_page(request: Request, cid: str | None, form, *, from_form: bool,
                      status_code: int = 200, error: str | None = None,
                      notes: dict | None = None):
        saved = _saved_doc(cid)
        with index.readonly(out) as conn:
            if conn is None:
                return render("empty.html", request)
            notes = notes or {}
            st, flt, sort, err = _resolve(form, cid, saved, from_form)
            error = error or err
            player = dashboard.player_for(conn, dashboard.load())
            res = None
            if flt is not None:
                res = collections_page.evaluate(
                    conn, out, {"filter": flt, "sort": sort}, player)
                if res.get("error") and not error:
                    error = res["error"]
                    res = None
            library = dashboard.library_state(conn)
        dirty = saved is None or (from_form and (
            st["name"] != (saved["name"] if saved_has_name(saved) else "")
            or sort != "%s:%s" % filters.parse_sort(saved["sort"])
            or builder.norm(flt) != builder.norm(saved["filter"])))
        last = collections_page.last_export(out)
        entry = (last or {}).get("collections", {}).get(st["name"])
        shown = builder.with_blank_rows(st, form.get("add") if from_form else None)
        return render(
            "collection.html", request, status_code=status_code, cid=cid,
            st=shown, flt=flt, sort=sort, error=error, res=res, saved=saved,
            dirty=dirty, shown=(res["maps"][:collections_page.PREVIEW_ROWS]
                                if res else []),
            exported=entry, last_export=last, library=library, notes=notes,
            adv_json=(json.dumps(flt, indent=2) if st["advanced"] and flt else ""),
            tag_choices=builder.tag_choices(), sort_choices=builder.sort_choices(),
            stat_choices=builder.stat_choices(), tag_ops=builder.TAG_OPS,
            stat_ops=builder.STAT_OPS, played_choices=builder.PLAYED,
            statuses=filters.RANK_STATUSES, labels=builder.label_values(),
            action=f"/collections/{cid}" if cid else "/collections/new")

    @app.get("/collections", response_class=HTMLResponse)
    def collections_list(request: Request):
        with index.readonly(out) as conn:
            if conn is None:
                return render("empty.html", request)
            player = dashboard.player_for(conn, dashboard.load())
            rows = collections_page.saved_rows(conn, out, player)
            library = dashboard.library_state(conn)
        return render("collections.html", request, rows=rows, library=library,
                      last_export=collections_page.last_export(out))

    @app.get("/collections/new", response_class=HTMLResponse)
    def collection_new(request: Request):
        q = request.query_params
        return _builder_page(request, None, q, from_form="f" in q)

    @app.get("/collections/exports/{folder}", response_class=HTMLResponse)
    def collection_export_result(request: Request, folder: str):
        rec = collections_page.export_record(out, folder)
        if rec is None:
            raise HTTPException(status_code=404, detail="no such export")
        return render("collection_export.html", request, rec=rec,
                      man=rec["manifest"])

    @app.get("/collections/{cid}", response_class=HTMLResponse)
    def collection_edit(request: Request, cid: str):
        q = request.query_params
        return _builder_page(request, cid, q, from_form="f" in q,
                             notes={k: q.get(k) for k in ("saved", "note")})

    @app.post("/collections/save")
    async def collection_save(request: Request):
        form = await request.form()
        cid = str(form.get("id") or "") or None
        saved = _saved_doc(cid) if cid else None
        st, flt, sort, err = _resolve(form, cid, saved, True)
        try:
            if err:
                raise filters.FilterError(err)
            if flt is None:
                raise filters.FilterError("add at least one condition first")
            filters.check_name(st["name"])
            new_id = cid or str(form.get("new_id") or "").strip() \
                or filters.slug(st["name"])
            if not new_id:
                raise filters.FilterError("this name gives no usable file id; "
                                          "type one in 'file id'")
            filters.save_collection(out, new_id, st["name"], flt, sort,
                                    overwrite=cid is not None)
        except filters.FilterError as exc:
            return _builder_page(request, cid, form, from_form=True,
                                 status_code=400, error=str(exc))
        return _redirect(f"/collections/{new_id}?saved=1")

    @app.post("/collections/{cid}/export")
    async def collection_export_run(request: Request, cid: str):
        _saved_doc(cid)
        with index.readonly(out) as conn:
            if conn is None:
                return render("empty.html", request)
            player = dashboard.player_for(conn, dashboard.load())
            ids = collections_page.carried_ids(out, cid)
            err = None
            try:
                _pl, folder = collection_export.run(conn, out, ids, player=player)
            except collection_export.ExportError as exc:
                err = str(exc)
        if err:
            return _builder_page(request, cid, {}, from_form=False,
                                 status_code=400, error=err)
        if folder is None:
            return _redirect(f"/collections/{cid}?note=unchanged")
        return _redirect(f"/collections/exports/{folder.name}")

    # ---------------------------------------------------------- settings --

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, saved: int = 0):
        settings = dashboard.load()
        blocked = blacklist.load(out)
        player = None
        library = {"scanned": False, "maps": 0, "age_days": None}
        with index.readonly(out) as conn:
            if conn is not None:
                player = dashboard.player_for(conn, settings)
                library = dashboard.library_state(conn)
        from .. import config as config_mod
        from ..config import lazer_exports, lazer_files, maps_dir, replays_dir
        paths = {
            "out": str(out),
            "index": str(index.db_path(out)),
            "settings": str(dashboard.settings_path()),
            "lazer_files": str(lazer_files()),
            "lazer_exports": str(lazer_exports()),
            "maps": str(maps_dir()),
            "replays": str(replays_dir()),
            # the address this process listens on, not what the config would pick
            "bind": getattr(request.app.state, "bind", None) or (
                f"{config_mod.get('web.host', 'OSU_WEB_HOST', '0.0.0.0')}:"
                f"{config_mod.get('web.port', 'OSU_WEB_PORT', 8765)} (configured)"),
        }
        return render("settings.html", request, settings=settings,
                      player=player, library=library, blocked=blocked, paths=paths,
                      widgets=dashboard.WIDGETS, stretch_choices=dashboard.STRETCH_CHOICES,
                      card_choices=dashboard.CARD_CHOICES, buckets=dashboard.BUCKETS,
                      goal_play_choices=dashboard.GOAL_PLAY_CHOICES,
                      goal_focus_choices=dashboard.GOAL_FOCUS_CHOICES,
                      saved=bool(saved))

    @app.post("/settings")
    async def settings_save(request: Request):
        form = await request.form()
        current = dashboard.load()
        # widgets: the form lists them in the current order, so a move is a
        # reorder of that list, and a toggle cannot silently reorder anything
        widgets = []
        for w in current["widgets"]:
            wid = w["id"]
            window = w["window"]
            allowed = next((x["windows"] for x in dashboard.WIDGETS
                            if x["id"] == wid), ())
            if allowed:
                try:
                    chosen = int(form.get(f"window:{wid}", window))
                except (TypeError, ValueError):
                    chosen = window
                window = chosen if chosen in allowed else w["window"]
            widgets.append({"id": wid, "on": f"w:{wid}" in form, "window": window})
        for idx, w in enumerate(widgets):
            move = form.get(f"move:{w['id']}")
            if move in ("up", "down") and 0 <= idx < len(widgets):
                j = idx - 1 if move == "up" else idx + 1
                if 0 <= j < len(widgets):
                    widgets[idx], widgets[j] = widgets[j], widgets[idx]
        if form.get("reset"):
            dashboard.save(dashboard.defaults())
            return _redirect("/settings?saved=1")
        raw = {
            "player": form.get("player", ""),
            "stretch": form.get("stretch", current["stretch"]),
            "cards": form.get("cards", current["cards"]),
            "buckets": form.getlist("bucket"),
            "goal_plays": form.get("goal_plays", current["goal_plays"]),
            "goal_focus": form.get("goal_focus", current["goal_focus"]),
            "blur": "blur" in form,
            "widgets": widgets,
        }
        dashboard.save(raw)
        return _redirect(str(form.get("next") or "/settings?saved=1"))

    @app.post("/open")
    async def open_in_osu(request: Request):
        """Launch the map in the game, server-side, from a browser that cannot.

        The `osu://` link depends on the browser delegating an unknown scheme to
        the OS handler; Firefox-based browsers refuse unless a pref is set, and
        a phone has no handler at all. This route does the same thing with the
        privileges the service already has (it runs inside the user's session).

        The id is looked up in the index from the submitted md5 — the client
        never supplies a URI, so this cannot be turned into "open anything".
        """
        form = await request.form()
        md5 = str(form.get("md5") or "")
        next_url = str(form.get("next") or "/")
        if form.get("requeue") and playqueue.valid_md5(md5):
            # "retry" on a played queue entry: what follows is a fresh try
            playqueue.requeue(out, md5)
        target = None
        with index.readonly(out) as conn:
            if conn is not None:
                target = _game_uri(conn, md5)
        if target is None:
            note = "no-id"
        else:
            ok, reason = _launch_uri(target, _handler_exec())
            if not ok:
                print(f"[open] {target}: {reason}", file=sys.stderr)
            note = "ok" if ok else "error"
        if request.headers.get("hx-request"):
            # htmx: answer next to the button. No redirect, so the page is not
            # rebuilt and the launch is not mistaken for a fresh showing
            return render("partials/open_note.html", request, open_note=note)
        return _redirect(_with_flag(next_url, f"open={note}"))

    @app.post("/blacklist")
    async def blacklist_add(request: Request):
        form = await request.form()
        scope = str(form.get("scope") or "map")
        if scope == "set" and form.get("set_id"):
            blacklist.add_set(out, int(form.get("set_id")))
            hidden = f"set:{int(form.get('set_id'))}"
        elif form.get("md5"):
            blacklist.add_map(out, str(form.get("md5")))
            hidden = f"map:{form.get('md5')}"
        else:
            hidden = None
        _mirror_blacklist()
        next_url = str(form.get("next") or "/settings")
        # the dashboard offers an undo for what was just hidden
        return _redirect(_with_flag(next_url, f"hidden={hidden}") if hidden else next_url)

    @app.post("/blacklist/remove")
    async def blacklist_remove(request: Request):
        form = await request.form()
        if form.get("md5"):
            blacklist.remove_map(out, str(form.get("md5")))
        if form.get("set_id"):
            blacklist.remove_set(out, int(form.get("set_id")))
        _mirror_blacklist()
        return _redirect(str(form.get("next") or "/settings"))

    # ------------------------------------------------------------ queue --

    @app.post("/queue/add")
    async def queue_add(request: Request):
        form = await request.form()
        md5 = str(form.get("md5") or "")
        if not playqueue.valid_md5(md5):
            raise HTTPException(status_code=400, detail="not a beatmap md5")
        added = playqueue.add(out, md5, str(form.get("why") or ""))
        note = "added" if added else ("full" if len(playqueue.load(out)) >= playqueue.MAX_ITEMS
                                      else "already")
        next_url = str(form.get("next") or "/#w-queue")
        if not next_url.startswith("/") or next_url.startswith("//"):
            next_url = "/#w-queue"           # checked before the flag goes on
        return _redirect(_with_flag(next_url, f"queued={note}"))

    @app.post("/queue/{action}")
    async def queue_edit(request: Request, action: str):
        form = await request.form()
        md5 = str(form.get("md5") or "")
        if action == "clear":
            with index.readonly(out) as conn:
                if conn is not None:
                    player = dashboard.player_for(conn, dashboard.load())
                    playqueue.clear_played(out, conn, player)
        elif action in ("remove", "up", "top", "requeue"):
            if not playqueue.valid_md5(md5):
                raise HTTPException(status_code=400, detail="not a beatmap md5")
            if action == "remove":
                playqueue.remove(out, md5)
            elif action == "requeue":
                playqueue.requeue(out, md5)
            else:
                playqueue.move(out, md5, action)
        else:
            raise HTTPException(status_code=404, detail="no such queue action")
        return _redirect(str(form.get("next") or "/#w-queue"))

    def _mirror_blacklist():
        try:
            conn = index.connect(index.db_path(out))
            try:
                blacklist.mirror(conn, out)
            finally:
                conn.close()
        except Exception as exc:      # the sidecar is canonical; never block on this
            print(f"  ! blacklist mirror: {type(exc).__name__}: {exc}", file=sys.stderr)

    @app.get("/feed", response_class=HTMLResponse)
    def feed(request: Request, tab: str = "sessions", session: str | None = None,
             play: str | None = None, page: int = 1, month: str | None = None,
             all: int = 0, open: str | None = None):
        """Two tabs; each response holds one, the page fetches the other when
        it is wanted, so neither pays for both."""
        tab = tab if tab in sessionview.TABS else sessionview.TABS[0]
        # "new" means plays no digest has covered yet: the newest play a digest
        # saw, not when it ran (replays analysed by hand after a digest ran are
        # still new)
        marker = ((digest.last_window(out) or {}).get("played_at")
                  or digest.last_digest(out)[0])
        shared = {"tab": tab, "marker": marker, "export_enabled": export_mod.enabled(),
                  "digesting": _digest_lock.locked()}
        with index.readonly(out) as conn:
            n_new = 0
            if conn is not None:
                n_new = conn.execute("SELECT COUNT(*) FROM runs"
                                     + (" WHERE played_at > ?" if marker else ""),
                                     (marker,) if marker else ()).fetchone()[0]
            if tab == "sessions":
                settings = dashboard.load()
                return render("feed.html", request, **shared, n_new=n_new, open_note=open,
                              settings=settings, pending=digest.pending(out),
                              **sessionview.build(conn, out, settings, play=play,
                                                  session=session, page=page, month=month,
                                                  show_all=bool(all)))
            n_players = conn.execute("SELECT COUNT(DISTINCT player) FROM runs").fetchone()[0] \
                if conn is not None else 0
        waiting = digest.pending(out)
        items = digest.load_digests(out)
        # "0 plays over 0 maps" says nothing: count them, do not render them,
        # unless replays are still queued or the export failed: then the
        # emptiness is the news. Only the newest digest can still warn about
        # queued replays.
        for n, i in enumerate(items):
            i["health"] = None if n else digest.live_health(
                (i["data"] or {}).get("ingest"), out)
            i["export_error"] = digest.export_error(i["data"] or {})

        def _empty(i):
            return (i["data"] and not i["data"].get("n_runs")
                    and not i["health"] and not i["export_error"])

        n_empty = sum(1 for i in items if _empty(i))
        items = [i for i in items if not _empty(i)]
        return render("feed.html", request, **shared, items=items, n_empty=n_empty,
                      n_new=n_new, n_players=n_players,
                      n_waiting=waiting["exported"] + waiting["failed"],
                      gap_minutes=dashboard.SESSION_GAP_MINUTES,
                      export_binary=export_mod.binary_path() is not None)

    @app.get("/map/{beatmap_md5}", response_class=HTMLResponse)
    def map_page(request: Request, beatmap_md5: str, sort: str = "played_at",
                 run: str = "", tab: str = "", open: str = "",
                 queued: str = ""):
        with index.readonly(out) as conn:
            if conn is None:
                return render("empty.html", request)
            page = data.map_page(conn, beatmap_md5, sort=sort,
                                  player=_pinned(conn))
            if page is not None:
                mapview.build(conn, page, run=run, tab=tab)
        if page is None:
            raise HTTPException(status_code=404, detail="no such beatmap")
        page["notes"] = annotations.for_map(out, beatmap_md5)
        blocked = blacklist.load(out)
        page["blocked_maps"] = set(blocked["maps"])
        page["blocked_sets"] = set(blocked["sets"])
        page["tabs"] = data.map_tabs(page)
        page["open_note"] = open if open in ("ok", "no-id", "error") else ""
        page["queued"] = queued
        page["in_queue"] = any(i["md5"] == beatmap_md5 for i in playqueue.load(out))
        return render("map.html", request, **page)

    @app.get("/map/{beatmap_md5}/attempts", response_class=HTMLResponse)
    def map_attempts(request: Request, beatmap_md5: str, sort: str = "played_at"):
        with index.readonly(out) as conn:
            if conn is None:
                raise HTTPException(status_code=404, detail="no index")
            page = data.map_page(conn, beatmap_md5, sort=sort,
                                  player=_pinned(conn))
        if page is None:
            raise HTTPException(status_code=404, detail="no such beatmap")
        return render("partials/attempts.html", request, **mapview.decorate(page))

    @app.get("/run/{run_id}", response_class=HTMLResponse)
    def run_page(request: Request, run_id: str, tab: str = "", open: str = ""):
        with index.readonly(out) as conn:
            if conn is None:
                return render("empty.html", request)
            page = data.run_page(conn, run_id)
            if page is not None:
                page["nav"] = data.run_neighbours(conn, page["run"])
                runview.build(conn, page, tab)
        if page is None:
            raise HTTPException(status_code=404, detail="no such run")
        page["notes"] = annotations.for_map(out, page["run"]["beatmap_md5"],
                                            page["run"]["replay_md5"])
        from ..coach import load_system_prompt
        flat = page["notes"]["map"] + page["notes"]["run"]
        stored = critiques.load(out, run_id)
        page["critique"] = stored
        page["critique_stale"] = critiques.is_stale(
            stored, page["metrics"], flat, load_system_prompt())
        # the tab is the only generator: for a one-run selection it stores a scope
        # artifact, and that is what this page shows when it exists
        system = coach.load_ask_prompt()
        built = None
        with index.readonly(out) as scope_conn:
            if scope_conn is not None:
                built = scope.build(
                    scope_conn, out,
                    {"runs": [run_id], "maps": [], "since": None, "until": None},
                    system=system)
        page["scope_hash"] = built["hash"] if built else None
        page["scope_answer"] = (answers.load(out, built["hash"])
                                if built else None)
        page["llm_available"] = bool(_llm_key())
        page["llm_allowed"] = _llm_allowed(request)
        page["tabs"] = runview.tabs(page)
        page["open_note"] = open if open in ("ok", "no-id", "error") else ""
        return render("run.html", request, **page)

    @app.get("/run/{run_id}/report.txt", response_class=PlainTextResponse)
    def run_report_text(run_id: str):
        """The deterministic report as plain text — what the copy button copies.

        Same `report_sections` data the page renders, so the pasted text cannot
        drift from the cards, and it is the seam the critique tab will feed to
        a model later.
        """
        with index.readonly(out) as conn:
            if conn is None:
                raise HTTPException(status_code=404, detail="no index")
            row = data.get_run(conn, run_id)
        if row is None:
            raise HTTPException(status_code=404, detail="no such run")
        text = data.report_text(data._row_dict(row))
        if not text:
            raise HTTPException(status_code=404, detail="no metrics for this run")
        return PlainTextResponse(
            text, headers={"Content-Disposition": f'inline; filename="{run_id}.txt"'})


    # ---------------------------------------------------------------- ask --

    def _selection_state(request: Request, **extra):
        """Resolve the query into a selection, the built summary, and every URL.

        The selection and the question are the URL; nothing is remembered between
        requests. Each candidate row carries the link that adds it, each tray chip
        the link that removes it, so the picker needs no client-side state.
        """
        selection = scope.from_query(request.query_params)
        with index.readonly(out) as conn:
            if conn is None:
                return None
            built = scope.build(conn, out, selection, system=coach.load_ask_prompt())
            picked = {r["run_id"] for r in built["rows"]}
            picked_maps = {r["beatmap_md5"] for r in built["rows"]}
            mq = request.query_params.get("mq") or ""
            candidates = data.critique_candidates(
                conn, picked, picked_maps, mq, limit=PICKER_PAGE,
                min_attempts=selection.get("min_attempts") or 0)
            saved = data.answers(conn)

        def query_for(changes):
            merged = dict(selection)
            merged.update(changes)
            return "/ask?" + urlencode(
                {k: ",".join(v) if isinstance(v, list) else (v or "")
                 for k, v in merged.items() if v})

        tray = []
        for run_id in selection["runs"]:
            tray.append({"label": run_id, "kind": "replay",
                         "remove": query_for({"runs": [r for r in selection["runs"]
                                                       if r != run_id]})})
        for md5 in selection["maps"]:
            row = next((r for r in built["rows"] if r["beatmap_md5"] == md5), None)
            tray.append({"label": (row or {}).get("map_name") or md5, "kind": "map",
                         "remove": query_for({"maps": [m for m in selection["maps"]
                                                       if m != md5]})})
        if selection["since"] or selection["until"]:
            tray.append({"label": " · ".join(x for x in (
                scope._PRESET_LABEL.get(selection["since"], selection["since"])
                or "", selection["until"] and f"until {selection['until']}" or "")
                if x), "kind": "range", "remove": query_for({"since": None, "until": None})})
        if selection["mods"]:
            tray.append({"label": f"only {selection['mods']} plays", "kind": "mods",
                         "remove": query_for({"mods": None})})
        if (selection.get("min_attempts") or 0) >= 2:
            tray.append({"label": f"maps played {selection['min_attempts']}+ times",
                         "kind": "attempts",
                         "remove": query_for({"min_attempts": None})})

        for row in candidates["runs"]:
            row["add"] = query_for({"runs": selection["runs"] + [row["run_id"]]})
        for row in candidates["maps"]:
            row["add"] = query_for({"maps": selection["maps"] + [row["md5"]]})
        attempt_chips = [{"label": "any", "add": query_for({"min_attempts": None}),
                          "on": not selection.get("min_attempts")}]
        for n in scope.ATTEMPT_FILTERS:
            attempt_chips.append({"label": f"≥{n}",
                                  "add": query_for({"min_attempts": n}),
                                  "on": selection.get("min_attempts") == n})
        mod_chips = [{"label": "any", "add": query_for({"mods": None}),
                      "on": not selection["mods"]}]
        for key in scope.MOD_FILTERS:
            mod_chips.append({"label": key, "add": query_for({"mods": key}),
                              "on": selection["mods"] == key})
        presets = [{"label": label, "add": query_for({"since": key, "until": None})}
                   for key, label in (("today", "today"), ("session", "this session"),
                                      ("7d", "last 7 days"), ("30d", "last 30 days"))]

        def rows_url(kind, offset):
            params = {"kind": kind, "offset": offset, "mq": mq}
            params.update({k: (",".join(v) if isinstance(v, list) else (v or ""))
                           for k, v in selection.items() if v})
            return "/ask/rows?" + urlencode(params)

        return {"selection": selection, "built": built, "tray": tray,
                "candidates": candidates, "saved": saved, "presets": presets,
                "mod_chips": mod_chips, "attempt_chips": attempt_chips,
                "runs_more": candidates["runs_more"],
                "maps_more": candidates["maps_more"],
                "runs_next": (rows_url("runs", PICKER_PAGE)
                              if candidates["runs_more"] else None),
                "maps_next": (rows_url("maps", PICKER_PAGE)
                              if candidates["maps_more"] else None),
                "clear": "/ask", "mq": mq,
                "question": selection.get("question") or "",
                "clear_question": query_for({"question": None}),
                "form": {"runs": ",".join(selection["runs"]),
                         "maps": ",".join(selection["maps"]),
                         "since": selection["since"] or "",
                         "until": selection["until"] or "",
                         "q": selection.get("question") or ""}}

    @app.get("/ask", response_class=HTMLResponse)
    def ask_page(request: Request):
        state = _selection_state(request)
        if state is None:
            return render("empty.html", request)
        return render("ask.html", request, **state,
                      max_bytes=scope.MAX_TEXT_BYTES,
                      stored=answers.load(out, state["built"]["hash"]) is not None,
                      llm_available=bool(_llm_key()),
                      llm_allowed=_llm_allowed(request))

    @app.get("/ask/rows", response_class=HTMLResponse)
    def ask_rows(request: Request, kind: str = "runs", offset: int = 0,
                 mq: str = ""):
        """The next page of one picker list, as HTML rows plus a fresh sentinel."""
        if kind not in ("runs", "maps"):
            raise HTTPException(status_code=400, detail="kind is 'runs' or 'maps'")
        selection = scope.from_query(request.query_params)
        with index.readonly(out) as conn:
            if conn is None:
                raise HTTPException(status_code=404, detail="no index")
            resolved = scope.resolve(conn, selection)
            picked = {r["run_id"] for r in resolved}
            picked_maps = {r["beatmap_md5"] for r in resolved}
            page = data.critique_candidates(
                conn, picked, picked_maps, mq, limit=PICKER_PAGE,
                runs_offset=offset if kind == "runs" else 0,
                maps_offset=offset if kind == "maps" else 0,
                min_attempts=selection.get("min_attempts") or 0)
        rows = page["runs"] if kind == "runs" else page["maps"]
        more = page["runs_more"] if kind == "runs" else page["maps_more"]
        for row in rows:
            row["add"] = "/ask?" + urlencode(
                {k: ",".join(v) if isinstance(v, list) else (v or "")
                 for k, v in dict(selection,
                                  runs=(selection["runs"] + [row["run_id"]]) if kind == "runs"
                                  else selection["runs"],
                                  maps=(selection["maps"] + [row["md5"]]) if kind == "maps"
                                  else selection["maps"]).items() if v})
        params = {"kind": kind, "offset": offset + PICKER_PAGE, "mq": mq}
        params.update({k: (",".join(v) if isinstance(v, list) else (v or ""))
                       for k, v in selection.items() if v})
        return render("partials/pickrows_body.html", request, rows=rows,
                      more=more, kind=kind,
                      next_url="/ask/rows?" + urlencode(params))

    @app.get("/ask/{digest}", response_class=HTMLResponse)
    def ask_artifact(request: Request, digest: str):
        doc = answers.load(out, digest)
        if doc is None:
            raise HTTPException(status_code=404, detail="no such answer")
        return render("ask_artifact.html", request, doc=doc,
                      selection=doc.get("selection") or {},
                      reopen="/ask?" + urlencode(
                          {k: ",".join(v) if isinstance(v, list) else (v or "")
                           for k, v in (doc.get("selection") or {}).items() if v}))

    @app.post("/ask/generate")
    def ask_generate(request: Request, runs: str = Form(""),
                     maps: str = Form(""), since: str = Form(""),
                     until: str = Form(""), q: str = Form("")):
        if not _llm_allowed(request):
            raise HTTPException(status_code=403,
                                detail="LLM routes are local-only (web.llm_remote = false)")
        if not _llm_key():
            raise HTTPException(status_code=400, detail=(
                "no LLM key configured: run `osu-critique setup` or set OSU_LLM_KEY"))
        selection = scope.from_query({"runs": runs, "maps": maps, "since": since,
                                      "until": until, "q": q})
        system = coach.load_ask_prompt()
        with index.readonly(out) as conn:
            if conn is None:
                raise HTTPException(status_code=404, detail="no index")
            built = scope.build(conn, out, selection, system=system)
        # A large selection is sent anyway: the owner asked for a warning, not a
        # gate. The panel shows the number before the click.
        digest = built["hash"]
        if answers.load(out, digest) is not None:
            return _redirect(f"/ask/{digest}")
        if "text/event-stream" in request.headers.get("accept", ""):
            return StreamingResponse(
                _stream_answer(digest, built, selection, system),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
        try:
            text, model = coach.generate_critique(system, built["text"])
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        _save_answer(digest, built, selection, system, model, text)
        return _redirect(f"/ask/{digest}")

    def _save_answer(digest, built, selection, system, model, text):
        answers.save(out, answers.build(
            digest=digest, text=built["text"], selection=selection,
            system=system, model=model, body=text, n_runs=built["n_runs"],
            n_maps=built["n_maps"], first=built["first"], last=built["last"],
            question=selection.get("question")))
        _sync_notes()

    def _stream_answer(digest, built, selection, system):
        q: queue.Queue = queue.Queue()
        result: dict = {}

        def worker():
            try:
                text, model = coach.generate_critique(system, built["text"],
                                                      on_delta=q.put)
                result["text"], result["model"] = text, model
            except Exception as exc:
                result["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                q.put(None)

        threading.Thread(target=worker, daemon=True).start()
        while True:
            chunk = q.get()
            if chunk is None:
                break
            yield "data: " + json.dumps({"delta": chunk}) + "\n\n"
        if result.get("error"):
            yield "data: " + json.dumps({"error": result["error"]}) + "\n\n"
            yield "data: [DONE]\n\n"
            return
        _save_answer(digest, built, selection, system, result.get("model"),
                     result.get("text") or "")
        yield "data: " + json.dumps({"done": True, "hash": digest,
                                     "url": f"/ask/{digest}"}) + "\n\n"
        yield "data: [DONE]\n\n"

    @app.post("/ask/{digest}/delete")
    def ask_delete(digest: str):
        answers.remove(out, digest)
        _sync_notes()
        return _redirect("/ask")

    # Old links and bookmarks keep working: the page changed its name, not its job.
    @app.get("/critique")
    def old_critique(request: Request):
        return RedirectResponse("/ask?" + request.url.query, status_code=301)

    @app.get("/critique/{digest}")
    def old_critique_artifact(digest: str):
        return RedirectResponse(f"/ask/{digest}", status_code=301)

    # -------------------------------------------------------------- json --

    @app.get("/api/runs")
    def api_runs(q: str | None = None, sort: str = "recent",
                 status: str | None = None, trust: str | None = None,
                 offset: int = 0, limit: int = 120):
        with index.readonly(out) as conn:
            if conn is None:
                return JSONResponse({"maps": [], "total": 0})
            return data.list_maps(conn, q=q, sort=sort, status=status,
                                  trust_only=(trust == "ok"),
                                  offset=max(0, offset), limit=min(limit, 500),
                                  player=_pinned(conn))

    @app.get("/api/map/{beatmap_md5}")
    def api_map(beatmap_md5: str, sort: str = "played_at"):
        with index.readonly(out) as conn:
            if conn is None:
                raise HTTPException(status_code=404, detail="no index")
            page = data.map_page(conn, beatmap_md5, sort=sort,
                                  player=_pinned(conn))
        if page is None:
            raise HTTPException(status_code=404, detail="no such beatmap")
        page.pop("cross_attempt", None)
        return page

    @app.get("/api/objects/{run_id}")
    def api_objects(run_id: str):
        """The per-object record, as written by ``analyze`` (no reshaping)."""
        with index.readonly(out) as conn:
            if conn is None:
                raise HTTPException(status_code=404, detail="no index")
            run = index.get_run(conn, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="no such run")
        path = run["objects_path"]
        if not path or not Path(path).is_file():
            raise HTTPException(status_code=404, detail="no object records for this run")
        try:
            with open(path) as fh:
                doc = json.load(fh)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=500, detail=f"unreadable objects: {exc}")
        return JSONResponse(doc)

    @app.get("/api/cover/{beatmap_md5}")
    def api_cover(beatmap_md5: str, size: str = "card"):
        with index.readonly(out) as conn:
            if conn is None:
                raise HTTPException(status_code=404, detail="no index")
            bm = index.get_beatmap(conn, beatmap_md5)
            if bm is None or not bm["set_id"]:
                # A recommendation is usually a map you have never played, and
                # ``beatmaps`` only holds played ones — the library row is the
                # fallback, and it is the row that carries the set id.
                bm = index.get_library_beatmap(conn, beatmap_md5)
        if bm is None or not bm["set_id"]:
            raise HTTPException(status_code=404, detail="no cover for this beatmap")
        if size not in covers.SIZES:
            raise HTTPException(status_code=400, detail="size is 'card' or 'hero'")
        path = covers.ensure(out, bm["set_id"], size)
        if path is None:
            raise HTTPException(status_code=404, detail="cover unavailable")
        return FileResponse(path, media_type="image/jpeg",
                            headers={"Cache-Control": "public, max-age=604800"})

    # --------------------------------------------------------- home screen --

    @app.get("/manifest.webmanifest")
    def manifest():
        """Add-to-home-screen: a pink disc, standalone, no service worker."""
        return JSONResponse({
            "name": "osu!critique",
            "short_name": "osu!critique",
            "description": "Local replay analysis, your data.",
            "start_url": "/",
            "scope": "/",
            "display": "standalone",
            "background_color": "#0a0c12",
            "theme_color": "#0a0c12",
            "icons": [
                {"src": "/icon-192.png", "sizes": "192x192",
                 "type": "image/png", "purpose": "any maskable"},
                {"src": "/icon-512.png", "sizes": "512x512",
                 "type": "image/png", "purpose": "any maskable"},
            ],
        }, media_type="application/manifest+json")

    @app.get("/icon-{size}.png")
    def app_icon(size: int):
        if size not in (180, 192, 512):
            raise HTTPException(status_code=404, detail="no such icon size")
        return Response(content=icons.png(size), media_type="image/png",
                        headers={"Cache-Control": "public, max-age=604800"})

    # ------------------------------------------------------------- digest --

    _digest_lock = threading.Lock()

    @app.post("/feed/digest")
    def run_digest(since: str = Form(""), next: str = Form("/feed")):
        """Run the digest now (ingest + summary). One at a time."""
        if not _digest_lock.acquire(blocking=False):
            raise HTTPException(status_code=409,
                                detail="a digest is already running — give it a moment")
        try:
            doc = digest.build(outdir=out, since=since.strip() or None,
                               ingest_first=True, quiet=True)
        except Exception as exc:  # noqa: BLE001 - show the reason, not a traceback
            raise HTTPException(status_code=500, detail=(
                f"digest failed: {type(exc).__name__}: {exc}"))
        finally:
            _digest_lock.release()
        print(f"digest: {doc.get('n_runs', 0)} new runs, {doc.get('path')}",
              file=sys.stderr)
        # only local paths: the form says where it came from, never elsewhere
        return _redirect(next if next in ("/", "/feed", "/feed?tab=digests") else "/feed")

    # -------------------------------------------------------- annotations --

    def _sync_notes():
        """Mirror the sidecars into the index (best-effort: files are truth)."""
        try:
            conn = index.connect(index.db_path(out))
            try:
                index.sync_annotations(conn, out)
                index.sync_critiques(conn, out)
                index.sync_answers(conn, out)
                conn.commit()
            finally:
                conn.close()
        except Exception:  # a locked index must not lose the note
            pass

    def _tags(raw: str) -> list[str]:
        return [t for t in str(raw or "").replace(",", " ").split() if t]

    def _redirect(url: str) -> RedirectResponse:
        # only same-site paths: a form field must not become an open redirect
        if not url.startswith("/") or url.startswith("//"):
            url = "/"
        return RedirectResponse(url, status_code=303)

    @app.post("/map/{beatmap_md5}/annotations")
    def add_map_note(beatmap_md5: str, body: str = Form(""),
                     t: str = Form(""), tag: str = Form("")):
        text = body.strip()
        if not text:
            raise HTTPException(status_code=400, detail="an empty note is not a note")
        try:
            t_map = annotations.parse_time(t)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        annotations.add(out, beatmap_md5, text, scope="map", t_map=t_map,
                        tags=_tags(tag))
        _sync_notes()
        return _redirect(f"/map/{beatmap_md5}?tab=notes")

    @app.post("/run/{run_id}/annotations")
    def add_run_note(run_id: str, body: str = Form(""), t_map: str = Form(""),
                     tag: str = Form(""), scope: str = Form("run")):
        with index.readonly(out) as conn:
            if conn is None:
                raise HTTPException(status_code=404, detail="no index")
            run = index.get_run(conn, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="no such run")
        text = body.strip()
        if not text:
            raise HTTPException(status_code=400, detail="an empty note is not a note")
        try:
            t = annotations.parse_time(t_map)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        scoped = "map" if scope == "map" else "run"
        annotations.add(out, run["beatmap_md5"], text, scope=scoped,
                        replay_md5=run["replay_md5"], t_map=t, tags=_tags(tag))
        _sync_notes()
        return _redirect(f"/run/{run_id}?tab=notes")

    @app.post("/annotations/{note_id}/delete")
    def delete_note(note_id: str, next: str = Form("/")):
        md5 = annotations.find_owner(out, note_id)
        if md5:
            annotations.remove(out, md5, note_id)
            _sync_notes()
        return _redirect(next)

    # ---------------------------------------------------------- critiques --

    def _llm_key():
        from ..config import llm_key
        return llm_key()

    def _llm_allowed(request: Request) -> bool:
        """``web.llm_remote`` gates the routes that spend money.

        Default true (the owner's choice); when false, only a loopback client
        may ask for a critique — reading the pages stays open either way.
        """
        from ..config import get
        value = get("web.llm_remote", "OSU_WEB_LLM_REMOTE", True)
        if isinstance(value, str):
            allowed = value.strip().lower() not in ("0", "false", "no", "off")
        else:
            allowed = bool(value)
        if allowed:
            return True
        host = request.client.host if request.client else ""
        return host in ("127.0.0.1", "::1", "localhost")

    @app.post("/run/{run_id}/critique/delete")
    def delete_critique(run_id: str, next: str = Form("/")):
        critiques.remove(out, run_id)
        _sync_notes()
        return _redirect(next)

    @app.get("/run/{run_id}/frames")
    def frames(run_id: str):
        """Reserved for replay playback: the seam exists, the renderer does not."""
        return JSONResponse(
            {"detail": "playback is not implemented; this route is reserved so "
                       "adding it needs no schema change."}, status_code=501)

    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz():
        return "ok"

    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, exc: StarletteHTTPException):
        # API routes and the streaming client get JSON; a plain form POST gets
        # a readable page
        wants_json = (request.url.path.startswith("/api/")
                      or "text/event-stream" in request.headers.get("accept", ""))
        if wants_json:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return render("error.html", request, status_code=exc.status_code,
                      code=exc.status_code, detail=exc.detail)

    return app


# ------------------------------------------------------------------ startup --

def _ensure_index(out: Path) -> dict:
    """Sweep on boot when the index is missing, stale, or from another build.

    A derived DB written by an older release is rebuilt without asking: the
    server refusing to start after an upgrade would be worse than the rebuild.
    """
    if not (out / index.DB_FILENAME).exists():
        return index.sweep(out, quiet=True)
    try:
        drift = index.check(out)
    except index.SchemaMismatch:
        return index.sweep(out, rebuild=True, quiet=True)
    if drift.get("ok"):
        return {"runs": 0, "skipped": True}
    return index.sweep(out, quiet=True)
