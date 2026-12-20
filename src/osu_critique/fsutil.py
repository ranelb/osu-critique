"""One atomic JSON write for every sidecar and cache this project owns.

A crash mid-write must leave the old file, never a truncated one: write a
temporary file in the same directory, then ``os.replace`` it over the target
(atomic on one filesystem). The temporary name is unique per call, so two
writers racing on one sidecar cannot interleave into the same ``.tmp``; the
last replace wins whole.

Each caller keeps its own on-disk format (indent, key order, ASCII escaping),
so moving a module onto this helper changes no file it writes beyond a
trailing newline.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def write_json_atomic(path, doc, *, indent: int | None = 2, sort_keys: bool = False,
                      ensure_ascii: bool = True, mode: int | None = None) -> Path:
    """Write ``doc`` as JSON to ``path`` atomically and return the path.

    ``mode`` (e.g. ``0o600``) is set on the temporary file before the replace,
    so the target never exists with looser permissions, even for an instant.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(doc, indent=indent, sort_keys=sort_keys,
                      ensure_ascii=ensure_ascii) + "\n"
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path
