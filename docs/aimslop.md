# The aimslop tag

An optional, local, per-player taste tag: "this map looks like the maps I put in my
*aimslop* collection". The repository ships **code only**. There is no collection, no
model and no default; **without a model nothing about aimslop appears anywhere** (no
badge, no chip, no filter, no JSON key).

## Workflow

1. **Export a collection** to a sidecar (read-only, owner-run):
   - stable: `python scripts/export_collection.py --stable ~/osu/collection.db --name NAME`
   - lazer: `python scripts/export_collection.py --lazer --name NAME`. It copies
     `client.realm` to a temp dir and reads the copy with `scripts/realm_collections/`
     (a small .NET 8+ program using Realm 20.1 in dynamic, read-only mode; needs the
     `dotnet` SDK). The live lazer store is never opened for writing.
   Output: `out/collections/NAME.json`, `{"name": ..., "md5s": [...]}`. `out/` is
   gitignored; do not commit the file.
2. **Scan the library** at `FEATURE_VERSION` 4: `osu-critique library scan --rebuild`.
3. **Train**: `osu-critique aimslop train NAME` writes `out/aimslop_model.json`.
   `aimslop status` shows the model and its heaviest weights; `aimslop top NAME`
   lists the highest-scoring maps that are not in the collection.
4. Use it: recommender cards get a badge; `recommend --only-tag aimslop` /
   `--exclude-tag aimslop`, or the chips on the dashboard.

## The model

A ridge logistic regression (numpy only) on about 20 library features (spacing and
flow shares, length, aim/speed ratio, rosu stars, and the slop block), standardised.
The collection is *positive-unlabelled*: maps you never added are not known negatives,
so scores are a ranking, not a probability. The tag is a percentile rank inside the
standard-mode library; maps at or above the 80th percentile are tagged. The `why` line
quotes the three features pushing the score up most.

`train` reports **grouped cross-validation** (5 folds, grouped by beatmap set so
sibling difficulties never straddle a split): AUC, average precision and recall at the top
20 %. Read those against the PU caveat: unlabelled positives count as misses, so they
understate the real quality.

The model stores the `feature_version` it was fit on and is ignored when it no longer
matches, so a rescan after a version bump needs a retrain. It is derived and
disposable: delete it and the tag disappears.

## Limits

It tags map material, not taste in general; it needs at least 30 collection maps
present in the scanned library; it does not change which maps are picked, only
labels and filters them.
