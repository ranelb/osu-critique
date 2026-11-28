# The /collections page

`web/collections_page.py` (read side), `web/builder.py` (form <-> filter),
routes in `web/app.py`. Stage 4 of [collections.md](collections.md). No new
metric and no second evaluator: the preview is `filters.evaluate`, the export is
`collection_export.run`.

## Routes

| route | does |
|---|---|
| `GET /collections` | saved filters (`out/filters/*.json`): member count, export state (`not exported` / `changed since export` / `in vNNNN`), warnings |
| `GET /collections/new`, `GET /collections/<id>` | the builder; the preview is first, the form below. With `?f=1` the form state comes from the query, otherwise from the sidecar |
| `POST /collections/save` | writes `out/filters/<id>.json`; 303 to the saved page, 400 re-renders the form with the reason |
| `POST /collections/<id>/export` | exports; 303 to `/collections/exports/<folder>` (import steps + per-collection n / added / dropped), or `?note=unchanged` when nothing moved |
| `GET /collections/exports/<folder>` | the manifest of one export folder |

The preview refreshes through vendored htmx (`hx-get` on `change`,
`hx-select="#preview"`); without JavaScript the "update preview" button does the
same with a plain GET. No auth was added and `web.llm_remote` is untouched.

## Builder

Rows of tag tests (flagged / not flagged / percentile >= or <= / label), stat
tests (>=, <=, between, within an offset of your comfort), status checkboxes,
played, "one difficulty per set", sort. Percentiles are typed 0-100 and stored
0-1; length is typed in seconds and stored in ms. Match all / any applies to the
rows; status, played and the set dedupe stay outside an `any`.

A saved filter the form cannot reproduce exactly (nesting, `not`, `in`,
relax-only, two bounds on one tag...) is detected by a round trip and shown as
read-only JSON; saving it only renames or re-sorts, the filter is kept as it
was.

## Names and ids

The name is exactly what the user typed: never trimmed, never defaulted
(`filters.check_name`, same rules as the export). The file id comes from the
name (`filters.slug`) or from a typed "file id". Saving never overwrites another
file, and refuses a name another saved filter already has. `new`, `exports`,
`save` and `tags` are reserved (`tags.json` is the tag overrides).

## Export and the diff chain

An export of one collection carries every collection of the LATEST manifest that
still has a sidecar, so each version folder is a full snapshot and the
added / dropped diff stays against the real previous members. Export is disabled
while the form has unsaved changes. The page never writes `client.realm`.

Not built: the `collections` table mirror in the index (the sidecars are read
directly), delete from the page.
