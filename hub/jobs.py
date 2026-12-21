"""Job definitions, execution and persisted run status."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .checks import scas_divergence, sqlite_doc_ids
from .config import Config, Job
from .proc import describe_exit, kill_process_group

TAIL = 8000


class JobBusy(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JobRunner:
    def __init__(self, config: Config):
        self.config = config
        self.jobs_dir = config.state_dir / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)

    # -- status ---------------------------------------------------------
    def status_path(self, name: str) -> Path:
        return self.jobs_dir / f"{name}.json"

    def read_status(self, name: str) -> dict | None:
        try:
            return json.loads(self.status_path(name).read_text())
        except (OSError, ValueError):
            return None

    def _write_status(self, name: str, status: dict) -> None:
        path = self.status_path(name)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(status, indent=2))
        os.replace(tmp, path)

    # -- execution ------------------------------------------------------
    def run(self, name: str) -> dict:
        if name not in self.config.jobs:
            raise KeyError(name)
        job = self.config.jobs[name]

        lock_path = self.jobs_dir / f"{name}.lock"
        lock = open(lock_path, "w")
        try:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise JobBusy(f"job {name} is already running") from error

            status = {
                "name": name,
                "status": "running",
                "started": _now(),
                "finished": None,
                "duration_s": None,
                "output": "",
                "error": None,
                "divergence": None,
            }
            self._write_status(name, status)
            started = time.monotonic()
            previous_docs = (
                sqlite_doc_ids(self.scas_database(job)) if job.type == "scas" else None
            )

            try:
                if job.type == "scas":
                    output = self._run_scas(job)
                else:
                    output = self._run_command(job)
            except Exception as error:  # recorded, not swallowed
                status.update(
                    status="failed",
                    finished=_now(),
                    duration_s=round(time.monotonic() - started, 1),
                    error=str(error),
                )
            else:
                status.update(
                    status="ok",
                    finished=_now(),
                    duration_s=round(time.monotonic() - started, 1),
                    output=output,
                )
                if job.type == "scas":
                    current_docs = sqlite_doc_ids(self.scas_database(job)) or set()
                    status["new_documents"] = (
                        sorted(current_docs - previous_docs)
                        if previous_docs is not None
                        else []
                    )
                    status["divergence"] = scas_divergence(
                        self.scas_database(job), job.viewer_database
                    )

            self._write_status(name, status)
            return status
        finally:
            lock.close()

    def scas_database(self, job: Job) -> Path:
        return self.config.state_dir / "scas" / "scas.db"

    @staticmethod
    def _tail(stdout: str | bytes | None, stderr: str | bytes | None) -> str:
        def text(value: str | bytes | None) -> str:
            if value is None:
                return ""
            if isinstance(value, bytes):
                return value.decode("utf-8", errors="replace")
            return value
        return (text(stdout) + text(stderr))[-TAIL:]

    def _exec(self, argv: list[str], cwd: Path | None, timeout: int,
              env: dict[str, str] | None = None, label: str | None = None) -> str:
        label = label or Path(argv[0]).name
        merged = {**os.environ, **(env or {})}
        process = subprocess.Popen(
            argv,
            cwd=str(cwd) if cwd else None,
            env=merged,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_process_group(process)
            stdout, stderr = process.communicate()
            combined = self._tail(stdout, stderr)
            message = f"{label} timed out after {timeout}s"
            if combined:
                message += f":\n{combined}"
            raise RuntimeError(message)
        combined = self._tail(stdout, stderr)
        if process.returncode != 0:
            raise RuntimeError(
                f"{describe_exit(label, process.returncode, timeout=timeout)}:\n{combined}"
            )
        return combined

    def _run_command(self, job: Job) -> str:
        cwd = Path(job.cwd).expanduser().resolve() if job.cwd else None
        return self._exec(job.command, cwd, job.timeout, job.env)

    def _run_scas(self, job: Job) -> str:
        workdir = self.config.state_dir / "scas"
        workdir.mkdir(parents=True, exist_ok=True)
        database = self.scas_database(job)
        backup = workdir / "scas.db.bak"

        if database.exists():
            shutil.copy2(database, backup)

        try:
            downloader = Path(job.downloader).expanduser().resolve()
            processor = Path(job.processor).expanduser().resolve()
            self._exec(
                [sys.executable, str(downloader), "-l", job.scas_list,
                 "--latest", "-o", str(workdir)],
                cwd=downloader.parent,
                timeout=job.timeout,
                label=downloader.name,
            )
            self._exec(
                [sys.executable, str(processor), "-f", str(workdir)],
                cwd=workdir,
                timeout=job.timeout,
                env={"SCAS_PROCESSOR_LOG": str(workdir / "update.log")},
                label=processor.name,
            )
            if job.etsi_ingest:
                etsi_ingest = Path(job.etsi_ingest).expanduser().resolve()
                etsi_python = job.etsi_python or sys.executable
                self._exec(
                    [
                        etsi_python,
                        str(etsi_ingest),
                        "--db",
                        str(database),
                        "--cache-dir",
                        str(workdir / "etsi"),
                    ],
                    cwd=workdir,
                    timeout=job.timeout,
                    env={"SCAS_PROCESSOR_LOG": str(workdir / "update.log")},
                    label=etsi_ingest.name,
                )
            self._validate_scas(database)

            # text_extr writes here through SCAS_PROCESSOR_LOG. Only fall back
            # to the processor directory (a writable checkout) when it did not.
            processor_log = workdir / "update.log"
            if not processor_log.exists():
                fallback = processor.parent / "update.log"
                if fallback.exists():
                    shutil.copy2(fallback, processor_log)
        except Exception:
            if backup.exists():
                shutil.copy2(backup, database)
            elif database.exists():
                database.unlink()
            raise

        return f"SCAS database rebuilt at {database}"

    @staticmethod
    def _validate_scas(database: Path) -> None:
        if not database.is_file():
            raise RuntimeError(f"database was not created: {database}")
        con = sqlite3.connect(database)
        try:
            tables = {row[0] for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
            missing = {"doc", "test", "test_to_doc"} - tables
            if missing:
                raise RuntimeError(
                    f"database is missing tables: {', '.join(sorted(missing))}"
                )
            if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("database integrity check failed")
        finally:
            con.close()
