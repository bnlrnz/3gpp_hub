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
hub/daily.py         daily jobs + change mail
hub/notify.py        SMTP change mail
hub/web.py           landing page and run buttons
hub/templates/       server-rendered page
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

The landing page lists every configured app, the last result of every job, and
a **Run** button. Daily jobs are normally driven by
`deploy/systemd/3gpp-hub-daily.timer`. A daily run always writes
`state/daily.json`, but only sends mail when a job found new document versions or
failed. Unchanged runs stay silent.

## SCAS updates

The `scas` job keeps its own canonical database in `state/scas/`:

1. Download the latest edition of every document in `scas_list` into
   `state/scas/` (existing files are skipped by the downloader).
2. Run `zip2database.py -f state/scas/` with `state/scas/` as cwd, so the
   processor writes `state/scas/scas.db`.
3. Validate the required tables and `PRAGMA integrity_check`.
4. Restore `scas.db.bak` if anything fails.

The SCAS Browser still reads `scas.db` next to itself. To serve the canonical
copy, one interface-only change is needed there: read the database and
`update.log` paths from `scas_browser.ini` (falling back to the current
defaults). Until then, set `viewer_database` to the browser's copy and the
landing page will flag the divergence.

## Mail

Configure `[notify]` with an SMTP relay. Mail is sent only when a daily run finds
new document versions (the SCAS database gained doc IDs) or a job failed, so a
quiet day produces no mail. Disabled by default.

## Deliberate non-goals

- No modification of the other projects' internal logic.
- No shared database across projects; divergence is reported, not reconciled.
- No git submodules or vendoring. Paths in `config.toml` are the integration.
- No multi-user auth; bind to loopback and put it behind the reverse proxy.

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
      services.3gpp-hub = {
        enable = true;
        port = 8091;
        apps = [
          { name = "Spec Butler"; url = "https://butler.b3lo.de"; }
          { name = "SCAS Browser"; url = "https://scas.b3lo.de"; }
        ];
        jobs.scas_update = {
          type = "scas";
          schedule = "daily";
          downloader = "/opt/3gpp_spec_downloader/spec_downloader.py";
          scas_list = "/opt/3gpp_spec_downloader/scas_list.txt";
          processor = "/opt/scas_doc_processor/zip2database.py";
        };
      };
    })
  ];
}
```

The module generates `config.toml` from Nix options, creates the system user
and state directory, and installs the service plus the daily timer. SMTP
credentials stay out of the store: set `notify.username` and point
`environmentFile` at a file containing `HUB_SMTP_PASSWORD=...`.

## Tests

```bash
pytest
```
