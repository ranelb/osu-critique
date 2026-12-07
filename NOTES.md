## FIXED: lazer float life-bar offsets broke ingest; digest hid it (2026-12-07, claude)
Every lazer replay from ~2026-11-16 on carries life-bar offsets like `809.22`; `slider==0.8.4`
`replay._consume_life_bar_graph` did `int(offset)` and raised `ValueError`, so 190 of 193 replays
(2026-11-16 → 12-07) failed and the index silently stopped at Nov 16.
- `io/replay.py` replaces that private parser at import (`float(offset)`); `load_replay` is the one
  loader, and `digest._replay_md5` / `pairing._pair_by_md5` now go through it. If a slider bump
  ever lands, check the patch still applies (`tests/test_pairing_float_lifebar.py` will say).
- Failed replays go to `out/digests/.failed` (`{path: "ErrClass: msg"}`) and are retried on every
  ingest even though the watermark has passed them; deleted files drop off the list.
- `ingest(limit=n)` now advances the watermark only over the files it looked at (it used to skip
  the rest of the backlog the same way).
- The digest's first line says `⚠ N replays failed to analyse (ValueError ×N)` when any did.
Still open, low priority: `runs.replay_path` is NULL for ~3,580 of 3,804 rows, so nothing maps an
index row back to its `.osr` (`replay_md5` is the header hash, not the file hash). The 190 were
analysed by hand before the fix (tags are `find_replays.py` `suggested_tag`, not digest-style).

## Replay join: per-class miss rates (2026-11-28, claude)
`scripts/replay_join.py` (run from the dir holding `out/`, `PYTHONPATH=src`): 3,060 NM/HD/NF runs, 735 maps,
overall miss 4.34%. Class comes from the map (walks, curves, legs), result from the replay.
Contrast = class miss rate minus the rest of the same map; "adj" also matches leg distance + tempo.
Map-clustered bootstrap 95% CI. Findings (adj, pp): curvy_stream +4.5 [2.2, 6.8], hexagon +6.1, pentagon +4.5,
star +2.2 [1.8, 2.6], square +2.4, line +2.7, circle +1.6 (CI spans 0), triangle 0.0.
Raw star (+4.2) is half "wide jumps are hard"; the adjusted number is the honest one.
Caveats: DT/HR/EZ/RX runs skipped; walks/curves not yet in `FEATURE_VERSION`/recommend (Phase E bump pending);
labels are the owner's subjective review (20 windows), so detector precision is only spot-checked.
Squares on soft rain 696-713 are a real 4-note square lap repeated at ~100 ms, not false positives.
