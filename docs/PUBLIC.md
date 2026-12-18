# Public read-only access

Public access is opt-in:

```toml
[access]
public = true

[[apps]]
name = "Spec Butler"
url = "https://butler.example"
description = "Search the specification archive"
public = true
```

Without `[access] public = true` the hub keeps its previous behaviour: read
pages are open and the deployment protects them at the reverse proxy.

## What a public visitor sees

- `/` — public apps, the AIS report tile and the newest published analytics.
- `/ais-report` and `/ais-report/report.md`.
- `/analytics` — the published image gallery only.
- `/analytics/public/<release>/<digest>/<file>` — one pinned public image.

An app is listed publicly only when it has `public = true`. Its health and
status URLs never appear on the public page. A public app link points straight
at the other tool, so Spec Butler keeps its own HTTP Basic protection; the hub
does not proxy it.

With public access enabled, an anonymous visitor gets a 404 for Health,
Activity, Recent changes, their JSON endpoints, job/action status, analytics
runs/status/operator artifacts and every route that changes state. An operator
session still sees the complete hub. Public mode does not add user accounts:
there is still one operator role.

## Publishing an analytics image

The operator analytics cache is mutable and contains sidecars, tables, logs,
manifests and paths. The public gallery never reads that cache. Publishing
copies one reviewed raster image (PNG, JPEG, GIF or WebP) into a separate
catalogue under `state/public/analytics/`:

```bash
3gpp-hub -c config.toml publish \
  --tool sa3-contributions \
  --run <run-id-or-imported> \
  --artifact path/from/manifest.png \
  --title "Attendance by country" \
  --description "Aggregated attendance, rounded and with small groups suppressed." \
  --id attendance-by-country

3gpp-hub -c config.toml publications
3gpp-hub -c config.toml unpublish attendance-by-country
```

`--tool` is the tool slug used in analytics URLs. `--artifact` is the exact path
listed in the run manifest. `--title` and `--description` are the only text
taken to the public page; artifact captions, `.txt` sidecars, CSV/TSV files,
parameters, argv, run ids and output paths are not published. Reusing `--id`
replaces the public revision; omitting it derives a stable id from the title.

Each revision is pinned to the SHA-256 of the copied bytes. Re-running a
recipe, refreshing imported outputs or deleting the source run cannot change
or remove the public copy. Publishing the same id again changes the public URL
and deletes the old blob; `unpublish` removes the entry and its blob. SVG is
rejected because it can carry active content.

## What is suitable for publication

The hub can verify that an artifact is a raster image and pin its bytes; it
cannot decide whether the image discloses too much. That review belongs to the
operator before publishing, especially when the source data is login-gated
meeting/participant data.

For inputs that are not public, publish only charts generated from a protected
aggregate:

- counts describe groups, not individual delegates or attributes;
- cells based on too few distinct people are suppressed or banded (a
  conservative starting point for participant-derived data is a minimum of 10,
  with rounded counts or bands such as `<10`, `10-24`, `25-49`);
- small complements and overlapping breakdowns are checked so subtraction
  between published charts cannot recover a small cell;
- repeated meetings do not expose individual joins/leaves through changes in
  an exact total; use coarser periods or bands;
- names, affiliations, delegate ids and roles tied to a person are not used as
  labels.

The displayed values still count as published values: bar height, axis ticks
and data labels can reveal the exact number even in a raster image. Review the
set of public charts together, not only the new image in isolation. Source
terms may impose conditions on aggregates even when no person can be inferred.

## Serving and caching

Dynamic HTML and JSON responses are `private, no-store` because the same URL
renders different content for an operator session. Published images have
content-addressed URLs, immutable cache headers, `nosniff` and a restrictive
content security policy. Do not serve `state/` or the analytics cache directly
from the reverse proxy.

The public landing page intentionally invokes no health probes, inventory
scans, feed queries or analytics imports. Those remain operator-page work.
