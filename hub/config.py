"""Configuration loading for the 3GPP hub."""

from __future__ import annotations

import re
import sys
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

STATIC_DIR = Path(__file__).parent / "static"

# Naive slugification maps "SA3 Document Manager" to "sa3-document-manager",
# but the shipped logo is "sa3-doc-manager.svg"; prefer the known alias.
_ICON_SLUG_ALIASES = {
    "sa3-document-manager": "sa3-doc-manager",
}


def slugify_app_name(name: str) -> str:
    """Lowercase *name* with runs of non-alphanumerics folded to ``-``."""
    return re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")


def default_app_icon(name: str, static_dir: Path | str | None = None) -> str:
    """Return ``logos/<slug>.svg`` for *name* if that file exists, else ``""``.

    The slug is the lowercased name with spaces turned into ``-``
    (e.g. "Spec Butler" -> "spec-butler", "SCAS Browser" -> "scas-browser"),
    with known aliases (see ``_ICON_SLUG_ALIASES``) tried first.
    """
    slug = slugify_app_name(name)
    if not slug:
        return ""
    base = Path(static_dir) if static_dir is not None else STATIC_DIR
    candidates = list(dict.fromkeys([_ICON_SLUG_ALIASES.get(slug, slug), slug]))
    for candidate in candidates:
        if (base / "logos" / f"{candidate}.svg").is_file():
            return f"logos/{candidate}.svg"
    return ""


def resolve_app_icon(name: str, icon: str = "") -> str:
    """Explicit *icon* wins; otherwise fall back to :func:`default_app_icon`."""
    return icon or default_app_icon(name)


@dataclass
class App:
    name: str
    url: str
    description: str = ""
    health_url: str = ""
    status_url: str = ""
    category: str = ""
    icon: str = ""  # path under hub/static/, e.g. "logos/spec-butler.svg"
    search_url: str = ""  # optional explicit search endpoint for this app

    def __post_init__(self) -> None:
        if not self.icon:
            self.icon = default_app_icon(self.name)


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
    etsi_ingest: str | None = None
    etsi_python: str | None = None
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
class Inventory:
    spec_archive: Path | None = None
    spec_catalog: Path | None = None
    spec_expected: Path | None = None
    scas_expected: Path | None = None


@dataclass
class Watchlist:
    specs: list[str] = field(default_factory=list)
    scas: list[str] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)


@dataclass
class AnalyticsTool:
    name: str
    kind: str  # "sa3_stats" (3gpp_stats, incl. the merged gpp_stats package)
    repo: Path
    python: str = sys.executable
    data_dir: Path | None = None
    output_dir: Path | None = None
    timeout: int = 900


@dataclass
class Analytics:
    enabled: bool = False
    cache_dir: Path | None = None
    max_runs: int = 100
    tools: list[AnalyticsTool] = field(default_factory=list)


@dataclass
class Auth:
    operator_token: str = ""
    operator_token_file: Path | None = None
    session_secret: str = ""
    session_secret_file: Path | None = None
    cookie_secure: bool = False


@dataclass
class Action:
    name: str
    label: str = ""
    description: str = ""
    type: str = "command"  # "job", "command" or "http"
    confirm: bool = False
    timeout: int = 3600
    # type = "job"
    job: str | None = None
    # type = "command"
    command: list[str] = field(default_factory=list)
    cwd: Path | None = None
    env: dict[str, str] = field(default_factory=dict)
    # type = "http"
    url: str = ""
    method: str = "POST"
    body: str = ""
    json_body: dict | None = None
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class Meeting:
    name: str
    start: datetime
    end: datetime
    url: str = ""
    description: str = ""
    location: str = ""


@dataclass
class Config:
    server_host: str
    server_port: int
    state_dir: Path
    apps: list[App]
    jobs: dict[str, Job]
    notify: Notify
    inventory: Inventory = field(default_factory=Inventory)
    watchlist: Watchlist = field(default_factory=Watchlist)
    analytics: Analytics = field(default_factory=Analytics)
    auth: Auth = field(default_factory=Auth)
    actions: dict[str, Action] = field(default_factory=dict)
    meetings: list[Meeting] = field(default_factory=list)


def _resolve(base: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (base / path).resolve()


def _resolve_optional(base: Path, value: str | None) -> Path | None:
    return _resolve(base, value) if value else None


def _load_inventory(base: Path, raw: dict) -> Inventory:
    return Inventory(
        spec_archive=_resolve_optional(base, raw.get("spec_archive")),
        spec_catalog=_resolve_optional(base, raw.get("spec_catalog")),
        spec_expected=_resolve_optional(base, raw.get("spec_expected")),
        scas_expected=_resolve_optional(base, raw.get("scas_expected")),
    )


def _load_watchlist(raw: dict) -> Watchlist:
    return Watchlist(
        specs=[str(item) for item in raw.get("specs", [])],
        scas=[str(item) for item in raw.get("scas", [])],
        kinds=[str(item) for item in raw.get("kinds", [])],
    )


def _load_analytics(base: Path, raw: dict, state_dir: Path) -> Analytics:
    tools: list[AnalyticsTool] = []
    names: set[str] = set()
    for item in raw.get("tools", []):
        name = item.get("name")
        kind = item.get("kind")
        repo = item.get("repo")
        if not name or not kind or not repo:
            raise ValueError("analytics tool needs name, kind and repo")
        if name in names:
            raise ValueError(f"duplicate analytics tool name {name!r}")
        names.add(name)
        if kind not in ("sa3_stats",):
            raise ValueError(f"analytics tool {name!r}: unknown kind {kind!r}")
        python = item.get("python") or sys.executable
        if "/" in python:
            python = str(_resolve(base, python))
        tools.append(
            AnalyticsTool(
                name=name,
                kind=kind,
                repo=_resolve(base, repo),
                python=python,
                data_dir=_resolve_optional(base, item.get("data_dir")),
                output_dir=_resolve_optional(base, item.get("output_dir")),
                timeout=int(item.get("timeout", 900)),
            )
        )
    cache_dir = _resolve_optional(base, raw.get("cache_dir"))
    return Analytics(
        enabled=bool(raw.get("enabled", False)),
        cache_dir=cache_dir or state_dir / "analytics",
        max_runs=int(raw.get("max_runs", 100)),
        tools=tools,
    )


def _load_auth(base: Path, raw: dict) -> Auth:
    return Auth(
        operator_token=str(raw.get("operator_token", "")),
        operator_token_file=_resolve_optional(base, raw.get("operator_token_file")),
        session_secret=str(raw.get("session_secret", "")),
        session_secret_file=_resolve_optional(base, raw.get("session_secret_file")),
        cookie_secure=bool(raw.get("cookie_secure", False)),
    )


def _parse_meeting_time(value: object, *, end: bool, field_name: str) -> datetime:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"meeting needs {field_name}")
    date_only = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", text))
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"meeting {field_name}: invalid ISO date/datetime {text!r}") from error
    if date_only:
        if end:
            stamp = stamp.replace(hour=23, minute=59, second=59, microsecond=999999)
        else:
            stamp = stamp.replace(hour=0, minute=0, second=0, microsecond=0)
    if stamp.tzinfo is None:
        # Interpret naive values in the host's local timezone.
        stamp = stamp.astimezone()
    return stamp


def _load_meetings(raw: list) -> list[Meeting]:
    meetings: list[Meeting] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("meeting entry must be a table")
        name = str(item.get("name") or "").strip()
        if not name:
            raise ValueError("meeting needs a name")
        start = _parse_meeting_time(item.get("start"), end=False, field_name="start")
        end = _parse_meeting_time(item.get("end"), end=True, field_name="end")
        if end < start:
            raise ValueError(f"meeting {name!r}: end is before start")
        meetings.append(
            Meeting(
                name=name,
                start=start,
                end=end,
                url=str(item.get("url", "")),
                description=str(item.get("description", "")),
                location=str(item.get("location", "")),
            )
        )
    return meetings


def active_meetings(config: Config, now: datetime | None = None) -> list[Meeting]:
    """Return configured meeting windows containing *now* (inclusive)."""
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return [
        meeting
        for meeting in getattr(config, "meetings", []) or []
        if meeting.start <= moment <= meeting.end
    ]


def _load_actions(base: Path, raw: dict, jobs: dict[str, Job]) -> dict[str, Action]:
    actions: dict[str, Action] = {}
    for name, item in raw.items():
        kind = item.get("type", "command")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ValueError(f"action {name!r}: name may only contain letters, digits, _ and -")
        if kind not in ("job", "command", "http"):
            raise ValueError(f"action {name!r}: unknown type {kind!r}")
        action = Action(
            name=name,
            label=str(item.get("label") or name),
            description=str(item.get("description", "")),
            type=kind,
            confirm=bool(item.get("confirm", False)),
            timeout=int(item.get("timeout", 3600)),
            job=item.get("job"),
            command=list(item.get("command", [])),
            cwd=_resolve_optional(base, item.get("cwd")),
            env={str(k): str(v) for k, v in item.get("env", {}).items()},
            url=str(item.get("url", "")),
            method=str(item.get("method", "POST")).upper(),
            body=str(item.get("body", "")),
            json_body=item.get("json"),
            headers={str(k): str(v) for k, v in item.get("headers", {}).items()},
        )
        if kind == "job":
            if not action.job or action.job not in jobs:
                raise ValueError(f"action {name!r}: job action needs a configured job")
        elif kind == "command":
            if not action.command:
                raise ValueError(f"action {name!r}: command action needs a command")
        else:
            if not action.url:
                raise ValueError(f"action {name!r}: http action needs a url")
            if action.method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                raise ValueError(f"action {name!r}: unsupported HTTP method {action.method!r}")
            if action.json_body is not None and not isinstance(action.json_body, dict):
                raise ValueError(f"action {name!r}: json must be a table")
        actions[name] = action
    return actions


def load(path: str | Path) -> Config:
    config_path = Path(path).resolve()
    data = tomllib.loads(config_path.read_text())
    base = config_path.parent

    server = data.get("server", {})
    state = data.get("state", {})
    state_dir = _resolve(base, state.get("dir", "./state"))

    jobs: dict[str, Job] = {}
    for name, raw in data.get("jobs", {}).items():
        job = Job(name=name, **raw)
        if job.type == "command" and not job.command:
            raise ValueError(f"job {name!r}: command job needs a non-empty command")
        if job.type == "scas" and not (job.downloader and job.scas_list and job.processor):
            raise ValueError(f"job {name!r}: scas job needs downloader, scas_list and processor")
        if job.type == "scas" and job.etsi_ingest and not job.etsi_python:
            raise ValueError(f"job {name!r}: scas job etsi_ingest needs etsi_python")
        jobs[name] = job

    notify_raw = data.get("notify", {})
    notify = Notify(**notify_raw)

    return Config(
        server_host=server.get("host", "127.0.0.1"),
        server_port=int(server.get("port", 8090)),
        state_dir=state_dir,
        apps=[App(**app) for app in data.get("apps", [])],
        jobs=jobs,
        notify=notify,
        inventory=_load_inventory(base, data.get("inventory", {})),
        watchlist=_load_watchlist(data.get("watchlist", {})),
        analytics=_load_analytics(base, data.get("analytics", {}), state_dir),
        auth=_load_auth(base, data.get("auth", {})),
        actions=_load_actions(base, data.get("actions", {}), jobs),
        meetings=_load_meetings(data.get("meetings", [])),
    )
