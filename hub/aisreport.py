"""AIS / NESAS SCAS baseline report page.

Reads the JSON sidecar written next to the Markdown report by
``scas_doc_processor/nesas_report.py`` (``<state_dir>/reports/latest.json``,
produced by the manual ``ais_report`` command job) and renders its refinements
as a table, followed by the full Markdown report (``latest.md``) rendered to
HTML (which carries the more comprehensive Specs section). The
same Markdown is offered as an ``ais-n2-report.md`` attachment download. The
page is deliberately forgiving: a missing or invalid sidecar renders an
``available=False`` page with instructions instead of failing, and a missing
Markdown file only drops the rendered body and download link.
"""

from __future__ import annotations

import csv
import html
import io
import json
import re
from collections import Counter
from pathlib import Path

import markdown
from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    render_template,
    request,
    send_from_directory,
    url_for,
)

from . import actions

bp = Blueprint("aisreport", __name__)

BROWSER_APP_NAME = "SCAS Browser"
DOWNLOAD_NAME = "ais-n2-report.md"
# Verdict presentation: still_open means the AIS N2 refinement stays as-is;
# covered_identical/different mean the refinement itself has to change (drop
# or rework), so they are flagged at a glance.
VERDICT_LABELS = {"still_open": "KEEP_AS_IS", "keep_as_is": "KEEP_AS_IS"}
VERDICT_CLASSES = {
    "still_open": "ok",
    "keep_as_is": "ok",
    "covered_identical": "warn",
    "covered_different": "warn",
}
_MARKDOWN_EXTENSIONS = ["tables", "fenced_code", "sane_lists", "toc"]
_LEADING_H1 = re.compile(r"\A\s*(?:#[ \t]+[^\n]*(?:\n|\Z)|[^\n]+\n[=]+[ \t]*(?:\n|\Z))")


def reports_dir(config) -> Path:
    return Path(config.state_dir) / "reports"


def latest_json_path(config) -> Path:
    return reports_dir(config) / "latest.json"


def latest_md_path(config) -> Path:
    return reports_dir(config) / "latest.md"


def render_report_markdown_with_toc(text: str) -> tuple[str, list[dict]]:
    """Render report Markdown and extract compact heading entries for a TOC."""
    body = _LEADING_H1.sub("", text, count=1)
    md = markdown.Markdown(extensions=_MARKDOWN_EXTENSIONS)
    rendered = md.convert(body)
    toc: list[dict] = []

    def walk(tokens: list) -> None:
        for token in tokens or []:
            if not isinstance(token, dict):
                continue
            level = token.get("level")
            if isinstance(level, int) and level <= 3:
                toc.append(
                    {
                        "id": str(token.get("id") or ""),
                        "name": str(token.get("name") or ""),
                        "level": level,
                    }
                )
            walk(token.get("children") or [])

    walk(getattr(md, "toc_tokens", []) or [])
    return rendered, [entry for entry in toc if entry["id"]]


def render_report_markdown(text: str) -> str:
    """Render report Markdown to an HTML fragment.

    A leading H1 is dropped because the template already renders the page
    title. Raw HTML passes through: ``latest.md`` is generated locally by the
    trusted ``ais_report`` job into the hub's own state dir.
    """
    rendered, _toc = render_report_markdown_with_toc(text)
    return rendered


def load_latest_markdown(config, data: dict | None = None, browser: str = "") -> tuple[str, list[dict]] | None:
    """Rendered ``latest.md`` body + TOC entries, or None when absent/unreadable."""
    try:
        text = latest_md_path(config).read_text()
    except (OSError, ValueError):
        return None
    return render_report_markdown_with_toc(add_report_links(text, data, browser))


def load_latest_markdown_html(config, data: dict | None = None, browser: str = "") -> str | None:
    """Rendered ``latest.md`` body, or None when the file is absent/unreadable."""
    loaded = load_latest_markdown(config, data, browser)
    return loaded[0] if loaded else None


def _spec_compare_links(data: dict | None, browser: str) -> dict[str, str]:
    """Map spec key -> SCAS Browser compare URL for report chapters."""
    links: dict[str, str] = {}
    if not browser or not data:
        return links
    for spec in data.get("specs") or []:
        if not isinstance(spec, dict):
            continue
        key = spec.get("key")
        db_doc_number = spec.get("db_doc_number")
        old_doc = spec.get("old_doc")
        new_doc = spec.get("new_doc")
        if key and db_doc_number and old_doc and new_doc:
            links[str(key)] = f"{browser}/{db_doc_number}/{old_doc}/{new_doc}"
    return links


_TABLE_ROW = re.compile(r"^\|\s*(?P<status>[^|]+?)\s*\|\s*(?P<section>[^|]+?)\s*\|(?P<rest>.*)$")
_SECTION_NR = re.compile(r"^[0-9][0-9A-Za-z._-]*$")


def add_report_links(text: str, data: dict | None = None, browser: str = "") -> str:
    """Add SCAS Browser compare links to chapter 2 (summary + test rows)."""
    links = _spec_compare_links(data, browser)
    if not links:
        return text
    lines: list[str] = []
    in_chapter_2 = False
    current_url: str | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            in_chapter_2 = line.startswith("## 2.")
            current_url = None
        if in_chapter_2:
            if line.startswith("### "):
                current_url = None
                for key, url in links.items():
                    if line.startswith(f"### {key}:"):
                        current_url = url
                        line = (f'{line} · <a href="{url}" target="_blank" '
                                f'rel="noreferrer">Compare</a>')
                        break
            elif current_url:
                match = _TABLE_ROW.match(line)
                if match:
                    section = match.group("section").strip()
                    if _SECTION_NR.match(section):
                        anchor = (f'<a href="{current_url}#{section}" target="_blank" '
                                  f'rel="noreferrer">{html.escape(section)}</a>')
                        line = line[:match.start("section")] + anchor + line[match.end("section"):]
        lines.append(line)
    return "\n".join(lines)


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
    refinements = []
    for refinement in data.get("refinements") or []:
        if not isinstance(refinement, dict):
            continue
        item = dict(refinement)
        compare_url, test_url = _refinement_links(item, browser)
        item["compare_url"] = compare_url
        item["test_url"] = test_url
        verdict = str(item.get("verdict") or "").lower()
        item["verdict_label"] = VERDICT_LABELS.get(verdict, item.get("verdict"))
        item["verdict_class"] = VERDICT_CLASSES.get(verdict, "")
        refinements.append(item)
    return {
        "raw": data,
        "meta": meta,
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
    return {
        "generated_at": data.get("generated_at"),
        "verdict_counts": dict(sorted(verdict_counts.items())),
        "refinements_count": len(refinements),
        "warnings_count": len(warnings),
    }


SORT_KEYS = {
    "refinement_id": lambda item: str(item.get("refinement_id") or "").casefold(),
    "doc_number": lambda item: str(item.get("doc_number") or "").casefold(),
    "test_name": lambda item: str(item.get("test_name") or "").casefold(),
    "valid_as_of": lambda item: str(item.get("valid_as_of") or "").casefold(),
    "baseline_changed": lambda item: bool(item.get("baseline_changed")),
    "verdict": lambda item: str(item.get("verdict") or "").casefold(),
}


def _ais_operation(config) -> dict | None:
    for op in actions.collect_operations(config):
        if op.get("job_name") == "ais_report" or op.get("name") == "ais_report":
            return op
    return None


def _filter_sort_refinements(refinements: list[dict], verdict: str, sort: str, direction: str) -> list[dict]:
    if verdict:
        wanted = verdict.casefold()
        refinements = [
            item
            for item in refinements
            if str(item.get("verdict") or "").casefold() == wanted
            or str(item.get("verdict_label") or "").casefold() == wanted
        ]
    key_fn = SORT_KEYS.get(sort)
    if key_fn is not None:
        refinements = sorted(refinements, key=key_fn, reverse=(direction == "desc"))
    return refinements


def _ais_url(verdict: str, sort: str = "", direction: str = "asc") -> str:
    args = {}
    if verdict:
        args["verdict"] = verdict
    if sort:
        args["sort"] = sort
        args["dir"] = direction
    return url_for("aisreport.page", **args)


@bp.get("/ais-report")
def page():
    config = current_app.config["HUB"]
    data = load_latest(config)
    operation = _ais_operation(config)
    if data is None:
        return render_template(
            "ais_report.html",
            available=False,
            report=None,
            meta=None,
            browser_base=browser_base(config),
            latest_json=str(latest_json_path(config)),
            report_html=None,
            report_toc=[],
            md_available=False,
            ais_operation=operation,
            selected_verdict="",
            sort_key="",
            sort_dir="asc",
            verdict_options=[],
            sort_links={},
            verdict_links={},
        )
    browser = browser_base(config)
    prepared = prepare_report(data, browser)
    all_refinements = prepared["refinements"]
    verdict_options = sorted(
        {
            str(item.get("verdict_label") or item.get("verdict") or "")
            for item in all_refinements
            if item.get("verdict")
        },
        key=str.casefold,
    )
    selected_verdict = (request.args.get("verdict") or "").strip()
    sort_key = (request.args.get("sort") or "").strip()
    if sort_key not in SORT_KEYS:
        sort_key = ""
    sort_dir = "desc" if request.args.get("dir") == "desc" else "asc"
    prepared["refinements"] = _filter_sort_refinements(
        all_refinements, selected_verdict, sort_key, sort_dir
    )
    sort_links = {}
    for key in SORT_KEYS:
        next_dir = "desc" if sort_key == key and sort_dir == "asc" else "asc"
        sort_links[key] = _ais_url(selected_verdict, key, next_dir)
    verdict_links = {option: _ais_url(option, sort_key, sort_dir) for option in verdict_options}
    markdown_loaded = load_latest_markdown(config, data, browser)
    report_html, report_toc = markdown_loaded if markdown_loaded else (None, [])
    return render_template(
        "ais_report.html",
        available=True,
        report=prepared,
        meta=prepared["meta"],
        browser_base=browser,
        latest_json=str(latest_json_path(config)),
        report_html=report_html,
        report_toc=report_toc,
        md_available=report_html is not None,
        ais_operation=operation,
        selected_verdict=selected_verdict,
        sort_key=sort_key,
        sort_dir=sort_dir,
        verdict_options=verdict_options,
        sort_links=sort_links,
        verdict_links=verdict_links,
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


@bp.get("/ais-report/refinements.csv")
def refinements_csv():
    config = current_app.config["HUB"]
    data = load_latest(config)
    if data is None:
        abort(404)
    prepared = prepare_report(data, browser_base(config))
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    columns = (
        "refinement_id",
        "doc_number",
        "db_doc_number",
        "section_nr",
        "test_name",
        "valid_as_of",
        "old_ver",
        "new_ver",
        "old_doc",
        "new_doc",
        "baseline_changed",
        "verdict",
        "verdict_label",
        "truncated",
    )
    writer.writerow(columns)
    for item in prepared["refinements"]:
        row = []
        for column in columns:
            value = item.get(column)
            if isinstance(value, bool):
                value = "true" if value else "false"
            row.append("" if value is None else value)
        writer.writerow(row)
    return Response(
        output.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="ais-n2-refinements.csv"'},
    )
