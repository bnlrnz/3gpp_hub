"""Single-operator session and CSRF protection for mutating routes."""

from __future__ import annotations

import hmac
import os
import secrets
from datetime import timedelta
from functools import wraps
from pathlib import Path

from flask import (
    Blueprint,
    abort,
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

bp = Blueprint("auth", __name__)


def _config():
    return current_app.config["HUB"]


def operator_token(config) -> str:
    """Token from the environment, config or token file; empty when disabled."""
    token = os.environ.get("HUB_OPERATOR_TOKEN", "").strip()
    if token:
        return token
    if config.auth.operator_token:
        return config.auth.operator_token.strip()
    if config.auth.operator_token_file:
        try:
            return Path(config.auth.operator_token_file).read_text().strip()
        except OSError:
            return ""
    return ""


def operators_enabled(config) -> bool:
    return bool(operator_token(config))


def _session_secret(config) -> str:
    value = os.environ.get("HUB_SESSION_SECRET", "").strip()
    if value:
        return value
    if config.auth.session_secret:
        return config.auth.session_secret
    if config.auth.session_secret_file:
        try:
            value = Path(config.auth.session_secret_file).read_text().strip()
            if value:
                return value
        except OSError:
            pass
    path = Path(config.state_dir) / "session.key"
    try:
        if path.is_file():
            value = path.read_text().strip()
            if value:
                return value
        path.parent.mkdir(parents=True, exist_ok=True)
        value = secrets.token_hex(32)
        path.write_text(value)
        os.chmod(path, 0o600)
        return value
    except OSError:
        # Ephemeral secret: sessions reset on restart, but never crash the app.
        return secrets.token_hex(32)


def configure_app(app, config) -> None:
    app.secret_key = _session_secret(config)
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=bool(config.auth.cookie_secure),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    )


def is_operator() -> bool:
    return session.get("operator") is True


def public_access(config=None) -> bool:
    """Whether the hub is serving its reduced, read-only public view."""
    if config is None:
        config = _config()
    return bool(getattr(getattr(config, "access", None), "public", False))


def is_public_visitor(config=None) -> bool:
    """Anonymous visitor while public access is enabled."""
    return public_access(config) and not is_operator()


def csrf_token() -> str:
    token = session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf"] = token
    return token


def check_csrf() -> bool:
    expected = session.get("csrf", "")
    supplied = request.form.get("_csrf", "") or request.headers.get("X-CSRF-Token", "")
    return bool(expected) and bool(supplied) and hmac.compare_digest(expected, supplied)


def require_csrf() -> None:
    if not check_csrf():
        abort(400)


def operator_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not is_operator():
            return redirect(url_for("auth.login", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def private_read(view):
    """Hide an operator read page from public visitors.

    Without public access this is a no-op, preserving the reverse-proxy
    protected deployment. With public access enabled, anonymous requests get
    the same 404 as an unknown URL rather than a stripped-down page.
    """

    @wraps(view)
    def wrapped(*args, **kwargs):
        if is_public_visitor():
            abort(404)
        return view(*args, **kwargs)

    return wrapped


def operator_in_public_mode(view):
    """Require an operator session and CSRF only once public access is on.

    Kept for legacy routes that were historically reachable without a login
    while the hub lived wholly behind a reverse proxy. Public mode closes
    those routes without changing the old deployment's behaviour.
    """

    @wraps(view)
    def wrapped(*args, **kwargs):
        if public_access():
            if not is_operator():
                return redirect(url_for("auth.login", next=request.path))
            require_csrf()
        return view(*args, **kwargs)

    return wrapped


def _safe_next(value: str | None) -> str:
    value = (value or "").strip()
    if value.startswith("/") and not value.startswith("//"):
        return value
    return url_for("index")


@bp.route("/login", methods=["GET", "POST"])
def login():
    config = _config()
    enabled = operators_enabled(config)
    error = None
    next_url = request.values.get("next", "")

    if request.method == "POST":
        if not enabled:
            error = "Operator access is not configured."
        elif not check_csrf():
            error = "Your session expired. Try again."
        elif hmac.compare_digest(request.form.get("token", ""), operator_token(config)):
            session.clear()
            session["operator"] = True
            session.permanent = True
            csrf_token()
            return redirect(_safe_next(next_url))
        else:
            error = "Invalid operator token."

    return render_template(
        "login.html",
        enabled=enabled,
        error=error,
        next_url=next_url,
    )


@bp.post("/logout")
@operator_required
def logout():
    require_csrf()
    session.clear()
    return redirect(url_for("index"))
