"""Export saved smart collections as versioned, immutable folders.

``docs/collections.md`` section 3 is the design, ``docs/collection_export.md``
is what is built. This module writes **files**; it never opens the game's
database (``client.realm``) and never touches the lazer store.

One export = one new folder under ``out/collections/exports/``::

    v0007_2026-11-28/
      collection.db        stable binary, what lazer's first-run wizard reads
      Songs/               empty; the wizard refuses a folder without it
      collections.osdb     Collection Manager format (o!dm8, gzip)
      manifest.json        per collection: name, filter hash, n, added/dropped
      members/<id>.txt     one md5 per line
    LATEST                 text file naming the newest folder

Everything is a pure function of (members, names, date): the same input writes
the same bytes. The only wall-clock read is the default for ``date``.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import shutil
import struct
from datetime import date as _date, datetime
from pathlib import Path

from . import filters

#: value of the leading int in ``collection.db``. Lazer discards it
#: (``sr.ReadInt32(); // Version``); this is the newest value the wiki names.
COLLECTION_DB_VERSION = 20250107
#: Collection Manager header written by its current writer (full, not ``min``)
OSDB_VERSION = "o!dm8"
OSDB_EDITOR = "osu-critique"
#: the footer every CM file ends with; its reader rejects the file without it
OSDB_FOOTER = "By Piotrekol"
OSDB_ENTRY_NAME = "uncompressed_collection_NOTosdb.NOTosdb"
MANIFEST_VERSION = 1
MD5_RE = re.compile(r"^[0-9a-f]{32}$")
FOLDER_RE = re.compile(r"^v(\d{4,})_(\d{4}-\d{2}-\d{2})$")
#: .NET DateTime.ToOADate epoch (what the osdb header stores as a double)
_OA_EPOCH = _date(1899, 12, 30)


class ExportError(ValueError):
    """Anything that makes an export unsafe or ambiguous; the CLI exits 2."""


def exports_dir(outdir) -> Path:
    return Path(outdir) / "collections" / "exports"


# --------------------------------------------------------- binary writers --

def _uleb128(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _db_string(s: str) -> bytes:
    """Stable's ``String``: 0x0b, ULEB128 byte length, UTF-8."""
    raw = s.encode("utf-8")
    return b"\x0b" + _uleb128(len(raw)) + raw


def _net_string(s: str) -> bytes:
    """.NET ``BinaryWriter.Write(string)``: 7-bit length prefix, UTF-8 (no 0x0b)."""
    raw = s.encode("utf-8")
    return _uleb128(len(raw)) + raw


def write_collection_db(collections) -> bytes:
    """``collections``: ``[(name, [md5, ...])]`` -> stable ``collection.db`` bytes.

    Layout (ppy/osu wiki "Legacy database file structure", and the reader in
    ``osu.Game/Database/LegacyCollectionImporter.cs``): int version, int count,
    then per collection a String name, an int map count and that many String
    md5s. Little-endian ints.
    """
    buf = bytearray(struct.pack("<ii", COLLECTION_DB_VERSION, len(collections)))
    for name, md5s in collections:
        buf += _db_string(name)
        buf += struct.pack("<i", len(md5s))
        for m in md5s:
            buf += _db_string(m)
    return bytes(buf)


def oadate(d: _date) -> float:
    """.NET OLE Automation date of midnight ``d`` (what ``ToOADate`` returns)."""
    return float((d - _OA_EPOCH).days)


def write_osdb(collections, when: _date) -> bytes:
    """``collections``: ``[(name, [map dict])]`` -> Collection Manager ``.osdb``.

    A map dict has ``md5`` and optionally ``map_id``, ``set_id``, ``artist``,
    ``title``, ``version``, ``mode``, ``sr``; unknown ids are -1 and unknown
    text is empty (Collection Manager's own "not known" values).

    Layout (``OsdbCollectionHandler.cs`` in Piotrekol/CollectionManager, format
    ``o!dm8``): a plain BinaryWriter string of the version, then a gzip stream
    whose payload repeats the version, a double OADate, the editor, an int
    collection count and per collection: name, int online id, int map count,
    maps (int map id, int set id, artist, title, difficulty, md5, comment, byte
    mode, double stars), an int count of hash-only maps and those hashes; and
    finally the footer string. Writes are deterministic: the gzip header carries
    no time.
    """
    p = bytearray()
    p += _net_string(OSDB_VERSION)
    p += struct.pack("<d", oadate(when))
    p += _net_string(OSDB_EDITOR)
    p += struct.pack("<i", len(collections))
    for name, maps in collections:
        p += _net_string(name)
        p += struct.pack("<i", -1)                       # online id: none
        p += struct.pack("<i", len(maps))
        for m in maps:
            p += struct.pack("<ii", _int(m.get("map_id")), _int(m.get("set_id")))
            p += _net_string(m.get("artist") or "")
            p += _net_string(m.get("title") or "")
            p += _net_string(m.get("version") or "")
            p += _net_string(m["md5"])
            p += _net_string("")                          # user comment
            p += struct.pack("<B", _int(m.get("mode"), 0) & 0xFF)
            sr = m.get("sr")
            p += struct.pack("<d", float(sr) if sr is not None else 0.0)
        p += struct.pack("<i", 0)                         # hash-only maps
    p += _net_string(OSDB_FOOTER)
    raw = io.BytesIO()
    with gzip.GzipFile(filename=OSDB_ENTRY_NAME, fileobj=raw, mode="wb",
                       compresslevel=9, mtime=0) as gz:
        gz.write(bytes(p))
    return _net_string(OSDB_VERSION) + raw.getvalue()


def _int(v, default=-1) -> int:
    return default if v is None else int(v)


# --------------------------------------------------------- binary readers --
# The tests round-trip what the writers produce through these, and ``export``
# re-reads every file it just wrote before the folder is allowed to exist.

class _Reader:
    def __init__(self, data: bytes):
        self.b, self.i = data, 0

    def take(self, n):
        if self.i + n > len(self.b):
            raise ExportError("unexpected end of file")
        out = self.b[self.i:self.i + n]
        self.i += n
        return out

    def int32(self):
        return struct.unpack("<i", self.take(4))[0]

    def double(self):
        return struct.unpack("<d", self.take(8))[0]

    def byte(self):
        return self.take(1)[0]

    def uleb(self):
        n = shift = 0
        while True:
            b = self.byte()
            n |= (b & 0x7F) << shift
            if not b & 0x80:
                return n
            shift += 7

    def db_string(self):
        flag = self.byte()
        if flag == 0:
            return None
        if flag != 0x0B:
            raise ExportError(f"bad string marker 0x{flag:02x}")
        return self.take(self.uleb()).decode("utf-8")

    def net_string(self):
        return self.take(self.uleb()).decode("utf-8")


def read_collection_db(data: bytes) -> list[tuple[str, list[str]]]:
    r = _Reader(data)
    r.int32()                                             # version
    out = []
    for _ in range(r.int32()):
        name = r.db_string()
        out.append((name, [r.db_string() for _ in range(r.int32())]))
    if r.i != len(data):
        raise ExportError("collection.db has trailing bytes")
    return out


def read_osdb(data: bytes) -> dict:
    """The inverse of :func:`write_osdb` (``o!dm8`` only), following the
    reference reader: version string, gzip stream, ... footer."""
    head = _Reader(data)
    version = head.net_string()
    if version != OSDB_VERSION:
        raise ExportError(f"unsupported osdb version {version!r}")
    r = _Reader(gzip.decompress(data[head.i:]))
    if r.net_string() != version:
        raise ExportError("osdb inner version differs from the header")
    saved = r.double()
    editor = r.net_string()
    cols = []
    for _ in range(r.int32()):
        name = r.net_string()
        online_id = r.int32()
        maps = []
        for _ in range(r.int32()):
            m = {"map_id": r.int32(), "set_id": r.int32(),
                 "artist": r.net_string(), "title": r.net_string(),
                 "version": r.net_string(), "md5": r.net_string(),
                 "comment": r.net_string(), "mode": r.byte(), "sr": r.double()}
            maps.append(m)
        hashes = [r.net_string() for _ in range(r.int32())]
        cols.append({"name": name, "online_id": online_id, "maps": maps,
                     "hash_only": hashes})
    if r.net_string() != OSDB_FOOTER:
        raise ExportError("osdb footer is invalid")
    if r.i != len(r.b):
        raise ExportError("osdb has trailing bytes")
    return {"version": version, "saved": saved, "editor": editor,
            "collections": cols}


# ------------------------------------------------------------- the export --

def _check_name(name) -> str:
    if not isinstance(name, str) or not name:
        raise ExportError("a collection needs a non-empty name")
    if name != name.strip():
        raise ExportError(f"name {name!r} has leading or trailing space; the "
                          "name is exported exactly, so fix it in the filter")
    if any(ord(c) < 32 for c in name):
        raise ExportError(f"name {name!r} contains a control character")
    return name


def _label(m: dict) -> str:
    return f"{m.get('artist') or '?'} - {m.get('title') or '?'} [{m.get('version') or '?'}]"


def filter_hash(flt, sort) -> str:
    """Short, stable id of what a collection *means* (filter + sort)."""
    blob = json.dumps({"filter": flt, "sort": sort}, sort_keys=True,
                      separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def list_versions(outdir) -> list[tuple[int, str]]:
    """Existing ``(counter, folder name)``, oldest first."""
    d = exports_dir(outdir)
    found = []
    for p in d.iterdir() if d.is_dir() else ():
        m = FOLDER_RE.match(p.name)
        if m and p.is_dir():
            found.append((int(m.group(1)), p.name))
    return sorted(found)


def latest(outdir) -> str | None:
    """The folder ``LATEST`` names, if it still exists."""
    f = exports_dir(outdir) / "LATEST"
    try:
        name = f.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return name if name and (exports_dir(outdir) / name).is_dir() else None


def _previous(outdir) -> dict | None:
    """``{"folder", "manifest", "members": {name: [md5]}}`` of the LATEST export."""
    name = latest(outdir)
    if name is None:
        return None
    base = exports_dir(outdir) / name
    try:
        man = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
        members = {}
        for c in man["collections"]:
            text = (base / c["members_file"]).read_text(encoding="utf-8")
            members[c["name"]] = text.split()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ExportError(
            f"cannot read the previous export {name} ({type(exc).__name__}: "
            f"{exc}); fix or remove LATEST rather than diff against a guess"
        ) from None
    return {"folder": name, "manifest": man, "members": members}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def plan(conn, outdir, ids, *, player=None, when: _date | None = None) -> dict:
    """Evaluate the saved filters and diff them against LATEST. Writes nothing.

    Returns ``{"when", "version", "folder", "previous", "collections", "changed",
    "warnings"}``; each collection has ``id name filter_hash sort members maps
    added dropped``.
    """
    when = when or _date.today()
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise ExportError("no collections given")
    prev = _previous(outdir)
    cols, names, warnings = [], {}, []
    for cid in ids:
        sidecar = filters.filters_dir(outdir) / f"{cid}.json"
        if not filters.ID_RE.match(cid) or not sidecar.is_file():
            raise ExportError(f"{cid!r} is not a saved filter id under "
                              f"{filters.filters_dir(outdir)} (a path is not "
                              "accepted: the id names the members file)")
        try:
            coll = filters.load_collection(str(sidecar), outdir)
        except filters.FilterError as exc:
            raise ExportError(str(exc)) from None
        # load_collection falls back to the id; an export never names a
        # collection for the owner, so the sidecar must carry the name itself
        raw = json.loads((filters.filters_dir(outdir) / f"{coll['id']}.json")
                         .read_text(encoding="utf-8"))
        name = _check_name(raw.get("name"))
        if name in names:
            raise ExportError(f"filters {names[name]!r} and {coll['id']!r} both "
                              f"name their collection {name!r}")
        names[name] = coll["id"]
        try:
            res = filters.evaluate(conn, outdir, coll["filter"], player=player,
                                   sort=coll["sort"])
        except filters.FilterError as exc:
            raise ExportError(f"{coll['id']}: {exc}") from None
        if res["n"] == 0:
            raise ExportError(f"{coll['id']} selects no maps; refusing to export "
                              "an empty collection (stale index? run `library scan`)")
        maps = []
        for m in res["maps"]:
            if not MD5_RE.match(m["beatmap_md5"] or ""):
                raise ExportError(f"{coll['id']}: {m['beatmap_md5']!r} is not an md5")
            maps.append({"md5": m["beatmap_md5"], "map_id": m["beatmap_id"],
                         "set_id": m["set_id"], "artist": m["artist"],
                         "title": m["title"], "version": m["version"],
                         "mode": m.get("mode", 0), "sr": m["sr"]})
        warnings += [f"{coll['id']}: {w}" for w in res["warnings"]]
        members = [m["md5"] for m in maps]
        if len(set(members)) != len(members):
            raise ExportError(f"{coll['id']}: duplicate md5 in the result")
        old = (prev or {}).get("members", {}).get(name)
        seen_old, seen_new = set(old or ()), set(members)
        added = [m for m in members if m not in seen_old]
        gone = [m for m in (old or []) if m not in seen_new]
        cols.append({
            "id": coll["id"], "name": name, "sort": res["sort"],
            "filter_hash": filter_hash(coll["filter"], coll["sort"]),
            "members": members, "maps": maps, "added": added,
            "dropped": _label_dropped(conn, gone), "new": old is None,
        })
    version = max((n for n, _ in list_versions(outdir)), default=0) + 1
    changed = any(c["new"] or c["added"] or c["dropped"] for c in cols)
    return {"when": when, "version": version,
            "folder": f"v{version:04d}_{when.isoformat()}",
            "previous": prev["folder"] if prev else None,
            "collections": cols, "changed": changed, "warnings": warnings}


def _label_dropped(conn, md5s) -> list[dict]:
    out = []
    for m in md5s:
        row = conn.execute("SELECT artist, title, version FROM library_beatmaps "
                           "WHERE beatmap_md5 = ?", (m,)).fetchone()
        out.append({"md5": m, "label": _label(dict(row)) if row else None})
    return out


def _manifest(pl: dict, files: dict) -> dict:
    cols = []
    for c in pl["collections"]:
        cols.append({
            "id": c["id"], "name": c["name"], "filter_hash": c["filter_hash"],
            "sort": c["sort"], "n": len(c["members"]),
            "members_file": f"members/{c['id']}.txt",
            "new": c["new"],
            "n_added": len(c["added"]), "n_dropped": len(c["dropped"]),
            "added": c["added"], "dropped": c["dropped"],
        })
    return {"manifest_version": MANIFEST_VERSION, "version": pl["version"],
            "date": pl["when"].isoformat(), "previous": pl["previous"],
            "collections": cols, "files": files}


def write_export(outdir, pl: dict) -> Path:
    """Write the planned folder: build in a scratch dir, verify, rename into
    place, then point ``LATEST`` at it. A version folder is never edited or
    overwritten; an existing name is an error."""
    base = exports_dir(outdir)
    final = base / pl["folder"]
    if final.exists():
        raise ExportError(f"{final} already exists; versions are immutable")
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / f".tmp-{pl['folder']}-{os.getpid()}"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        (tmp / "members").mkdir(parents=True)
        (tmp / "Songs").mkdir()
        db = write_collection_db([(c["name"], c["members"])
                                  for c in pl["collections"]])
        osdb = write_osdb([(c["name"], c["maps"]) for c in pl["collections"]],
                          pl["when"])
        _verify(pl, db, osdb)
        (tmp / "collection.db").write_bytes(db)
        (tmp / "collections.osdb").write_bytes(osdb)
        files = {"collection.db": _sha(db), "collections.osdb": _sha(osdb)}
        for c in pl["collections"]:
            text = "".join(m + "\n" for m in c["members"]).encode("utf-8")
            (tmp / "members" / f"{c['id']}.txt").write_bytes(text)
            files[f"members/{c['id']}.txt"] = _sha(text)
        man = json.dumps(_manifest(pl, files), indent=2, sort_keys=True) + "\n"
        (tmp / "manifest.json").write_text(man, encoding="utf-8")
        tmp.rename(final)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    latest_tmp = base / ".LATEST.tmp"
    latest_tmp.write_text(pl["folder"] + "\n", encoding="utf-8")
    latest_tmp.replace(base / "LATEST")
    return final


def _verify(pl: dict, db: bytes, osdb: bytes) -> None:
    """Parse our own output and compare it to the plan; a mismatch aborts."""
    want = [(c["name"], c["members"]) for c in pl["collections"]]
    if read_collection_db(db) != want:
        raise ExportError("collection.db does not read back as planned")
    got = read_osdb(osdb)["collections"]
    if [(c["name"], [m["md5"] for m in c["maps"]]) for c in got] != want:
        raise ExportError("collections.osdb does not read back as planned")


def render_plan(pl: dict, folder: Path | None = None) -> str:
    lines = [f"export {pl['folder']} (previous: {pl['previous'] or 'none'})"]
    for c in pl["collections"]:
        diff = "new" if c["new"] else f"+{len(c['added'])} -{len(c['dropped'])}"
        lines.append(f"  {c['name']!r}: {len(c['members'])} maps ({diff})")
        for d in c["dropped"][:10]:
            lines.append(f"    dropped {d['md5']}  {d['label'] or ''}".rstrip())
        if len(c["dropped"]) > 10:
            lines.append(f"    ... {len(c['dropped']) - 10} more in manifest.json")
    for w in pl["warnings"]:
        lines.append(f"  ! {w}")
    if folder is not None:
        lines += ["", f"wrote {folder}", "import (game closed): first-time setup wizard "
                  "-> import from previous version -> pick that folder; tick "
                  "Collections only."]
        if any(c["dropped"] for c in pl["collections"]):
            lines.append("merge is by name and never removes: the dropped maps "
                         "above must be removed in game by hand.")
    return "\n".join(lines)


def parse_date(text: str) -> _date:
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise ExportError(f"--date {text!r}: expected YYYY-MM-DD") from None


def run(conn, outdir, ids, *, player=None, when=None, force=False,
        dry_run=False) -> tuple[dict, Path | None]:
    """plan + (unless nothing changed or ``dry_run``) write. Returns the plan
    and the folder written, if any."""
    pl = plan(conn, outdir, ids, player=player, when=when)
    if dry_run or (not pl["changed"] and not force):
        return pl, None
    return pl, write_export(outdir, pl)
