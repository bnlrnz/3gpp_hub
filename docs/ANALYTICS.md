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
kind = "sa3_stats"           # 3gpp_stats
repo = "/opt/3gpp_stats"
data_dir = "/opt/3gpp_stats"
output_dir = "/opt/3gpp_stats"   # optional: import existing charts at startup
python = "/opt/3gpp_stats/.venv/bin/python"
timeout = 900

[[analytics.tools]]
name = "3GPP participation"
kind = "gpp_stats"           # 3gpp_stats_countries
repo = "/opt/3gpp_stats_countries"
database = "/opt/3gpp_stats_countries/db/3gpp.sqlite"
raw = "/opt/3gpp_stats_countries/cache"
output_dir = "/opt/3gpp_stats_countries/out"
python = "/opt/3gpp_stats_countries/.venv/bin/python"
timeout = 900
```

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

`run-id` is a UTC timestamp plus a short parameter hash, for example
`20261210T153012Z-4f2a91cd`. Manifests make the cache rebuildable and
inspectable without the hub database.

Artifact kinds are inferred from the extension:

| Kind | Extensions | Presentation |
|---|---|---|
| image | png, jpg, jpeg, gif, svg, webp | inline thumbnail / preview |
| table | csv, tsv | parsed table preview plus download |
| text | txt, log, md | preformatted preview |
| graph | gexf | download link |
| other | everything else | download link |

Runs are capped per tool by `max_runs` (oldest removed first). Imported files
are refreshed from `output_dir` periodically and only the newest recognised
artifacts (images, tables, text, GEXF) are copied, so the hub shows the latest
charts even when they were produced by a CLI run outside the hub.

## Recipes

Recipes are server-side parameter schemas (one per supported CLI subcommand),
not free-form shell. The UI renders a control per parameter (select, slider,
checkbox, text, meeting selector) and builds an argv from validated values.

`sa3_stats` exposes `plot`, `animate`, `single` and `all`. `gpp_stats` exposes
`report pies`, `report series`, `report animate`, `report timeline`,
`report table`, `graph build` and `graph report`. Data-changing commands
(`fetch`, `ingest`, `resolve`) are intentionally excluded.

## Serving

- Artifacts are served only from the resolved cache directory; no path may
  escape it.
- Generation runs in a background thread with a per-tool lock, a timeout, and
  the same "no shell" rule as jobs.
- The page polls `/analytics/status/<tool>/<run>` and then reloads the gallery.
- The landing page shows the newest image/animation tiles.
