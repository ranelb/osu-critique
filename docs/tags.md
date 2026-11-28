# Tags

`src/osu_critique/tags.py`. A tag is a named per-map value with a kind, a
version and an explanation. Filters ([filters.md](filters.md)) talk about tags,
library stats and play facts, never about raw detector output. The design is
[collections.md](collections.md) section 1; this page is what is built.

## Storage

`map_tags` in `out/index.sqlite`, one row per (map, tag):

| column | meaning |
|---|---|
| `beatmap_md5`, `tag_id` | key |
| `value` | percentile 0..1 inside the standard-mode library, higher = more of the tag. NULL for label tags |
| `flag` | the bool view: `value >= threshold` (label tags: 1 when a label exists) |
| `label` | categorical tags only (`bpm_band`) |
| `version` | the tag's registry version when the row was written |
| `explain_json` | `{text, threshold, input}`: the number behind the verdict, shown on the tag page |
| `computed_at` | refresh timestamp |

Derived and disposable like the rest of the file: `index --rebuild` drops it,
`tags refresh` rewrites it. The aimslop tag ([aimslop.md](aimslop.md)) lands in
the same table (`tag_id = 'aimslop'`) when a model exists; without a model it has
no rows and no error.

## Rule tags

Percentiles are midrank (ties share the mean rank), computed over the std maps
in `library_beatmaps` and recomputed in full on every refresh. A bool tag is
**never a raw cut-off**: the default threshold is the 75th percentile, so the
tag means "top quarter of *this* library" and the threshold printed on the tag
page moves with the library.

| id | input | notes |
|---|---|---|
| `streamy` | `sustained_share` | share of objects in sustained runs |
| `jumpy` | `jump_share + bigjump_share` | spacing buckets |
| `flowy` | `flow_share` | turns <= 45 degrees |
| `snappy` | `anti_flow_share` | turns >= 135 degrees |
| `short` | `-length_ms` | exact inverse of `marathon` |
| `marathon` | `length_ms` | |
| `aim_heavy` | rosu `aim / (aim + speed)` | needs `[stars]`; unscored without it |
| `speed_heavy` | rosu `speed / (aim + speed)` | same |
| `bpm_band` | `bpm` | label: `<120`, `120-149`, `150-179`, `180-199`, `200-219`, `220+` |

A map missing a tag's input is **unscored for that tag** (no row), not scored
zero. Mania/taiko/catch maps get no rows at all.

## Overrides

Optional `out/filters/tags.json`:

```json
{ "thresholds": { "streamy": 0.6 } }
```

Only the flag moves; `value` is unchanged. A bad file (unknown tag, label tag,
value outside 0..1, wrong shape) is an error that names the file, never a silent
fall back to the defaults.

## Commands and page

```
osu-critique tags refresh [--outdir DIR]   # recompute every tag
osu-critique tags status [--json]          # rows per tag, staleness
```

`library scan` refreshes tags itself after the scan. `status` reports **stale**
when the std library size differs from the last refresh, or a stored row
has an older tag version than the registry; `/tags` shows the same line. With
fewer than 20 std maps `refresh` warns: percentiles over a handful of maps are
a ranking of the handful.

`/tags` lists every tag with its rule, threshold and counts; `/tags/<id>` shows
the distribution and the strongest maps with the stored explanation. Read-only:
no tag is created or edited from the page.

## Adding a tag

Append a `Tag(...)` to `RULE_TAGS` with a new id, an `input` function over a
`library_beatmaps` row, an `explain` function and `version = 1`. Bump `version`
when the rule changes; the stale check does the rest. Do not reuse an id for a
different meaning: saved filters name tags by id.
