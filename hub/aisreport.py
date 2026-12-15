"""AIS / NESAS SCAS baseline report page.

Reads the JSON sidecar written next to the Markdown report by
``scas_doc_processor/nesas_report.py`` (``<state_dir>/reports/latest.json``,
produced by the manual ``ais_report`` command job) and renders it as tables,
followed by the full Markdown report (``latest.md``) rendered to HTML. The
same Markdown is offered as an ``ais-n2-report.md`` attachment download. The
page is deliberately forgiving: a missing or invalid sidecar renders an
``available=False`` page with instructions instead of failing, and a missing
Markdown file only drops the rendered body and download link.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

import markdown
from flask import Blueprint, abort, current_app, render_template, send_from_directory

bp = Blueprint("aisreport", __name__)

BROWSER_APP_NAME = "SCAS Browser"
DOWNLOAD_NAME = "ais-n2-report.md"
_MARKDOWN_EXTENSIONS = ["tables", "fenced_code", "sane_lists", "toc"]
_LEADING_H1 = re.compile(r"\A\s*(?:#[ \t]+[^\n]*(?:\n|\Z)|[^\n]+\n[=]+[ \t]*(?:\n|\Z))")


def reports_dir(config) -> Path:
    return Path(config.state_dir) / "reports"


def latest_json_path(config) -> Path:
    return reports_dir(config) / "latest.json"


def latest_md_path(config) -> Path:
    return reports_dir(config) / "latest.md"


def render_report_markdown(text: str) -> str:
    """Render report Markdown to an HTML fragment.

    A leading H1 is dropped because the template already renders the page
    title. Raw HTML passes through: ``latest.md`` is generated locally by the
    trusted ``ais_report`` job into the hub's own state dir.
    """
    body = _LEADING_H1.sub("", text, count=1)
    return markdown.markdown(body, extensions=_MARKDOWN_EXTENSIONS)


def load_latest_markdown_html(config) -> str | None:
    """Rendered ``latest.md`` body, or None when the file is absent/unreadable."""
    try:
        text = latest_md_path(config).read_text()
    except (OSError, ValueError):
        return None
    return render_report_markdown(text)


def load_latest(config) -> dict | None:
    """Return the parsed ``latest.json`` sidecar, or None if absent/invalid."""
    path = latest_json_path(config)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def browser_base(config) -> str:
    """Base URL of the configured SCAS Browser app, or "" when not configured."""
    for app in getattr(config, "apps", []) or []:
        if getattr(app, "name", None) == BROWSER_APP_NAME:
            return str(getattr(app, "url", "") or "").rstrip("/")
    return ""


def _fragment(section_nr) -> str:
    return f"#{section_nr}" if section_nr else ""


def _refinement_links(refinement: dict, browser: str) -> tuple[str | None, str | None]:
    """(compare_url, test_url); each is None when it cannot be built."""
    db_doc_number = refinement.get("db_doc_number")
    old_doc = refinement.get("old_doc")
    new_doc = refinement.get("new_doc")
    fragment = _fragment(refinement.get("section_nr"))
    compare_url = test_url = None
    if browser and db_doc_number and new_doc:
        test_url = f"{browser}/{db_doc_number}/{new_doc}{fragment}"
        if old_doc:
            compare_url = f"{browser}/{db_doc_number}/{old_doc}/{new_doc}{fragment}"
    return compare_url, test_url


def prepare_report(data: dict, browser: str = "") -> dict:
    """Copy ``data`` with template-ready meta and per-refinement link fields."""
    inputs = data.get("inputs") if isinstance(data.get("inputs"), dict) else {}
    verz_old = inputs.get("verz_old") or ""
    meta = {
        "generated_at": data.get("generated_at"),
        "ais_version": inputs.get("ais_version"),
        "verz_old": verz_old,
        "verz_old_filename": Path(str(verz_old)).name if verz_old else None,
        "verz_new": inputs.get("verz_new"),
        "new_source": inputs.get("new_source"),
        "warnings": data.get("warnings") if isinstance(data.get("warnings"), list) else [],
    }
    specs = [
        dict(spec) for spec in (data.get("specs") or []) if isinstance(spec, dict)
    ]
    refinements = []
    for refinement in data.get("refinements") or []:
        if not isinstance(refinement, dict):
            continue
        item = dict(refinement)
        compare_url, test_url = _refinement_links(item, browser)
        item["compare_url"] = compare_url
        item["test_url"] = test_url
        refinements.append(item)
    return {
        "raw": data,
        "meta": meta,
        "specs": specs,
        "refinements": refinements,
        "warnings": meta["warnings"],
    }


def latest_summary(config) -> dict | None:
    """Small summary for the landing page tile, or None when no report exists."""
    data = load_latest(config)
    if data is None:
        return None
    refinements = [
        item for item in (data.get("refinements") or []) if isinstance(item, dict)
    ]
    verdict_counts = Counter(
        str(item.get("verdict") or "unknown") for item in refinements
    )
    warnings = data.get("warnings") if isinstance(data.get("warnings"), list) else []
    specs = data.get("specs") if isinstance(data.get("specs"), list) else []
    return {
        "generated_at": data.get("generated_at"),
        "verdict_counts": dict(sorted(verdict_counts.items())),
        "refinements_count": len(refinements),
        "specs_count": len(specs),
        "warnings_count": len(warnings),
    }


@bp.get("/ais-report")
def page():
    config = current_app.config["HUB"]
    data = load_latest(config)
    if data is None:
        return render_template(
            "ais_report.html",
            available=False,
            report=None,
            meta=None,
            browser_base=browser_base(config),
            latest_json=str(latest_json_path(config)),
            report_html=None,
            md_available=False,
        )
    browser = browser_base(config)
    prepared = prepare_report(data, browser)
    report_html = load_latest_markdown_html(config)
    return render_template(
        "ais_report.html",
        available=True,
        report=prepared,
        meta=prepared["meta"],
        browser_base=browser,
        latest_json=str(latest_json_path(config)),
        report_html=report_html,
        md_available=report_html is not None,
    )


@bp.get("/ais-report/report.md")
def report_md():
    config = current_app.config["HUB"]
    directory = reports_dir(config)
    if not (directory / "latest.md").is_file():
        abort(404)
    return send_from_directory(
        directory,
        "latest.md",
        as_attachment=True,
        download_name=DOWNLOAD_NAME,
        mimetype="text/markdown",
    )
