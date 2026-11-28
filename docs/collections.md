# Collections: tags, smart collections, export (design)

Status: **design; stages 1-4 (tag registry + rule tags + `/tags`, saved filters + `collections eval`, `collections export`, the `/collections` page) are implemented, see [tags.md](tags.md), [filters.md](filters.md), [collection_export.md](collection_export.md) and [collections_web.md](collections_web.md); everything else is not.** It builds on the `aimslop`
tag work (a tag percentile from a collection-trained model, with a local
sidecar JSON under `out/collections/`) and does not redesign it.

osu-critique already knows what a map *is* (`library_beatmaps`, `docs/library.md`)
and what a player is weak at (`docs/recommend.md`). This adds the third piece
for an osu!lazer player who farms pp: **name groups of maps, keep them as
permanent collections in the game, and keep them current.**

Goal in one sentence: `library scan` finds maps, tags describe them, saved
filters select them, export puts the result into lazer as a collection.

## Non-goals and rules that stay

- No auth, no new network path. `web.llm_remote` is untouched; every new route
  is a local read/write like `/blacklist`.
- No model in the path of a collection's *contents* except the learned-tag
  scorer, which is a small local model with printed features.
- **Never write `client.realm`.** Never touch the lazer store, `replays/` or
  `out/` outside the new `out/collections/` and `out/filters/` sidecars.
- Derived data is disposable, authored data is a sidecar. Same split as the
  rest of the repo: the index is a projection, sidecars are the truth.
- Collections reference maps by `.osu` md5, which is already the library key,
  so no id mapping layer is needed.

## 1. Tag registry

One module (`tags.py`) owns every tag. A tag is a **named per-map value** with
a kind, a version and an explanation. Filters (section 2) only ever see tags,
stats and play/status facts, never raw detector output.

```python
Tag = {
  "id":      "stream_heavy",          # stable, lowercase, [a-z0-9_]
  "kind":    "rule" | "learned" | "derived",
  "type":    "bool" | "score",        # score = 0..1 percentile within the library
  "version": 1,                       # bump -> recompute column
  "needs":   ["library", "plays", "profile"],   # data it reads
  "explain": callable(row) -> str,    # the 2-3 contributing numbers
}
```

Storage: a derived table `map_tags(md5, tag_id, value, version, explain_json)` in
`out/index.sqlite`, rebuilt by `library scan` / `tags refresh`, versioned like
`FEATURE_VERSION` (a tag version bump recomputes only that tag). Not a column per
tag: the registry grows, the schema must not.

### 1a. Rule tags

A rule tag is a predicate over existing `library_beatmaps` columns and
`features_json`. They are a table in code, thresholds in one place, each with
the same `explain`. Starters, all from features that exist today:

| tag | rule (continuous input first, bool is a view of it) |
|---|---|
| `streamy` | `stream_share` / `sustained_share` percentile, bool above the library's 75th |
| `jumpy` | `jump_share + bigjump_share` percentile |
| `flowy` / `snappy` | `flow_share` / `anti_flow_share` percentile |
| `short` / `marathon` | `length_ms` percentile |
| `bpm_band` | bucket of `bpm` (not a bool: stored as the bucket label) |
| `aim_heavy` / `speed_heavy` | rosu `aim / (aim + speed)` percentile |

Rule: a bool tag is always `percentile >= p` of a **score** tag, never a raw
cut-off, so the threshold moves with the library and is printed on the tag
page. Thresholds the owner can edit live in `out/filters/tags.json`
(authored, optional); absent means the shipped defaults.

### 1b. Learned tags (from owner collections)

The owner's existing lazer collection is the training set. This is the
`aimslop` design generalised to any named collection:

1. **Ingest** a collection as `out/collections/<name>.json`, authored sidecar:
   ```json
   { "schema_version": 1, "name": "<collection>", "tag": "<tag id>",
     "md5s": ["..."], "source": "lazer-export|osdb|collection.db|manual",
     "updated": "..." }
   ```
   How the md5 list gets there is section 3 (read side: an export file or a
   copy of the game's data read by a throwaway script, never in-process).
2. **Train** on request only (`osu-critique tags train <tag>`): positive-unlabelled.
   Members are positives, every other std map is *unlabelled*, not negative. A
   small logistic over ~8 library features, `class_weight` or the Elkan-Noto
   correction, **GroupKFold by `set_id`** (members come in whole sets; plain CV
   leaks). Gradient boosting scored higher in the investigation but the
   logistic is explainable; start there and keep the contributing features on
   every card.
3. **Store** the score as a percentile rank in the library (`map_tags`,
   `type=score`) and a bool tag at a printed percentile (default: top 20 %).
   The model file is a derived artefact beside the sidecar (coefficients +
   feature list + library size + CV AUC), not authored.
4. **Report honestly.** AUC and recall-at-top-k are printed under PU, and
   labelled as lower bounds (unlabelled positives count as errors). A tag with
   CV AUC under 0.65 is saved but marked `weak` and not offered in the builder
   by default.

Known gaps that limit the first learned tags: no run-length of consecutive wide
snaps, no timing-monotony or rhythm-variance feature, no required-cursor-speed
(distance over time) percentiles, no slider-velocity feature. These are new
`features_json` keys (a `FEATURE_VERSION` bump), added *when a tag needs them*,
and each lands with a fixture in `tests/fixtures/library/`.

**Names are the owner's.** A learned tag's id is whatever the sidecar says
(`"tag"`), and the collection it trains on is whichever the owner points at.
Nothing is named automatically and no tag is shipped pre-trained.

Retrain is never automatic. A rescan re-scores with the stored model;
retraining is an owner action, because the training set is the owner's taste.

### 1c. Derived scores: `farm_score`

A *farm score* answers "how much pp does this map give **me** per try". It is
a derived score tag, per player, recomputed on refresh. Effort is **tries**,
not minutes: the expected number of attempts until the play reaches the
target (a clear at the player's target accuracy).

```
pp_gain    = profile gain if a play at acc_target were added to the
             player's top plays (weighted pp: 0.95^i over the sorted list)
tries      = E[attempts until a play reaches acc_target]  = 1 / p_reach
farm_score = pp_gain / tries             # pp per try; stored as percentile
```

Pieces and where each comes from:

- **Map pp at a target accuracy.** rosu-pp performance for the map at
  `acc_target`, NM (DT lazily, section 4). `acc_target` is the player's own
  typical accuracy at that star band, from `runs` (the same half-star band
  median `recommend` already uses). Needs `[stars]`; with no band median (<5
  runs) the tag is absent, never guessed.
- **Marginal profile gain, not raw pp.** A 200 pp map is worth nothing to a
  player whose top plays are all above 400. `pp_gain` inserts the candidate
  pp into the player's top-play list and takes the change in weighted total.
  The list is optional external input: pp values from `profile.py` (API v2,
  already used by `profile`/`status`; allowed here, only when the owner has
  the key configured and only for this input) or, offline, rosu-pp over the
  stored runs. With neither, the tag is absent. The source used is printed.
- **`p_reach` from the player's history.** For each played map, did any
  attempt reach `acc_target` of its band, and how many attempts did that
  take (attempts up to and including the first reach; maps never reached
  count as censored, not as infinite). Fit a smooth function of
  `sr - comfort_sr` (`recommend.comfort_levels`) to the per-attempt reach rate,
  so a never-played map gets a number from its stars alone. `tries = 1 /
  p_reach`, capped; a map the fit says is out of range (below
  `recommend.CLEARABLE_GAP_PP`-style clearability) has `farm_score = 0`.
  Same gate as everywhere else: no number from n < 10 runs in the fitted band;
  played maps may use their own attempts as a prior-weighted refinement.
- **Not conflated with weakness.** `farm_score` ranks pp per try. It does not
  use the weakness profile and does not replace `recommend`; a smart
  collection may filter on both.

What it deliberately does not claim: a true pp forecast. It is a ranking over
the library under three stated assumptions (target accuracy from history,
tries from history, profile list as given), printed on the card.

Taste tags (`aimslop`, farm, streams) and the farm score are independent: the
combination "tag X and top farm score" is exactly what a saved filter is for.

## 2. Saved filters (smart collections)

A smart collection is `{name, filter, export}` in `out/filters/<id>.json`
(authored sidecar, mirrored into a table like `blacklist`). Its *members* are
never stored as authored data: they are the filter evaluated over the library.

### Filter language

JSON, evaluated in SQL over `library_beatmaps` joined to `map_tags` and a small
`play_facts` view (per md5: played, attempts, best acc, last played). No
free-text eval, no scripting.

```json
{ "all": [
    { "tag": "aimslop", "gte": 0.9 },
    { "stat": "length_ms", "between": [45000, 120000] },
    { "stat": "sr", "around_comfort": [-0.5, 0.5] },
    { "status": ["ranked", "loved"] },
    { "played": false },
    { "not": { "tag": "marathon" } }
] }
```

Operators: `all`, `any`, `not`; leaves are `tag` (`gte`/`lte`/`is`), `stat` (any
first-class library column, `gte`/`lte`/`between`/`in`), `status`
(`rank_status`), `played` (bool) / `relax_only` (bool, a map only played in
Relax is never "unplayed", the `recommend` rule), `blacklisted` (default
excluded), `sr` with `around_comfort: [lo, hi]` resolved against
`recommend.comfort_levels` at evaluation time, `set_dedupe: "best"|"all"`
(one difficulty per set, as `recommend` does).

Rules:
- An unknown tag or stat is an error shown in the UI, not an empty result.
- NULL `sr` (no rosu-pp) never matches an `sr` leaf: "cannot rank" is not zero.
- Sorting is deterministic: a named sort key (`farm_score`, `sr`, tag score)
  then md5. Same corpus + same filter = same list, byte for byte.
- Mode defaults to std, `mode` is a leaf.

### Web UI: `/collections`

New page, same stack as the rest (FastAPI + Jinja + htmx, no build step, minimal
`app.js`).

- **List**: saved smart collections, member count, last refresh, last export, a
  stale badge when the library or a tag changed since.
- **Builder** (`/collections/new`, `/collections/<id>`): a row-per-leaf form
  (tag / stat / status / played / comfort range), `all`/`any` toggle, add/remove
  leaf. Every change posts via htmx and re-renders **a live preview**: count,
  the first N cards (same card partial as Play-next, with the tag values that
  matched), and a sort selector. No client-side filtering: the preview is the
  server's SQL, so it cannot disagree with the export.
- **Save** writes the sidecar and redirects (no re-post, same pattern as
  `/settings`). **Export** is a button that writes the file(s) of section 3 and
  shows the path plus the import steps.
- **Tag page** (`/tags`, `/tags/<id>`): registry list, per-tag distribution,
  model quality, and for learned tags the **review panel** of section 5.
- Phone width and the 620 px nav wrap still hold; the page adds a seventh nav
  entry, so check wrap at 320 px.

CLI mirror (the testable contract, like `recommend --json`): 
`osu-critique collections {list,eval <id> [--json],export <id>,refresh}`.

## 3. Export and import

osu-critique writes **files**, never the game's database.

### What lazer can take

Verified against the game's source (ppy/osu `master`, read 2026-11-28):

- Lazer has no in-app "import collection" button. Its built-in importer
  (`LegacyCollectionImporter`) runs only from the first-time-setup wizard
  ("import from previous version", re-openable from Settings, General, Run
  setup wizard), pointed at a folder. It reads a file named exactly
  `collection.db` in that folder, merges by collection name (existing names get
  the missing md5s appended), never deletes, and dedupes md5s.
- **The folder is only accepted if it looks like a stable install**
  (`LegacyImportManager.IsUsableForStableImport`): it must contain an
  `osu!.*.cfg`, or a `Songs` or `Skins` directory. A folder holding only
  `collection.db` is rejected by the folder picker. So every export folder
  carries an **empty `Songs/` directory**; with no `osu!.*.cfg` lazer falls back
  to `<folder>/Songs`, which has no beatmaps, so the beatmap pass has nothing to
  do. The collections pass is chained after the beatmap pass whether or not
  Beatmaps is ticked, so tick **Collections only**.
- Not verified at runtime (this repo never opens the game): that the wizard run
  over the empty `Songs/` completes without a notification error. The source
  says it does (`ImportFromStableAsync` imports an empty list); the first real
  import is the test.
- Third-party importers exist that read `collection.db` or `.osdb` and write
  only the collection table of a closed game, with a backup, a schema/version
  guard, merge-by-name and a dry-run (for example ZaB0oo/LazerCollectionImporter,
  seen 2026-11-28). They are an optional alternative; **re-verify a tool's
  version before documenting it in user docs**.

### File formats

Both writers follow a published layout and are round-tripped by the tests; the
byte layouts are in `collection_export.py` and [collection_export.md](collection_export.md).

- **`collection.db`**: ppy/osu wiki "Legacy database file structure" and
  lazer's `LegacyCollectionImporter.readCollections` agree: int version, int
  count, then name String, int map count, md5 Strings.
- **`.osdb`**: layout taken from the reference reader and writer,
  `OsdbCollectionHandler.cs` in Piotrekol/CollectionManager (format `o!dm8`:
  version string, then a gzip stream of version, OADate, editor, collections,
  `By Piotrekol` footer). We did not byte-compare against a file saved by
  Collection Manager itself, so `.osdb` is **verified against source, not
  against a real file**; `collection.db` is the route the game itself reads.

### Our output and the versioning scheme

The wizard merges by collection name and never removes, and it reads a
**folder** holding `collection.db`. So the *name* stays exact and the *folder*
carries the version. Every export is a new, immutable folder:

```
out/collections/exports/
  v0007_2026-11-28/          # monotonic counter + date; never reused or edited
    collection.db            # stable binary: version int, count, name + md5 list
    Songs/                   # empty; the wizard rejects a folder without it
    collections.osdb         # same content, osdb format
    manifest.json            # per collection: name, filter hash, member count,
                             #   added/dropped vs the previous version
    members/<id>.txt         # one md5 per line, named by the filter id (names
                             #   may hold characters a path cannot)
  LATEST                     # text file: the newest folder name
```

- **Collection names are exact**: the saved filter's name is the in-game name,
  no prefix, no suffix, no version in it. (Two filters with the same name are
  an error at save time.)
- The wizard is pointed at one version folder, which holds *only* that
  version's `collection.db`, so there is no ambiguity about which file it
  reads. The UI prints the folder to pick and copies `LATEST` into view.
- All smart collections go into the one `collection.db` / `.osdb` of a
  version (the formats hold many), so one wizard run imports all of them.
- A folder is only written when something changed since `LATEST` (member
  diff non-empty) or on explicit request. Old folders are never deleted by
  us; pruning is the owner's.
- Both `collection.db` and `.osdb` are written from the start; the `.osdb` is
  verified against the reference source, not a real file (see above), and the
  `collection.db` is the one the wizard route uses.
- Built: `collections export <id>... | --all` ([collection_export.md](collection_export.md)).

### Import steps (shown by the UI after export)

1. Close the game.
2. First-time-setup wizard: "import content from previous version", pointed at
   the newest version folder (the UI shows its path); tick Collections only. An external importer
   that reads `collection.db` or `.osdb` is an optional alternative, with its
   own backup and dry-run; re-verify its version before documenting one.
3. Start the game; the collections appear. Merge is by name, so importing a
   newer version **adds** maps and never removes the ones that dropped out of
   the filter. The version manifest lists exactly which maps dropped so the
   owner can remove them in game by hand.

### Read side (feeding learned tags)

The owner's existing collections get into `out/collections/<name>.json` by one
of: a game-side export of the md5 list, an `.osdb`/`collection.db` read, or a
one-off read-only script run on a **copy** of the game's data file by the
owner. No Realm dependency enters the package. Never auto-run, never read the
live file.

### Refresh loop

```
library scan  ->  tags refresh (rule + learned re-score; derived scores)
              ->  collections refresh (re-evaluate every saved filter)
              ->  diff vs the last export: +added / -dropped, per collection
              ->  export (owner-triggered) -> import in game (owner, game closed)
```

- `collections refresh` is a command, not a boot sweep (same rule as
  `library scan`). The UI shows the scan age and the diff; **export is
  never self-scheduled.**
- The diff is taken against the `LATEST` export folder's manifest, so it ("12 added, 3 dropped") is exact. Dropped maps need manual removal
  in-game under merge-by-name import; the UI says which.
- A tag or library `FEATURE_VERSION` bump marks every dependent collection
  stale until refreshed.

## 4. Mod variants (NM first, DT on demand)

Everything above is NM. **First DT scope: farm tags only** (the `farm_score` and
collections built on it); rule and learned tags stay NM until asked. DT changes the *map as played*, so it needs its own
numbers, but computing them for the whole library is wasteful, and the
library is thousands of maps.

**Stage rule:** DT values are computed **lazily, only for maps that pass the
NM filter** (and are within a loose star window of the target), cached per
`(md5, mods, FEATURE_VERSION)` in a derived table `map_variant`, and never
for the whole library.

What changes under DT (rate 1.5):

| quantity | change |
|---|---|
| stars, pp, aim/speed attributes | recomputed by rosu-pp with mods (a different `Difficulty`, not a scaling) |
| AR/OD | higher (mod-adjusted; use the same mod-adjusted difficulty path the judge uses, `io/beatmap.py`) |
| length, bpm | /1.5, ×1.5 |
| pattern radius and clock | radius from the adjusted CS (unchanged by DT), but the **clock compresses**: spacing per millisecond rises, so flow/anti-flow shares (angles) are unchanged while required cursor speed and `leg_tempo` shift toward `fast` |
| `class_keys`, geometry shares | recomputed from `classes.label(objs, radius, beat_at)` with the DT clock, since `leg_tempo` is part of the class |
| learned and rule tags | not computed under DT in v1 (a learned model trained on NM features would extrapolate) |
| farm score | pp from DT stars; `acc_target` and attempts come from the player's **DT** history only, and fall back to "absent" under n < 10 DT runs, never to the NM fit |

Filter syntax: a top-level `"mods": "NM" | "DT"` (default NM). A DT collection is a separate saved filter with its own (exact) name, so NM and DT lists can differ in membership and
size, which is the point.

Relax/Autopilot stays out of every fit, as in `recommend`.

## 5. Feedback loop for learned tags

Learned tags are wrong in a known direction (unlabelled positives). The owner
fixes that without relabelling the library:

1. **Review panel** on the tag page: the top-K highest-scoring **non-members**
   (one per set), each with the 2-3 contributing features, a cover and the
   map's play-link. Owner buttons: **yes** (belongs in this tag) and skip.
   A **no** button is *later*, not v1 (below).
2. Answers append to `out/collections/<name>.review.json` (authored sidecar,
   `{md5, answer, at}`). *yes* extends the positive set; skipped maps stay
   unlabelled and may reappear.
3. **Retrain** is an explicit button: it shows the CV change (AUC and
   recall-at-top-k with the new labels) next to the old one, and only replaces
   the stored model on owner confirmation. A change that makes CV worse is
   offered but marked.
4. The yes list can be exported back as a collection (section 3), so the game
   collection grows with the tag. Closing the loop: game collection ->
   sidecar -> model -> review -> game collection.
5. Reviews are never silently applied to the owner's game collection.

Guardrails: a review sample is capped and deterministic (same model = same
list).

**Later, not v1:** a `no` that becomes a permanent labelled negative (the
model's first real negatives). Deferred by the owner; skipped maps are not
negatives until then.

## 6. Build order

Effort is for one developer, including tests and docs; "S" = ~½ day, "M" = ~1-2
days, "L" = ~3-5 days.

| # | stage | delivers | effort | depends |
|---|---|---|---|---|
| 0 | `aimslop` tag PR (in flight, item 45) | learned tag + `out/collections/*.json` + `map_tags`-style storage | - | - |
| 1 | Tag registry + rule tags | `tags.py`, `map_tags` table, `tags refresh`, 6-8 rule tags, `/tags` read-only | M | 0 (storage shape) |
| 2 | Filter language + `collections eval` CLI | JSON filter -> SQL, deterministic, tests with the library fixtures | M | 1 |
| 3 | Export (**done**) | versioned folders, `collection.db` + `.osdb` writers, manifest diff, `collections export` | M | 2 |
| 4 | Web: `/collections` list + builder + live preview + save/export | the page | L | 2, 3 |
| 5 | Learned tags generalised | `tags train <tag>` for any collection, model file, PU report, `weak` marking | M | 1, 0 |
| 6 | Review loop (yes/skip only) | review panel, `*.review.json`, retrain-with-diff | M | 5 |
| 7 | `farm_score` (pp per try) | rosu pp at target acc, profile-gain (optional API top plays), tries fit from history, gates, docs | L | 1 |
| 8 | DT variants, farm tags only | `map_variant`, lazy compute, `mods` leaf | M | 2, 7 |
| 9 | New features (snap-chain, timing monotony, required cursor speed, SV) | `FEATURE_VERSION` bump + fixtures; only if a tag shows it needs them | M each | per tag |
| 10 | Permanent-negative `no` in review | deferred by the owner | S | 6 |

Stages 1-4 give a usable product (rule-tag smart collections exported to the
game). Stage 7 is the riskiest and the one most worth the owner reading before
it starts.

## Risks

- **Farm score looks more precise than it is.** Small, survivorship-biased
  history per band. Gates, printed assumptions, percentile output.
- **Learned-tag drift.** A retrain moves every percentile; retrain and export
  are explicit and show the diff.
- **Merge-by-name import never removes**, so a shrinking filter leaves stale
  maps in the game. Show the dropped list; maybe version-stamp frozen names.
- **Third-party importers** change with lazer releases; the wizard route is the
  fallback the game itself maintains.
- **The wizard's folder check can change.** It accepts our folder today only
  because of the empty `Songs/`; `IsUsableForStableImport` is lazer's to change,
  and the export tests cannot see that. Re-read it on a lazer major release.
- **`.osdb` has no real-file check** (see section 3): trust `collection.db`
  first.
- **Reading the owner's collections** only through an export or a read-only
  copy run by the owner, never the live file.
- **Tags are taste**: "your tag", not a property of the map.

## Decisions (owner)

1. **Learned tags:** the owner names them; the name is the sidecar's `tag`
   and the collection is the one they point at. No auto naming.
2. **Import route:** the first-time-setup wizard. Exports are versioned
   folders (section 3); names inside stay exact.
3. **Collection names:** exact, no prefix.
4. **Farm effort:** pp per try, tries from the player's own history
   (section 1c), not per minute.
5. **API top plays:** allowed as an optional farm-score input.
6. **DT:** farm tags first; other tags stay NM.
7. **Review `no`:** not in v1; a permanent-negative `no` is a later stage.
8. **Formats:** both `collection.db` and `.osdb` are written from v1.

Resolved at stage 3 (2026-11-28), see section 3: the `.osdb` layout is
confirmed against Collection Manager's reader/writer source (not a real file),
and the wizard does **not** accept a folder holding only `collection.db`: it
needs a `Songs` or `Skins` directory or an `osu!.*.cfg`, so exports carry an
empty `Songs/`. Still unverified: a real wizard run over such a folder (only the
owner can do that, on a copy of their data).
