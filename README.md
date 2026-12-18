# 3GPP Hub

A small control plane and landing page for the local 3GPP tools. It does not
replace them: each tool keeps its own code, data and UI. The hub links to them,
runs scheduled updates by calling their existing CLIs, and reports when data
between related tools has diverged.

Two jobs exist today:

| Type | What it does |
|---|---|
| `command` | Runs one argv with an optional cwd and extra environment. |
| `scas` | Downloads changed SCAS documents, rebuilds the SCAS database, validates it, and restores the previous database on failure. |

## Layout

```
hub/config.py        TOML config loading
hub/jobs.py          job runner, SCAS pipeline, status files
hub/checks.py        canonical vs viewer divergence
hub/daily.py         daily jobs + change events + mail
hub/notify.py        SMTP change mail
hub/feed.py          change feed and watchlist
hub/health.py        service health and local inventory
hub/actions.py       allow-listed actions and audit
hub/auth.py          operator session and CSRF
hub/aisreport.py     AIS/NESAS report page (state/reports/latest.json)
hub/analytics.py     cached statistics runs
hub/analytics_spec.py parameter schemas for the statistics CLIs
hub/publications.py  reviewed public analytics catalogue and file serving
hub/web.py           landing page, feature pages and run buttons
hub/templates/       server-rendered pages
hub/static/          shared dark theme, analytics controls and app logos
                       (`logos/<app>.svg` plus `-180.png`/`-32.png`/`.ico`
                       favicon variants; set `icon` per [[apps]] entry)
docs/                roadmap, analytics cache and public-access notes
deploy/              systemd units, timer, nginx snippet
state/               runtime state (git-ignored)
```

State is deliberately plain: one JSON status file per job under
`state/jobs/`, plus the canonical SCAS database under `state/scas/`. There is
no database for the hub itself yet; add one only when shared meeting/org data
needs it.

## Setup

```bash
cp config.example.toml config.toml
# edit paths, apps, mail
python3 -m venv .venv
.venv/bin/pip install -e .
```

With Nix: `nix-shell`.

## Run

```bash
python -m hub -c config.toml serve      # landing page on 127.0.0.1:8090
python -m hub -c config.toml run scas_update
python -m hub -c config.toml daily      # all schedule="daily" jobs + digest
python -m hub -c config.toml status
```

The landing page lists every configured app first, then shows at-a-glance
inventory stats, the unified operations list (jobs and actions de-duplicated
into one row each, with the last result and a **Run** button), the latest
analytics views, and a recent-changes snippet. Daily jobs are normally driven by
`deploy/systemd/3gpp-hub-daily.timer`. A daily run always writes
`state/daily.json`, but only sends mail when a job found new document versions or
failed. Unchanged runs stay silent.

Feature pages:

- `/health` — service HTTP checks, `/api/status` manifest summaries, job
  freshness, and inventory counts for the spec archive, catalog and SCAS
  database/zips.
- `/actions` (Activity) — unified operations list (one row per job plus
  standalone actions, each with a tracked run status) above the change feed:
  SCAS documents, spec PDFs, catalog updates and job/action transitions, with
  a watchlist for notification filtering. `/changes` remains as a legacy
  deep link to the feed alone.
- `/analytics` — cached, parameterised chart/animation/data runs from
  `3gpp_stats` (incl. the merged attendance/country charts). There is a
  single statistics tool, so no tool selection is shown: the “Everything”
  recipe (`stats.py all`) renders static charts, timeline GIFs and country
  charts in one call, and a dedicated “Country & attendance charts” recipe
  (`stats.py countries`) renders only the country charts, optionally
  restricted with `--start`/`--end` dates. The gallery filters are semantic
  categories (static/timelines/tables/topics), and “Download visible”
  bundles the currently shown views (with `.txt` sidecars) into a
  timestamped zip. See `docs/ANALYTICS.md`.
- `/ais-report` — the latest AIS/NESAS report: the refinement table
  (from `state/reports/latest.json`, with SCAS Browser links) followed by the
  full `state/reports/latest.md` rendered as HTML, plus a download of that
  Markdown as `ais-n2-report.md` (`/ais-report/report.md`); see “AIS report”
  below.

## SCAS updates

The `scas` job keeps its own canonical database in `state/scas/`:

1. Download the latest edition of every document in `scas_list` into
   `state/scas/` (existing files are skipped by the downloader).
2. Run `zip2database.py -f state/scas/` with `state/scas/` as cwd, so the
   processor writes `state/scas/scas.db`.
3. If `etsi_ingest` is configured, run `etsi_ingest.py --db
   state/scas/scas.db --cache-dir state/scas/etsi` with `etsi_python` (a
   pymupdf-capable interpreter) to append the ETSI NFV-SEC 028-031 PDFs;
   downloaded PDFs are cached under `state/scas/etsi/`.
4. Validate the required tables and `PRAGMA integrity_check`.
5. Restore `scas.db.bak` if anything fails.

The SCAS Browser still reads `scas.db` next to itself. To serve the canonical
copy, one interface-only change is needed there: read the database and
`update.log` paths from `scas_browser.ini` (falling back to the current
defaults). Until then, set `viewer_database` to the browser's copy and the
landing page will flag the divergence.

## AIS report

The manual `ais_report` command job (see the commented-out `[jobs.ais_report]`
and `[actions.ais_report]` in `config.example.toml`; no schedule, regenerated
only 2–3×/year) runs the doc processor's `ais_report_update.py` with a
pymupdf-capable python (the processor's nix wrapper / `nix develop` python).
The wrapper downloads AIS N2 into `state/ais/` (always) and the Verzeichnisse
PDF (only when missing — it is the review cycle's "old approved" snapshot;
`--refresh-verzeichnisse` rolls it over), ingests AIS into
`state/scas/scas.db`, and writes `state/reports/latest.md` plus a
`latest.json` sidecar. The read-only `/ais-report` page renders that JSON.
In NixOS, set `services."3gpp-hub".aisReport.enable` with `script` (path to
`ais_report_update.py`) and `python` (pymupdf-capable interpreter) to generate
this job and its Run-button action instead of hand-writing the argv.
The page shows the JSON refinements as a table with SCAS Browser
compare/test links, followed by the full Markdown rendered as HTML (which
carries the spec details); `/ais-report/report.md` downloads that Markdown
as `ais-n2-report.md`. The landing page shows a tile with the generation
time and refinement verdict counts. With no `latest.json` the page explains
how to run the job instead of failing; with JSON but no `latest.md` it
shows the refinement table only, without the rendered report or download.

## Mail and watchlist

Configure `[notify]` with an SMTP relay. Mail is sent only when a daily run finds
new document versions (the SCAS database gained doc IDs), a spec PDF changed, or
a job failed, so a quiet day produces no mail. `[watchlist]` narrows document
mail to selected spec numbers or SCAS documents; job failures always notify. The
change feed itself always shows every event. Disabled by default.

## Actions and operator access

Without public access, read pages stay open behind the reverse proxy. Mutating
routes — the job **Run** buttons and every entry under `[actions.*]` — require
an operator session. Set `HUB_OPERATOR_TOKEN` or `auth.operator_token_file`;
the token is compared in constant time and never written to logs.
`auth.cookie_secure = true` when served over TLS.

`[access] public = true` exposes a reduced read-only view to anonymous
visitors. They see only apps marked `public = true`, the AIS report and images
explicitly published to the public analytics catalogue. Health, Activity,
Recent changes, inventory, run status, sidecars and tables return 404 or require
the operator login. Public analytics are copied out of the mutable cache, pinned
by SHA-256 and never regenerate automatically. Publish and remove them with
`3gpp-hub publish` / `unpublish`; see `docs/PUBLIC.md` for the workflow and the
aggregate review rules for charts derived from non-public data.

Actions are allow-listed in config with `type = "job"` (run an existing job),
`"command"` (one argv, no shell) or `"http"` (call a REST endpoint). Each run is
tracked under `state/actions/` and emits `action.started`, `action.ok` and
`action.failed` events to the change feed. There is no generic shell endpoint.

## Future work

`docs/ROADMAP.md` tracks the next pieces, including the plan for the hub to
orchestrate multiple local-first Mirko meeting sessions.

## Deliberate non-goals

- No modification of the other projects' internal logic.
- No shared database across projects; the hub keeps its own feed database, but
  divergence is reported, not reconciled.
- No git submodules or vendoring. Paths in `config.toml` are the integration.
- No multi-user accounts; a single operator token guards mutations and the
  full view. Public access is a separate read-only projection, not a third
  account type.

## Nix

The flake provides the package, a development shell, tests and a NixOS module:

```bash
nix build .#default
./result/bin/3gpp-hub -c config.toml serve
nix develop
nix flake check
```

```nix
{
  inputs.3gpp-hub.url = "github:bnlrnz/3gpp_hub";

  modules = [
    ../../modules/services/3gpp_hub.nix   # or import the module directly
    ({ ... }: {
      services."3gpp-hub" = {
        enable = true;
        port = 8091;
        apps = [
          { name = "Spec Butler"; url = "https://butler.b3lo.de"; healthUrl = "https://butler.b3lo.de/healthz"; statusUrl = "https://butler.b3lo.de/api/status"; }
          { name = "SCAS Browser"; url = "https://scas.b3lo.de"; healthUrl = "https://scas.b3lo.de/healthz"; statusUrl = "https://scas.b3lo.de/api/status"; }
        ];
        jobs.scas_update = {
          type = "scas";
          schedule = "daily";
          downloader = "/opt/3gpp_spec_downloader/spec_downloader.py";
          scas_list = "/opt/3gpp_spec_downloader/scas_list.txt";
          processor = "/opt/scas_doc_processor/zip2database.py";
        };
        actions.scas_update = {
          type = "job";
          job = "scas_update";
          confirm = true;
        };
      };
    })
  ];
}
```

For analytics, pair the hub module with the `3gpp_stats` flake's NixOS
module (`services.3gpp-stats`), which owns the tool's writable data plane
(spreadsheets, portal cache, country DB) and can refresh the portal
snapshots on a timer using sops-provided credential files. The hub tool
then refers to the stats flake packages instead of a checkout path:

```nix
{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    "3gpp-hub".url = "github:bnlrnz/3gpp_hub";
    "3gpp-stats".url = "github:bnlrnz/3gpp_stats";
  };

  outputs = { nixpkgs, ... }@inputs: {
    nixosConfigurations.host = nixpkgs.lib.nixosSystem {
      specialArgs = { inherit inputs; };
      modules = [
        inputs.3gpp-hub.nixosModules.default
        inputs.3gpp-stats.nixosModules.default
        ({ config, inputs, pkgs, ... }: {
          services."3gpp-stats" = {
            enable = true;
            # Share the hub user so generation can rebuild the country DB.
            user = "3gpp-hub";
            group = "3gpp-hub";
            createUser = false;
            createGroup = false;
            dataDir = "/var/lib/3gpp-stats";
            portal = {
              usernameFile = config.sops.secrets.gppstats-username.path;
              passwordFile = config.sops.secrets.gppstats-password.path;
            };
            fetch.enable = true;
          };
          services."3gpp-hub" = {
            enable = true;
            analytics = {
              enable = true;
              tools = [{
                name = "SA3 contributions";
                kind = "sa3_stats";
                statsPackage = inputs.3gpp-stats.packages.${pkgs.stdenv.hostPlatform.system}.stats;
                pythonPackage = inputs.3gpp-stats.packages.${pkgs.stdenv.hostPlatform.system}.default;
                dataDir = "/var/lib/3gpp-stats";
                timeout = 1800;
              }];
            };
          };
        })
      ];
    };
  };
}
```

Seed the meeting spreadsheets (`TDoc_List_Meeting_*.xlsx`) into the stats
`dataDir` once — neither module fetches them; the stats fetch timer only
refreshes the portal participants/meetings snapshots and rebuilds the
country DB. Generation (`stats.py plot|animate|all|countries`) never
fetches portal data.

The module generates `config.toml` from Nix options, creates the system user
and state directory, and installs the service plus the daily timer. Secrets stay
out of the store: use `environmentFile` for `HUB_SMTP_PASSWORD` and
`HUB_OPERATOR_TOKEN` (or point `auth.operatorTokenFile` at a secret path).

## Tests

```bash
pytest
```
