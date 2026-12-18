# Analytics cache structure

The analytics surface runs report commands from the two statistics projects and
keeps their outputs as immutable, addressable runs. It does not reimplement
their analysis.

## Configuration

```toml
[analytics]
enabled = true
cache_dir = "analytics"      # relative to the config file; default <state>/analytics
max_runs = 100

[[analytics.tools]]
name = "SA3 contributions"
kind = "sa3_stats"           # 3gpp_stats (incl. the merged gpp_stats package)
repo = "/opt/3gpp_stats"
data_dir = "/opt/3gpp_stats"
output_dir = "/opt/3gpp_stats"   # optional: import existing charts at startup
python = "/opt/3gpp_stats/.venv/bin/python"
timeout = 900
```

`3gpp_stats_countries` was merged into `3gpp_stats` (as its `gpp_stats`
package), so there is a single analytics tool kind. The attendance/country
charts are produced by the `all` recipe (unless *Skip country charts* is
set).

The stats code lives in the public `bnlrnz/3gpp_stats` repo (a flake input
in the NixOS deployment). Its login-gated portal cache, country DB and
TDoc-list spreadsheets are data-plane files that never enter git: the
deployment keeps a writable copy of the checkout, seeds those files once,
and refreshes the cache from the 3GPP portal with credentials supplied
via the `GPPSTATS_USER`/`GPPSTATS_PASSWORD` environment (sops/systemd).

## Cache layout

```
<state>/analytics/
  <tool-slug>/
    runs/
      <run-id>/
        manifest.json        # tool, recipe, params, argv, status, artifacts
        artifacts/           # the command's output, copied verbatim
    imported/
      manifest.json          # pre-existing outputs indexed from output_dir
      <files>
```

`run-id` is a short hash of recipe + params, for example `4f2a91cd` —
deliberately not timestamped: regenerating the same recipe with the
same params overwrites the previous run in place. The timestamp lives
only in the manifest metadata (`created_at`/`finished_at`). Manifests
make the cache rebuildable and inspectable without the hub database.

Artifact kinds are inferred from the extension:

| Kind | Extensions | Presentation |
|---|---|---|
| image | png, jpg, jpeg, gif, svg, webp | inline thumbnail / preview |
| table | csv, tsv | parsed table preview plus download |
| text | txt, log, md | preformatted preview |
| graph | gexf | download link |
| other | everything else | download link |

Plain-text (`.txt`) sidecars written next to an image/animation are not
listed as separate artifacts. They are paired with their image (by the
`image_file` metadata field or by file stem) and attached to it: the
image tile shows a `⤓ .txt` download link, and the preview dialog shows
the sidecar's `description` plus its generation settings (parsed from
the `# key: value` header above the `# ---` separator). Standalone
`.txt` files without a matching image remain regular artifacts.

Runs are capped per tool by `max_runs` (oldest removed first). Imported files
are refreshed from `output_dir` periodically and only the newest recognised
artifacts (images, tables, text, GEXF) are copied, so the hub shows the latest
charts even when they were produced by a CLI run outside the hub.

## Recipes

Recipes are server-side parameter schemas (one per supported CLI subcommand),
not free-form shell. The UI renders a control per parameter (select, slider,
checkbox, text, meeting selector) and builds an argv from validated values.

`sa3_stats` exposes `plot`, `animate`, `single` and `all`. `all` also renders
the attendance/country charts of the merged `gpp_stats` package (pies/roles,
country timeline and animation, graph report) unless *Skip country charts*
is set. Data-changing commands are intentionally excluded.

## Serving

- Artifacts are served only from the resolved cache directory; no path may
  escape it.
- Generation runs in a background thread with a per-tool lock, a timeout, and
  the same "no shell" rule as jobs.
- The page polls `/analytics/status/<tool>/<run>` and then reloads the gallery.
- The landing page shows the newest image/animation tiles.
- With `[access] public = true`, anonymous visitors get a separate gallery fed
  only by the reviewed public catalogue, never by the cache above. Publishing
  copies one raster image and explicitly supplied title/description into
  `<state>/public/analytics/`; sidecars, tables, manifests and old revisions
  are not exposed. See `docs/PUBLIC.md`.

## Public catalogue

```
<state>/public/analytics/
  catalog.json                 # id, title, description, sha256, file, published_at
  files/<sha256>.<png|jpg|gif|webp>
```

Publishing is explicit (`3gpp-hub publish`), pinned by hash, and independent of
run cleanup or regeneration. `unpublish` removes both the catalogue entry and
the unreferenced file. Reusing a release id creates a new content-addressed URL.
