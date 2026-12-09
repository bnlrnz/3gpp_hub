"""Configuration loading for the 3GPP hub."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class App:
    name: str
    url: str
    description: str = ""


@dataclass
class Job:
    name: str
    description: str = ""
    type: str = "command"  # "command" or "scas"
    schedule: str = "manual"  # "manual" or "daily"
    command: list[str] = field(default_factory=list)
    cwd: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    timeout: int = 3600
    # type = "scas"
    downloader: str | None = None
    scas_list: str | None = None
    processor: str | None = None
    viewer_database: str | None = None


@dataclass
class Notify:
    enabled: bool = False
    host: str = "localhost"
    port: int = 25
    starttls: bool = False
    ssl: bool = False
    username: str = ""
    password_file: str = ""
    sender: str = "3gpp-hub@localhost"
    recipients: list[str] = field(default_factory=list)
    subject_prefix: str = "[3GPP Hub]"


@dataclass
class Config:
    server_host: str
    server_port: int
    state_dir: Path
    apps: list[App]
    jobs: dict[str, Job]
    notify: Notify


def _resolve(base: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (base / path).resolve()


def load(path: str | Path) -> Config:
    config_path = Path(path).resolve()
    data = tomllib.loads(config_path.read_text())
    base = config_path.parent

    server = data.get("server", {})
    state = data.get("state", {})

    jobs: dict[str, Job] = {}
    for name, raw in data.get("jobs", {}).items():
        job = Job(name=name, **raw)
        if job.type == "command" and not job.command:
            raise ValueError(f"job {name!r}: command job needs a non-empty command")
        if job.type == "scas" and not (job.downloader and job.scas_list and job.processor):
            raise ValueError(f"job {name!r}: scas job needs downloader, scas_list and processor")
        jobs[name] = job

    notify_raw = data.get("notify", {})
    notify = Notify(**notify_raw)

    return Config(
        server_host=server.get("host", "127.0.0.1"),
        server_port=int(server.get("port", 8090)),
        state_dir=_resolve(base, state.get("dir", "./state")),
        apps=[App(**app) for app in data.get("apps", [])],
        jobs=jobs,
        notify=notify,
    )
