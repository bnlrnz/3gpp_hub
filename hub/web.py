"""Landing page and job control."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, abort, redirect, render_template, request, url_for

from . import actions, aisreport, analytics, auth, feed, health, search, timefmt
from .config import Config, active_meetings
from .jobs import JobBusy, JobRunner


def _daily_summary(jobs: list[dict]) -> dict | None:
    daily = [job for job in jobs if job.get("schedule") == "daily"]
    if not daily:
        return None
    with_finished = [job for job in daily if job.get("finished")]
    if not with_finished:
        job = daily[0]
        return {
            "name": job["name"],
            "status": job.get("status") or "never run",
            "finished": None,
            "stale": any(item.get("stale") for item in daily),
        }
    floor = datetime.min.replace(tzinfo=timezone.utc)
    latest = max(
        with_finished,
        key=lambda job: timefmt.parse_timestamp(job.get("finished")) or floor,
    )
    return {
        "name": latest["name"],
        "status": latest.get("status") or "never run",
        "finished": latest.get("finished"),
        "stale": bool(latest.get("stale")),
    }


def create_app(config: Config) -> Flask:
    app = Flask(__name__)
    app.config["HUB"] = config
    app.add_template_filter(timefmt.format_timestamp, "format_time")
    app.add_template_filter(timefmt.format_age, "format_age")
    actions.reconcile(config)
    auth.configure_app(app, config)
    app.register_blueprint(auth.bp)
    app.register_blueprint(health.bp)
    app.register_blueprint(feed.bp)
    app.register_blueprint(actions.bp)
    app.register_blueprint(analytics.bp)
    app.register_blueprint(aisreport.bp)
    app.register_blueprint(search.bp)
    runner = JobRunner(config)

    @app.context_processor
    def _operator_context():
        return {
            "operator": auth.is_operator(),
            "operators_enabled": auth.operators_enabled(config),
            "csrf_token": auth.csrf_token,
            "linked_apps": config.apps,
        }

    def _run_async(name: str) -> None:
        previous = runner.read_status(name)
        try:
            result = runner.run(name)
        except JobBusy:
            pass  # the running job already owns the status file
        else:
            feed.record_job_results(config, [result], {name: previous})

    @app.get("/")
    def index():
        inventory = health.collect_inventory(config)
        health_summary = health.collect_health(config, probe_services=True)
        services = health_summary["services"]
        service_counts = {
            "ok": sum(1 for service in services if service.get("ok") is True),
            "failed": sum(1 for service in services if service.get("ok") is False),
            "no_url": sum(1 for service in services if service.get("ok") is None),
        }
        warnings = health_summary["warnings"] + inventory["warnings"]
        changes = feed.recent_events(config, limit=6)
        watched_keys = {
            event["key"] for event in changes
            if feed.matches_watchlist(config, event)
        }
        watched = len(watched_keys)
        analytics_enabled = bool(
            config.analytics.enabled and config.analytics.tools
        )
        if analytics_enabled:
            analytics.maybe_import(config)
        views = analytics.latest_views(config, limit=4) if analytics_enabled else []
        return render_template(
            "index.html",
            apps=config.apps,
            services=services,
            service_counts=service_counts,
            warnings=warnings,
            daily_summary=_daily_summary(health_summary["jobs"]),
            meetings=active_meetings(config),
            operations=actions.collect_operations(config),
            state_dir=config.state_dir,
            inventory=inventory,
            health=health_summary,
            changes=changes,
            watched=watched,
            watched_keys=watched_keys,
            views=views,
            analytics_enabled=analytics_enabled,
            actions=list(config.actions.values()),
            action_statuses=actions.list_statuses(config),
            ais_summary=aisreport.latest_summary(config),
        )

    @app.post("/jobs/<name>/run")
    @auth.operator_required
    def run_job(name: str):
        if name not in config.jobs:
            abort(404)
        auth.require_csrf()
        threading.Thread(target=_run_async, args=(name,), daemon=True).start()
        return redirect(actions.safe_next(request.form.get("next"), url_for("index")))

    @app.get("/healthz")
    def healthz():
        if not Path(config.state_dir).is_dir():
            abort(503)
        return {"status": "ok"}

    return app
