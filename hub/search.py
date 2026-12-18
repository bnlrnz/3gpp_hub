"""Read-only cross-tool search across configured local apps."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from flask import Blueprint, current_app, render_template, request

from .config import slugify_app_name

bp = Blueprint("search", __name__)

SEARCH_TIMEOUT = 2.5
RESULT_CAP = 20


def _base_url(app) -> str:
    return str(getattr(app, "url", "") or "").rstrip("/")


def provider_kind(app) -> str | None:
    """Classify a configured app into a known search provider."""
    name = slugify_app_name(getattr(app, "name", ""))
    category = slugify_app_name(getattr(app, "category", ""))
    if "spec-butler" in name or name == "butler" or category == "specifications":
        return "spec_butler"
    if "scas-browser" in name or name == "scas" or category == "scas":
        return "scas_browser"
    if (
        "sa3-document" in name
        or "sa3-doc" in name
        or category == "meetings"
        or name.startswith("sa3")
    ):
        return "sa3_documents"
    return None


def _endpoint(app, kind: str) -> str:
    explicit = str(getattr(app, "search_url", "") or "").strip()
    base = _base_url(app)
    if explicit:
        if explicit.startswith("/") and base:
            return base + explicit
        return explicit
    defaults = {
        "spec_butler": "/api/search",
        "scas_browser": "/search",
        "sa3_documents": "/meetings",
    }
    if not base:
        return ""
    return base + defaults[kind]


def _with_query(url: str, params: dict) -> str:
    parts = urllib.parse.urlsplit(url)
    query = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
    query.update({key: str(value) for key, value in params.items()})
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query), parts.fragment)
    )


def _first_line(error: object, limit: int = 160) -> str:
    text = str(error).strip().splitlines()
    return (text[0] if text else type(error).__name__)[:limit]


def _fetch_json(url: str, timeout: float = SEARCH_TIMEOUT):
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "3gpp-hub-search"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = response.read(300_000)
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("response is not a JSON object")
    return data


def _join_url(base: str, value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return base
    if text.startswith("http://") or text.startswith("https://"):
        return text
    if not base:
        return text
    if text.startswith("/"):
        return base + text
    return base + "/" + text


def _spec_butler(app, data: dict, query: str) -> list[dict]:
    base = _base_url(app)
    results = []
    for item in data.get("specs") or []:
        if not isinstance(item, dict):
            continue
        title = item.get("display_title") or item.get("title") or item.get("filename") or "Spec"
        detail_parts = [
            str(item.get("doc_number") or "").strip(),
            str(item.get("version_label") or "").strip(),
            str(item.get("release_label") or "").strip(),
        ]
        subtitle = " · ".join(part for part in detail_parts if part)
        results.append(
            {
                "title": str(title),
                "subtitle": subtitle or str(item.get("filename") or ""),
                "url": _join_url(base, item.get("url")),
                "meta": str(item.get("filename") or ""),
            }
        )
        if len(results) >= RESULT_CAP:
            break
    return results


def _scas_browser(app, data: dict, query: str) -> list[dict]:
    base = _base_url(app)
    results = []
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        doc_number = str(item.get("doc_number") or "").strip()
        doc_id = str(item.get("doc_id") or "").strip()
        section_nr = str(item.get("section_nr") or "").strip()
        title = " ".join(
            part for part in (str(item.get("nf_name") or "").strip(), str(item.get("version") or "").strip()) if part
        ) or doc_id or doc_number or "SCAS test"
        link = item.get("url")
        if not link and (doc_number or doc_id):
            link = f"/{doc_number}/{doc_id}"
            if section_nr:
                link += f"#{section_nr}"
        subtitle_parts = []
        if section_nr:
            subtitle_parts.append(f"§{section_nr}")
        if item.get("section_title"):
            subtitle_parts.append(str(item.get("section_title")))
        if item.get("test_name"):
            subtitle_parts.append(str(item.get("test_name")))
        results.append(
            {
                "title": title,
                "subtitle": " · ".join(subtitle_parts),
                "url": _join_url(base, link),
                "meta": doc_number,
            }
        )
        if len(results) >= RESULT_CAP:
            break
    return results


def _sa3_documents(app, data: dict, query: str) -> list[dict]:
    base = _base_url(app)
    needle = query.casefold()
    results = []
    for meeting in data.get("meetings") or []:
        name = str(meeting)
        if needle not in name.casefold():
            continue
        results.append(
            {
                "title": name,
                "subtitle": "Meeting index",
                "url": base + "/webui",
                "meta": "SA3 Document Manager",
            }
        )
        if len(results) >= RESULT_CAP:
            break
    return results


_PARSERS = {
    "spec_butler": _spec_butler,
    "scas_browser": _scas_browser,
    "sa3_documents": _sa3_documents,
}
_LABELS = {
    "spec_butler": "Spec Butler",
    "scas_browser": "SCAS Browser",
    "sa3_documents": "SA3 Document Manager",
}


def discover_providers(config) -> list[dict]:
    providers = []
    for app in getattr(config, "apps", []) or []:
        kind = provider_kind(app)
        if kind is None:
            continue
        endpoint = _endpoint(app, kind)
        if not endpoint:
            continue
        providers.append(
            {
                "kind": kind,
                "name": str(getattr(app, "name", "") or _LABELS[kind]),
                "endpoint": endpoint,
                "app": app,
            }
        )
    return providers


def _search_provider(provider: dict, query: str, timeout: float) -> dict:
    kind = provider["kind"]
    endpoint = provider["endpoint"]
    app = provider["app"]
    result = {
        "kind": kind,
        "name": provider["name"],
        "url": _base_url(app),
        "results": [],
        "error": None,
    }
    try:
        if kind == "spec_butler":
            url = _with_query(endpoint, {"q": query})
        elif kind == "scas_browser":
            url = _with_query(endpoint, {"q": query, "format": "json"})
        else:
            url = _with_query(endpoint, {"limit": "50"})
        data = _fetch_json(url, timeout=timeout)
        if kind == "sa3_documents" and data.get("success") is False:
            raise RuntimeError(str(data.get("error") or "request failed"))
        result["results"] = _PARSERS[kind](app, data, query)
    except urllib.error.HTTPError as error:
        result["error"] = f"HTTP {error.code}: {_first_line(error)}"
    except Exception as error:  # one provider failure must not fail the page
        result["error"] = _first_line(error) or type(error).__name__
    return result


def search_all(config, query: str, timeout: float = SEARCH_TIMEOUT) -> list[dict]:
    providers = discover_providers(config)
    if not providers:
        return []
    results: dict[int, dict] = {}
    workers = min(len(providers), 4)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(_search_provider, provider, query, timeout): index
            for index, provider in enumerate(providers)
        }
        for future in as_completed(futures):
            index = futures[future]
            try:
                results[index] = future.result()
            except Exception as error:  # defensive only
                provider = providers[index]
                results[index] = {
                    "kind": provider["kind"],
                    "name": provider["name"],
                    "url": _base_url(provider["app"]),
                    "results": [],
                    "error": _first_line(error),
                }
    return [results[index] for index in range(len(providers))]


@bp.get("/search")
def page():
    config = current_app.config["HUB"]
    query = (request.args.get("q") or "").strip()[:200]
    providers = discover_providers(config)
    groups = search_all(config, query, timeout=SEARCH_TIMEOUT) if query else []
    return render_template(
        "search.html",
        query=query,
        groups=groups,
        providers=providers,
        searched=bool(query),
    )
