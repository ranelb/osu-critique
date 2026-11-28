# Collection export

`src/osu_critique/collection_export.py`. Turns saved filters
([filters.md](filters.md)) into files lazer can import. Design and the
verification of the formats: [collections.md](collections.md) section 3.

It writes **files only**. It never opens `client.realm`, never touches the lazer
store, and is never run by a sweep: `collections export` is a command the owner
runs.

```sh
osu-critique collections export mid high        # filter ids under out/filters/
osu-critique collections export --all --dry-run # the diff against LATEST, writes nothing
osu-critique collections export mid --force     # a new version even if nothing changed
osu-critique collections export mid --date 2026-11-28 --json
```

## What one export writes

```
out/collections/exports/
  v0007_2026-11-28/
    collection.db        stable format; the file lazer's wizard reads
    Songs/               empty on purpose (the wizard rejects a folder without it)
    collections.osdb     Collection Manager o!dm8, gzip
    manifest.json
    members/<id>.txt     md5 per line, in evaluation order
  LATEST                 "v0007_2026-11-28"
```

- A version folder is built in a scratch directory, read back through the
  parsers and compared with the plan, then renamed into place. An existing
  folder name is an error; nothing is ever edited or deleted by us. `LATEST` is
  replaced atomically afterwards.
- `v<counter>` is max(existing)+1, so a same-day second export is `v0008_...`.
- **Names are exact.** A collection's name is the `name` in its filter sidecar,
  byte for byte. A sidecar with no `name` is refused (`load_collection` would
  fall back to the id; an export never names a collection for the owner), as
  are empty names, leading/trailing spaces, control characters and two filters
  with the same name. `members/<id>.txt` uses the filter id because a name may
  hold characters a path cannot.
- An export refuses a filter that selects **no maps** (stale index, wrong
  player): an empty collection would be "everything dropped".
- Only saved filter ids are accepted, not paths.
- Several ids go into one `collection.db` / `.osdb`, in the order given
  (`--all`: sorted by id).

## The diff

Each collection is matched **by name** against the `LATEST` manifest and its
`members/<id>.txt`. `added` is in the filter now and not in the last version;
`dropped` is the reverse, with the `artist - title [diff]` from the library when
the map is still known. A collection absent from the previous version is `new`
(everything added). If nothing is new, added or dropped for any collection, no
folder is written (`--force` overrides). A previous manifest that cannot be
read stops the export instead of diffing against a guess.

Lazer's import merges by name and never removes, so the **dropped list is what
the owner removes in game by hand**; the CLI prints the first ten and
`manifest.json` has all of them.

`manifest.json` (sorted keys, no timestamps): `version`, `date`, `previous`,
`collections[]` (`id`, `name`, `filter_hash` = sha256 of the canonical filter +
sort, `sort`, `n`, `members_file`, `new`, `n_added`, `n_dropped`, `added`,
`dropped`) and `files` (sha256 of every file).

## Determinism

Same index, filters, tags, blacklist and `--date` give the same bytes in every
file: members are in `filters.evaluate` order (named sort, then md5), the
`.osdb` header carries the folder's date as its OADate (not the clock), and the
gzip header has no mtime. Gzip output can differ between zlib builds, so
compare `collection.db`, `manifest.json` and `members/` across machines, not
the `.osdb`.

## Import (game closed)

1. First-time setup wizard (Settings, General, Run setup wizard), "Import from
   previous version", folder = the newest `v....` folder. Tick **Collections
   only**.
2. Start the game. Remove the manifest's dropped maps by hand.

Why the empty `Songs/`: lazer's `IsUsableForStableImport` accepts a folder only
if it has an `osu!.*.cfg`, a `Songs` or a `Skins` directory. See
[collections.md](collections.md) for what is and is not verified.

## Formats

**`collection.db`** (little-endian): int32 version (`20250107`, ignored by
lazer), int32 collection count, per collection a String name, int32 map count
and that many String md5s. A String is `0x0b`, a ULEB128 byte length, UTF-8.

**`.osdb` `o!dm8`**: a .NET `BinaryWriter` string `o!dm8` (7-bit length, UTF-8),
then one gzip stream whose payload is: version string, double OADate, editor
string (`osu-critique`), int32 collection count, per collection: name, int32
online id (`-1`), int32 map count, per map int32 map id, int32 set id, artist,
title, difficulty, md5, comment (empty), byte mode, double star rating (unknown
ids are `-1`, unknown text empty, unknown stars `0.0`), then an int32 count of
hash-only maps (`0`); finally the footer string `By Piotrekol`. Collection
Manager's reader rejects a file without that footer.
