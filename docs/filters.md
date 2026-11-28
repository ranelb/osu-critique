# Saved filters

`src/osu_critique/filters.py`. A saved filter is a JSON tree over tags, library
stats and play facts. It compiles to **one parameterised SQL statement** over
the derived index and evaluates to an ordered list of maps. Design:
[collections.md](collections.md) section 2; tags: [tags.md](tags.md).

Read-only: nothing here writes the index, the blacklist or the replays.

## Shape

```json
{
  "name": "Short streams near my comfort",
  "sort": "tag:streamy:desc",
  "filter": { "all": [
    { "tag": "streamy", "is": true },
    { "tag": "short", "gte": 0.5 },
    { "stat": "sr", "around_comfort": [-0.5, 0.8] },
    { "status": ["ranked", "loved"] },
    { "not": { "relax_only": true } },
    { "set_dedupe": "best" }
  ] }
}
```

Saved under `out/filters/<id>.json` (`id` = `[a-z0-9_-]+`); `collections eval`
also takes a path. `tags.json` in that folder is the tag overrides, not a filter.

### Nodes and leaves

| node | meaning |
|---|---|
| `{"all": [...]}` / `{"any": [...]}` | non-empty list; the key is the only key |
| `{"not": node}` | negation |

| leaf | forms |
|---|---|
| `{"tag": id, ...}` | `gte` / `lte` (percentile 0..1), `is` (`true`/`false`, or a label string for label tags) |
| `{"stat": col, ...}` | `gte`, `lte`, `between: [lo, hi]`, `in: [...]`, `around_comfort: [lo, hi]` (sr only; offsets from your comfort star rating) |
| `{"status": [...]}` | `rank_status` in the list: ranked, approved, loved, qualified, pending, wip, graveyard |
| `{"played": bool}` | at least one run by the player |
| `{"relax_only": bool}` | every run by the player is Relax (and there is one) |
| `{"blacklisted": bool}` | in the blacklist sidecar (map or set) |
| `{"mode": 0..3}` | game mode |
| `{"set_dedupe": "best"\|"all"}` | one map per set, the best by the sort; root `all` only |

Stat columns are a fixed whitelist (`filters.STATS`: sr, bpm, length_ms, ar, od,
cs, hp, object counts, the spacing/flow shares, strain maxima, sustained
numbers). Anything else is an error.

### Defaults that are decisions

- **Std only** unless the filter has a `mode` leaf.
- **Blacklisted maps and sets are excluded** unless the filter has a
  `blacklisted` leaf.
- **NULL never matches a stat.** A map with no star rating is not "below 5*",
  and `not` of a stat leaf does not rescue it (unknown, not false). A tag leaf
  is an existence test, so `{"not": {"tag": "streamy", "is": true}}` does match
  a map the tag could not score.
- **`around_comfort` needs history.** With no play history it is a `FilterError`,
  not an empty list. The number is `recommend.comfort_for`, the same comfort the
  dashboard shows; the result prints it.
- **Unknown tags, stats, ops and stray keys are errors** with a path
  (`filter.all[1].not: unknown stat 'zzz'`). Nothing is silently ignored.

## Order and determinism

`sort` is `<stat>[:asc|:desc]` or `tag:<id>[:asc|:desc]` (default `sr:desc`;
without a direction `sr` and tag scores sort high-first, other stats low-first).
Ties break on `beatmap_md5`, so the order is total. The same index, sidecars and
filter give the same bytes: `collections eval --json` is byte-equal between
calls. `set_dedupe: best` picks the first row of each set in that same order.

Values never enter the SQL text; only whitelisted column names do. The player,
tag ids, thresholds and blacklist entries are bound parameters.

## Commands

```
osu-critique collections list [--json]
osu-critique collections eval <id|path> [--sort S] [--limit N] [--player P] [--json]
osu-critique collections eval --filter '<json>'   # ad hoc
```

Exit 0 with the listing, 2 with `error: ...` for an invalid filter, an unreadable
file or a missing index. Warnings (a tag with no rows, tags never refreshed) are
part of the result, not stderr.

## Not here

Export to the game (`collection.db`/`.osdb`), the `/collections` builder page,
`farm_score` and DT variants are later stages in
[collections.md](collections.md) section 6.
