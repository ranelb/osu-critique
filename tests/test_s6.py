"""OVERHAUL §6: the shared helpers the refactor moved copies onto.

Invariants:
- ``index.readonly`` yields None without an index and always closes the handle,
  also when the body raises;
- ``write_json_atomic`` keeps each caller's format, sets the mode before the
  file appears, leaves no temporary behind, and a failed write keeps the old file;
- ``stats.median`` / ``stats.percentile`` are the exact definitions the copies had.
"""

from __future__ import annotations

import json
import sqlite3
import stat

import pytest

from osu_critique import index, stats
from osu_critique.fsutil import write_json_atomic
from test_index import metrics, write_run


@pytest.fixture(autouse=True)
def no_lazer_scan(monkeypatch):
    monkeypatch.setattr(index._MapResolver, "_build", lambda self: {})


def test_readonly_yields_none_without_an_index(tmp_path):
    with index.readonly(tmp_path / "nothing") as conn:
        assert conn is None


def test_readonly_closes_even_when_the_body_raises(tmp_path):
    out = tmp_path / "out"
    write_run(out, metrics(tag="a", replay="a" * 32))
    index.sweep(out)
    with pytest.raises(RuntimeError):
        with index.readonly(out) as conn:
            assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
            held = conn
            raise RuntimeError("boom")
    with pytest.raises(sqlite3.ProgrammingError):          # closed
        held.execute("SELECT 1")


def test_write_json_atomic_keeps_the_callers_format(tmp_path):
    p = tmp_path / "deep" / "x.json"
    doc = {"b": 1, "a": "é"}
    write_json_atomic(p, doc, indent=1, sort_keys=True, ensure_ascii=False)
    assert p.read_text(encoding="utf-8") == json.dumps(
        doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    write_json_atomic(p, doc, indent=None)
    assert p.read_text() == json.dumps(doc) + "\n"
    assert [f.name for f in p.parent.iterdir()] == ["x.json"]   # no temp left


def test_write_json_atomic_sets_the_mode_and_keeps_the_old_file_on_failure(tmp_path):
    p = tmp_path / "settings.json"
    write_json_atomic(p, {"ok": 1}, mode=0o600)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    with pytest.raises(TypeError):
        write_json_atomic(p, {"bad": object()})
    assert json.loads(p.read_text()) == {"ok": 1}
    assert [f.name for f in tmp_path.iterdir()] == ["settings.json"]


def test_median_and_percentile_are_the_old_definitions():
    assert stats.median([]) is None
    assert stats.median([3, 1, 2]) == 2.0 and isinstance(stats.median([3, 1, 2]), float)
    assert stats.median([1, 2, 3, 4]) == 2.5
    vals = [5, 1, 4, 2, 3]
    assert stats.percentile(vals, 0) == 1 and stats.percentile(vals, 100) == 5
    assert stats.percentile(vals, 50) == 3
    assert stats.percentile(vals, 90) == 5            # nearest rank, not interpolated
