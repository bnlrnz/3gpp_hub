# Roadmap

The hub is the control plane for the local 3GPP tools. It schedules and
triggers their work, observes their state, and surfaces changes. It does not own
the data of the individual tools.

## Audience and use

- Primary user: the owner/operator. This is a personal operations page, not a
  multi-tenant service.
- One or two additional read-only users access specs and SCAS; in the future
  they may each run their own Mirko session.
- Daily use: SCAS Browser and Spec Butler.
- Weekly: the update pipeline.
- Around meetings: SA3 / Mirko, six one-week windows per year.

Implications:

- Read pages can stay open behind the reverse proxy for now.
- Mutating actions need an operator boundary (token, basic auth, or proxy
  allow-list) before this is exposed beyond loopback.
- A full user/role model is only needed when per-user Mirko sessions arrive.
- Meeting-oriented UI should appear when a meeting window is active, not take
  over the daily SCAS/spec workflow.

## Now

- Landing page, job runner, SCAS pipeline, divergence check.
- Change mail only when a run finds new SCAS document versions or fails.
- Health and inventory view over configured apps, jobs and local archives.
- Change feed with a watchlist over specs and SCAS documents.
- Cached analytics surface for `3gpp_stats` (incl. merged country charts),
  including embedded latest charts and animations.
- Operator session with CSRF protection around every mutating route.
- Allow-listed actions of type `job`, `command` and `http`, tracked under
  `state/actions/` and audited in the change feed.
- `/api/status` manifests in Spec Butler, SCAS Browser and SA3 Document Manager.
- Tools model in the top nav (`Overview · Health · Activity · Tools ▾`):
  native hub tools (Analytics, AIS report) plus linked external apps, with one
  consistent Tools grid on Overview.
- Live operations/health polling, Overview status strip and optional
  `[[meetings]]` windows with an active-meeting banner.
- Global read-only cross-tool search (`/search`), fanning out to configured
  tools with per-provider errors.
- Filtered change feed with date ranges, pagination, CSV/JSON export and a
  CSRF/operator-guarded refresh; deterministic 24-hour local timestamps and
  accessibility basics (skip link, `aria-current`, `scope="col"`).

## Next

- Use `/api/status` capabilities for action discovery and richer inventory,
  keeping the current config/file probes as fallback.
- Add real action entries for Spec Butler fetch/catalog refresh and the SCAS
  pipeline once paths are fixed for the deployment.
- **Meeting mode**: build on the config-driven active-meeting banner to surface
  the meeting index, TDocs, notifications and Mirko links when a meeting is
  active; keep it collapsed outside meeting weeks.
- Watchlist notification routing beyond SMTP (webhook/Matrix/ntfy).
- Analytics presets and scheduled refreshes through the action runner.

## Future: Mirko multi-session orchestration

Mirko is currently local-first and single-user: one meeting folder is one
complete, portable state. The intended direction is for the hub to manage
several Mirko sessions, one per user and/or meeting:

- Register meeting folders (the portable Mirko state directories) in hub config.
- Create a session for a new meeting by pointing at or copying a meeting folder
  skeleton; later start, stop and health-check a Mirko server per folder.
- Present the union of sessions in the hub: which meeting, whose session, sync
  status, notifications and conflicts.
- Keep isolation: the hub never merges Mirko databases or copies one user's
  observations into another's folder.
- Use a stable namespace in URLs, for example `/mirko/<session>/...`, and keep
  credentials in the session's own `meeting.json`.
- Reuse the action/audit layer for lifecycle operations.

This is deliberately not part of the current change-feed scope. The feed and
health modules should therefore keep their event/source model open enough to
add a `mirko` source later without reshaping the core.
