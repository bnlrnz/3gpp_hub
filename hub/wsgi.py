"""Gunicorn entry point; the config path comes from HUB_CONFIG."""

from __future__ import annotations

import os

from .config import load
from .web import create_app

app = create_app(load(os.environ.get("HUB_CONFIG", "config.toml")))
