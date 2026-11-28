#!/usr/bin/env python3
"""Write an osu! collection as ``out/collections/<name>.json`` (``{name, md5s}``).

Owner-run, one-way, read-only: the sidecar is the input of ``osu-critique aimslop
train``. It never writes to the game's data and never runs by itself.

stable   ``collection.db`` is a small binary file; this script reads it directly:

    python scripts/export_collection.py --stable /path/to/osu!/collection.db

lazer    collections live in ``client.realm`` and nothing in Python reads Realm. The
         script **copies** the file to a temp dir and runs the tiny .NET reader in
         ``scripts/realm_collections/`` on the copy (needs a .NET 8 SDK and NuGet
         access the first time; the copy is deleted afterwards):

    python scripts/export_collection.py --lazer            # default data dir
    python scripts/export_collection.py --lazer --realm /path/to/client.realm

Close osu! first if you can: a copy taken while the game writes may be inconsistent.
Add ``--name aimslop`` to write only that collection. Without a collection the
tag does nothing, so there is nothing to commit: ``out/`` is gitignored.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))


def _uleb(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7


def _string(buf: bytes, pos: int) -> tuple[str, int]:
    """osu! string: 0x00 = null, 0x0b = ULEB128 length + UTF-8 bytes."""
    marker = buf[pos]
    pos += 1
    if marker == 0:
        return "", pos
    n, pos = _uleb(buf, pos)
    return buf[pos:pos + n].decode("utf-8", "replace"), pos + n


def read_stable(path: Path) -> list[dict]:
    """``collection.db``: version(i32), count(i32), then name + md5 list per collection."""
    buf = path.read_bytes()
    _version, count = struct.unpack_from("<ii", buf, 0)
    pos, out = 8, []
    for _ in range(count):
        name, pos = _string(buf, pos)
        (n,) = struct.unpack_from("<i", buf, pos)
        pos += 4
        md5s = []
        for _ in range(n):
            md5, pos = _string(buf, pos)
            md5s.append(md5.lower())
        out.append({"name": name, "md5s": md5s})
    return out


def read_lazer(realm: Path) -> list[dict]:
    if shutil.which("dotnet") is None:
        sys.exit("export_collection: the lazer reader needs the .NET 8 SDK (`dotnet`)")
    with tempfile.TemporaryDirectory(prefix="osu-realm-copy-") as tmp:
        copy = Path(tmp) / "client.realm"
        shutil.copyfile(realm, copy)               # the original is only ever read
        dump = Path(tmp) / "dump"
        subprocess.run(["dotnet", "run", "--project",
                        str(ROOT / "scripts" / "realm_collections"), "--",
                        str(copy), str(dump)], check=True)
        return [json.loads(p.read_text()) for p in sorted(dump.glob("*.json"))]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--stable", type=Path, metavar="COLLECTION_DB")
    src.add_argument("--lazer", action="store_true")
    ap.add_argument("--realm", type=Path, help="client.realm (default: lazer data dir)")
    ap.add_argument("--name", help="only this collection")
    ap.add_argument("--outdir", type=Path, default=None, help="default: osu-critique's out/")
    args = ap.parse_args()

    from osu_critique.config import lazer_data, outdir
    if args.stable:
        collections = read_stable(args.stable)
    else:
        realm = args.realm or (lazer_data() / "client.realm")
        collections = read_lazer(realm)
    target = (args.outdir or outdir()) / "collections"
    target.mkdir(parents=True, exist_ok=True)
    wrote = 0
    for c in collections:
        if args.name and c["name"] != args.name:
            continue
        safe = re.sub(r"[^\w\-]", "_", c["name"]) or "collection"
        (target / f"{safe}.json").write_text(json.dumps(
            {"name": c["name"], "md5s": sorted(set(c["md5s"]))}) + "\n")
        print(f"{c['name']}: {len(set(c['md5s']))} maps -> {target / (safe + '.json')}")
        wrote += 1
    if not wrote:
        print("no matching collection found", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
