"""Reviewed analytics artifacts exposed through the public gallery.

The operator analytics cache is mutable and contains sidecars, tables and raw
manifests.  Public files are copied out of it into a small catalogue: only
whole, reviewed raster images are accepted, metadata is supplied explicitly by
the operator, and every revision is pinned to the SHA-256 of its bytes.
Regenerating a run or refreshing imported outputs therefore cannot silently
change what the public sees.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, abort, current_app, send_file

from . import analytics

bp = Blueprint("publications", __name__)

MAX_IMAGE_BYTES = 50 * 1024 * 1024
_RELEASE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

# Deliberately raster-only.  SVG can carry script or fetch remote resources
# when opened as a top-level document on the hub's origin.
_RASTER_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}


def _root(config) -> Path:
    return Path(config.state_dir) / "public"


def _files_dir(config) -> Path:
    return _root(config) / "analytics" / "files"


def _catalog_path(config) -> Path:
    return _root(config) / "analytics" / "catalog.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextlib.contextmanager
def _locked(config):
    path = _root(config) / "analytics" / ".lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _load_catalog(config) -> list[dict]:
    try:
        data = json.loads(_catalog_path(config).read_text())
    except (OSError, ValueError):
        return []
    releases = data.get("releases") if isinstance(data, dict) else None
    if not isinstance(releases, list):
        return []
    return [entry for entry in releases if _valid_entry(entry)]


def _valid_entry(entry) -> bool:
    if not isinstance(entry, dict):
        return False
    release_id = entry.get("id")
    sha = entry.get("sha256")
    file = entry.get("file")
    if not isinstance(release_id, str) or not _RELEASE_ID.fullmatch(release_id):
        return False
    if not isinstance(sha, str) or not _SHA256.fullmatch(sha):
        return False
    if not isinstance(file, str) or not file.startswith(f"{sha}."):
        return False
    return file.rsplit(".", 1)[-1] in _RASTER_TYPES


def _write_catalog(config, releases: list[dict]) -> None:
    path = _catalog_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "releases": releases}
    fd, tmp_name = tempfile.mkstemp(prefix="catalog.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _prune_files(config, releases: list[dict]) -> None:
    directory = _files_dir(config)
    if not directory.is_dir():
        return
    referenced = {entry["file"] for entry in releases}
    for path in directory.iterdir():
        if path.is_file() and path.name not in referenced:
            with contextlib.suppress(OSError):
                path.unlink()


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:80].rstrip("-")


def _raster_type(data: bytes) -> tuple[str, str] | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif", "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


def _source(config, tool_slug: str, run_id: str, artifact_path: str):
    if not analytics._safe(tool_slug) or not analytics._safe(run_id):
        raise ValueError("invalid tool or run id")
    if run_id == "imported":
        base = analytics._imported_dir(config, tool_slug)
        run = analytics._read_manifest(base / "manifest.json")
    else:
        run = analytics.get_run(config, tool_slug, run_id)
        base = analytics._runs_dir(config, tool_slug) / run_id / "artifacts"
    if not isinstance(run, dict):
        raise ValueError("analytics run not found")
    if run.get("status") not in (None, "ok"):
        raise ValueError("only a completed analytics run can be published")
    artifact = next(
        (
            item
            for item in run.get("artifacts") or []
            if isinstance(item, dict) and item.get("path") == artifact_path
        ),
        None,
    )
    if artifact is None:
        raise ValueError("artifact path is not listed in the run manifest")
    if artifact.get("kind") != "image":
        raise ValueError("only image artifacts can be published")
    if not artifact_path or Path(artifact_path).name.lower().endswith(".svg"):
        raise ValueError("only raster images can be published")
    try:
        root = base.resolve()
        target = (base / artifact_path).resolve()
        target.relative_to(root)
    except (OSError, ValueError):
        raise ValueError("invalid artifact path") from None
    if not target.is_file():
        raise ValueError("artifact file is missing")
    return target


def publish(
    config,
    *,
    tool_slug: str,
    run_id: str,
    artifact_path: str,
    title: str,
    description: str = "",
    release_id: str | None = None,
) -> dict:
    """Copy one reviewed raster image into the public catalogue.

    ``title`` and ``description`` are the only source text made public; the
    artifact's sidecar, captions, run parameters and paths are not copied.
    """
    title = str(title or "").strip()
    description = str(description or "").strip()
    if not title:
        raise ValueError("a public title is required")
    if len(title) > 200:
        raise ValueError("public title is too long (max 200 characters)")
    if len(description) > 2000:
        raise ValueError("public description is too long (max 2000 characters)")
    release_id = (release_id or _slugify(title) or "").strip()
    if not _RELEASE_ID.fullmatch(release_id):
        raise ValueError("release id must be lowercase letters, digits and hyphens")

    source = _source(config, tool_slug, run_id, artifact_path)
    try:
        if source.stat().st_size > MAX_IMAGE_BYTES:
            raise ValueError("image is too large to publish")
        data = source.read_bytes()
    except OSError:
        raise ValueError("artifact file could not be read") from None
    kind = _raster_type(data)
    if kind is None:
        raise ValueError("artifact is not a PNG, JPEG, GIF or WebP image")
    extension, media_type = kind
    sha = hashlib.sha256(data).hexdigest()
    filename = f"{sha}.{extension}"

    with _locked(config):
        files = _files_dir(config)
        files.mkdir(parents=True, exist_ok=True)
        destination = files / filename
        if not destination.is_file():
            fd, tmp_name = tempfile.mkstemp(prefix="image.", suffix=".tmp", dir=files)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                os.replace(tmp_name, destination)
            except Exception:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name)
                raise

        releases = _load_catalog(config)
        entry = {
            "id": release_id,
            "title": title,
            "description": description,
            "file": filename,
            "sha256": sha,
            "media_type": media_type,
            "published_at": _now(),
        }
        releases = [item for item in releases if item.get("id") != release_id]
        releases.append(entry)
        releases.sort(key=lambda item: str(item.get("published_at") or ""), reverse=True)
        _write_catalog(config, releases)
        _prune_files(config, releases)
        return _present(entry)


def unpublish(config, release_id: str) -> bool:
    with _locked(config):
        releases = _load_catalog(config)
        kept = [item for item in releases if item.get("id") != release_id]
        if len(kept) == len(releases):
            return False
        _write_catalog(config, kept)
        _prune_files(config, kept)
        return True


def _present(entry: dict) -> dict:
    sha = entry["sha256"]
    extension = entry["file"].rsplit(".", 1)[-1]
    return {
        **entry,
        "digest": sha[:16],
        "filename": f"{sha[:16]}.{extension}",
    }


def public_releases(config) -> list[dict]:
    """Catalogue entries whose pinned file is present, newest first."""
    files = _files_dir(config)
    result = []
    for entry in _load_catalog(config):
        if (files / entry["file"]).is_file():
            result.append(_present(entry))
    result.sort(key=lambda item: str(item.get("published_at") or ""), reverse=True)
    return result


@bp.get("/analytics/public/<release_id>/<digest>/<filename>")
def artifact(release_id: str, digest: str, filename: str):
    config = current_app.config["HUB"]
    release = next(
        (item for item in public_releases(config) if item.get("id") == release_id),
        None,
    )
    if (
        release is None
        or digest != release["digest"]
        or filename != release["filename"]
    ):
        abort(404)
    path = _files_dir(config) / release["file"]
    if not path.is_file():
        abort(404)
    response = send_file(
        path,
        mimetype=release["media_type"],
        download_name=release["filename"],
        conditional=True,
        etag=True,
        max_age=31536000,
    )
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response
