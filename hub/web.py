"""Landing page and job control."""

from __future__ import annotations

import threading
from pathlib import Path

from flask import Flask, abort, redirect, render_template, request, url_for

from . import actions, aisreport, analytics, auth, feed, health, publications
from .config import Config
from .jobs import JobBusy, JobRunner


def create_app(config: Config) -> Flask:
    app = Flask(__name__)
    app.config["HUB"] = config
    actions.reconcile(config)
    auth.configure_app(app, config)
    app.register_blueprint(auth.bp)
    app.register_blueprint(health.bp)
    app.register_blueprint(feed.bp)
    app.register_blueprint(actions.bp)
    app.register_blueprint(analytics.bp)
    app.register_blueprint(aisreport.bp)
    app.register_blueprint(publications.bp)
    runner = JobRunner(config)

    @app.context_processor
    def _operator_context():
        return {
            "operator": auth.is_operator(),
            "public_view": auth.is_public_visitor(config),
            "operators_enabled": auth.operators_enabled(config),
            "csrf_token": auth.csrf_token,
        }

    @app.after_request
    def _dynamic_cache_headers(response):
        # The same URL can render the full operator view or the public view.
        # Keep shared caches from mixing them; only pinned public artifacts
        # and static files may be cached.
        if request.endpoint in ("static", "publications.artifact"):
            return response
        if response.mimetype in ("text/html", "application/json"):
            response.headers["Cache-Control"] = "private, no-store"
            response.headers.add("Vary", "Cookie")
        return response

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
        if auth.is_public_visitor(config):
            return render_template(
                "public_index.html",
                apps=[app for app in config.apps if app.public],
                views=publications.public_releases(config)[:4],
                ais_summary=aisreport.latest_summary(config),
            )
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
