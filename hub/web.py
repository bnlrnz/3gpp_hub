"""Landing page and job control."""

from __future__ import annotations

import threading
from pathlib import Path

from flask import Flask, abort, redirect, render_template, url_for

from . import actions, analytics, auth, feed, health
from .checks import scas_divergence
from .config import Config
from .jobs import JobBusy, JobRunner


def create_app(config: Config) -> Flask:
    app = Flask(__name__)
    app.config["HUB"] = config
    auth.configure_app(app, config)
    app.register_blueprint(auth.bp)
    app.register_blueprint(health.bp)
    app.register_blueprint(feed.bp)
    app.register_blueprint(actions.bp)
    app.register_blueprint(analytics.bp)
    runner = JobRunner(config)

    @app.context_processor
    def _operator_context():
        return {
            "operator": auth.is_operator(),
            "operators_enabled": auth.operators_enabled(config),
            "csrf_token": auth.csrf_token,
        }

    def _run_async(name: str) -> None:
        previous = runner.read_status(name)
        try:
            result = runner.run(name)
        except JobBusy:
            pass  # the running job already owns the status file
        else:
            feed.record_job_results(config, [result], {name: previous})

    def _job_view(name: str, job) -> dict:
        divergence = None
        if job.type == "scas":
            divergence = scas_divergence(runner.scas_database(job), job.viewer_database)
        return {
            "name": name,
            "description": job.description,
            "schedule": job.schedule,
            "type": job.type,
            "status": runner.read_status(name),
            "divergence": divergence,
        }

    @app.get("/")
    def index():
        jobs = [_job_view(name, job) for name, job in config.jobs.items()]
        inventory = health.collect_inventory(config)
        health_summary = health.collect_health(config, probe_services=False)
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
            jobs=jobs,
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
        )

    @app.post("/jobs/<name>/run")
    @auth.operator_required
    def run_job(name: str):
        if name not in config.jobs:
            abort(404)
        auth.require_csrf()
        threading.Thread(target=_run_async, args=(name,), daemon=True).start()
        return redirect(url_for("index"))

    @app.get("/healthz")
    def healthz():
        if not Path(config.state_dir).is_dir():
            abort(503)
        return {"status": "ok"}

    return app
