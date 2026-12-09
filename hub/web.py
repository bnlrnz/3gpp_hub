"""Landing page and job control."""

from __future__ import annotations

import threading
from pathlib import Path

from flask import Flask, abort, redirect, render_template, url_for

from .checks import scas_divergence
from .config import Config
from .jobs import JobBusy, JobRunner


def create_app(config: Config) -> Flask:
    app = Flask(__name__)
    runner = JobRunner(config)

    def _run_async(name: str) -> None:
        try:
            runner.run(name)
        except JobBusy:
            pass  # the running job already owns the status file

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
        return render_template(
            "index.html",
            apps=config.apps,
            jobs=jobs,
            state_dir=config.state_dir,
        )

    @app.post("/jobs/<name>/run")
    def run_job(name: str):
        if name not in config.jobs:
            abort(404)
        threading.Thread(target=_run_async, args=(name,), daemon=True).start()
        return redirect(url_for("index"))

    @app.get("/healthz")
    def healthz():
        if not Path(config.state_dir).is_dir():
            abort(503)
        return {"status": "ok"}

    return app
