"""Declarative parameter schemas for the analytics recipes.

Both the server-side validator/argv builder and the browser form builder read
these structures.  Every non-destructive CLI knob lives here so the UI never
needs free-form shell input.
"""

from __future__ import annotations

import copy
import re
import tomllib
from pathlib import Path

# Mirrors gppstats.charts in 3gpp_stats: static PNG keys for `plot` and the
# (superset) animation keys for `animate`.  Keys dropped upstream
# (agenda/status/roaming as global charts, type as a static chart) must not
# be offered here — the CLI rejects unknown --only keys / graph choices.
STATIC_CHART_KEYS = [
    "meetings",
    "meetings-positive",
    "spec",
    "wi",
    "scas",
    "delegate",
    "coop",
]

ANIMATION_CHART_KEYS = [
    "meetings",
    "meetings-positive",
    "spec",
    "type",
    "wi",
    "scas",
    "delegate",
    "coop",
]

CHART_KEYS = ANIMATION_CHART_KEYS

# One-line explanations of what each generated picture/table class shows.
# Keys are normalised file-name stems (see artifact_caption): lower-cased,
# split on "_" / "-", with variant/animation tokens dropped, joined by "-".
# The browser uses the serialised copy of this map for cached runs that
# predate captions in their manifests.
ARTIFACT_CAPTIONS: dict[str, str] = {
    # sa3_stats chart keys (CHART_KEYS above; also used for <key>_timeline.gif).
    "meetings": (
        "Total contributions from the selected source per SA3 meeting, in "
        "meeting order — volume per meeting and how it develops over time."
    ),
    "meetings-positive": (
        "Contributions per SA3 meeting with the positively decided ones "
        "(approved/agreed/merged/endorsed) overlaid — volume and outcome "
        "quality per meeting."
    ),
    "spec": (
        "Contributions from the selected source grouped by 3GPP specification "
        "— which specs they address, and how strongly."
    ),
    "type": (
        "Contributions from the selected source grouped by TDoc type — the "
        "mix of contribution kinds (e.g. CRs vs. discussion documents)."
    ),
    "wi": (
        "Contributions from the selected source grouped by related work "
        "item — which work items the contributions target."
    ),
    "agenda": (
        "Pie of all documents grouped by agenda item, showing the largest "
        "items (top N) with counts and shares — the topic distribution "
        "across the agenda."
    ),
    "scas": (
        "Contributions to SCAS-related work items grouped by contributing "
        "company/organisation — who contributes to SCAS work, and how much."
    ),
    "status": (
        "Side-by-side TDoc status distributions for SCAS-related "
        "contributions (BSI vs. Huawei) — how far each side's contributions "
        "progressed."
    ),
    "roaming": (
        "Contributions mentioning Roaming/PRINS per SA3 meeting — "
        "roaming-related activity over time."
    ),
    "delegate": (
        "Contributions per named delegate of the selected source (fixed "
        "delegate order) — how contributions are distributed across them."
    ),
    "coop": (
        "Co-authored contributions grouped by cooperation partner — who the "
        "selected source cooperates with, and how much."
    ),
    # Single-meeting charts (`stats.py single`, clean variant only).
    "single-wi": (
        "Contributions from the selected source in a single meeting, "
        "grouped by related work item — that meeting's work-item focus."
    ),
    "single-agenda": (
        "All documents in a single meeting grouped by agenda item — that "
        "meeting's topic distribution."
    ),
    # Attendance/country outputs, produced by `sa3.all` since the
    # 3gpp_stats_countries merge (the gpp_stats package lives in 3gpp_stats).
    "pies": (
        "Pie charts of participation share by country — each slice is one "
        "country's share of the total, making dominant countries and the long "
        "tail visible."
    ),
    "roles": (
        "Companion to pies.png, split by participant role instead of country — "
        "so composition by role can be compared with composition by country."
    ),
    "countries": (
        "Animated GIF of the country ranking over time — watch leaders, "
        "overtakes and new entrants move through successive periods."
    ),
    "timeline": (
        "Attendance over time for the top countries (smoothed) — shows growth, "
        "face-to-face peaks and long-term trends per country."
    ),
    "network": (
        "Network diagram of who interacts with whom — nodes are participants/"
        "organisations and edges their shared-meeting links; central, "
        "well-connected actors stand out."
    ),
    "country-series": (
        "Per-country time-series table — the numbers behind the country "
        "charts, one row per country and period, for checking or reuse."
    ),
    "hhi": (
        "Herfindahl–Hirschman Index per period — one concentration number: "
        "high means a few countries dominate, low means participation is spread out."
    ),
    "newcomers": (
        "Newcomer counts per period/country — how many first-time participants "
        "appear, i.e. fresh blood entering instead of only incumbents."
    ),
    "f2f-ratio": (
        "Face-to-face share of attendance per period/country — tracks the "
        "return to in-person meetings versus remote participation."
    ),
    "org-churn": (
        "Organisation churn — organisations appearing or disappearing between "
        "periods, showing the turnover behind stable-looking totals."
    ),
    "table": (
        "Country-totals table printed by the report tool — each country's "
        "aggregate for the selected basis and presence filter."
    ),
    "brokerage": (
        "Brokerage scores — participants who connect otherwise separate "
        "groups; a high score marks a bridge between communities, not just a "
        "frequent attendee."
    ),
    "graph": (
        "Exported network graph (GEXF) for external tools such as Gephi — the "
        "same links as the network picture, in machine-readable form."
    ),
    # Also the fallback for graph-build edge lists whose normalised stem is
    # e.g. "person-edges" / "org-edges" / "mobility-edges".
    "edges": (
        "Graph edge list — one row per link between two nodes: the raw "
        "relationships from which the network pictures are drawn."
    ),
    # Attendance/country + contribution charts from `sa3.all`
    # (gpp_stats render layer, post-merge outputs).  Keys are the sidecar
    # chart_class values and the normalised output file stems.
    "country-pie": (
        "Delegate share by country as a pie — the largest contributing "
        "countries plus the others/unresolved remainder."
    ),
    "country-shares": (
        "Delegate share by country as a pie — the largest contributing "
        "countries plus the others/unresolved remainder."
    ),
    "roles-pie": (
        "Chair and vice-chair positions by country as paired pies — how "
        "leadership roles are distributed across countries."
    ),
    "role-shares": (
        "Chair and vice-chair positions by country as paired pies — how "
        "leadership roles are distributed across countries."
    ),
    "country-timeline": (
        "Attendance over time for the top countries (smoothed) — growth, "
        "face-to-face peaks and long-term trends per country."
    ),
    # Sidecar chart_class "country_timeline" normalises to this key
    # (the "timeline" token is dropped as a render variant token).
    "country": (
        "Attendance over time for the top countries (smoothed) — growth, "
        "face-to-face peaks and long-term trends per country."
    ),
    "country-attendance-f2f": (
        "Attendance over time for the top countries, face-to-face only "
        "(smoothed) — in-person presence trends per country."
    ),
    "country-attendance-f2f-remote": (
        "Attendance over time for the top countries, face-to-face plus "
        "remote (smoothed) — total presence trends per country."
    ),
    "animated-pie": (
        "Animated pie of delegate share by country over successive "
        "periods — how country shares evolve, with fixed order/colours."
    ),
    "country-shares-f2f": (
        "Animated delegate-share pie by country (face-to-face) over time."
    ),
    "country-shares-f2f-remote": (
        "Animated delegate-share pie by country (face-to-face plus "
        "remote) over time."
    ),
    "group-bridges-heatmap": (
        "Heatmap of distinct people attending pairs of working groups — "
        "which groups share delegates, and where overlap is strongest."
    ),
    "group-bridges": (
        "Heatmap of distinct people attending pairs of working groups — "
        "which groups share delegates, and where overlap is strongest."
    ),
    "org-lift-heatmap": (
        "Heatmap of organisation co-presence lift — which organisations "
        "attend the same meetings more/less often than chance expects."
    ),
    "org-lift": (
        "Heatmap of organisation co-presence lift — which organisations "
        "attend the same meetings more/less often than chance expects."
    ),
    "country-contributions": (
        "Clean SA3 contributions by owner country (all sources, "
        "co-authored docs split 1/n, institutions excluded)."
    ),
    "country-leverage": (
        "Contribution share vs. confirmed face-to-face delegate share by "
        "country (diagonal = proportional voice) — who punches above "
        "their attendance weight."
    ),
    "country-outcomes": (
        "Outcome mix (positive/pending/negative) of clean technical "
        "contributions by country."
    ),
    "company-outcomes": (
        "Outcome mix (positive/pending/negative) of clean technical "
        "contributions by company."
    ),
    "contribution-concentration": (
        "Per-meeting Herfindahl concentration and top shares of "
        "contributions (country and company), with attendance "
        "concentration — how concentrated each meeting's input is."
    ),
    "host-effect": (
        "Share of contributions from the host country per meeting versus "
        "the non-host baseline — the home-team boost."
    ),
    "company-efficiency": (
        "Clean contributions vs. distinct face-to-face delegates by "
        "company (bubble = meetings attended)."
    ),
    "country-spec-heatmap": (
        "Row-normalised contribution mix by country and specification."
    ),
    "company-spec-heatmap": (
        "Row-normalised contribution mix by company and specification."
    ),
    "country-wi-heatmap": (
        "Row-normalised contribution mix by country and work item."
    ),
    "company-wi-heatmap": (
        "Row-normalised contribution mix by company and work item."
    ),
    "country-cooperation": (
        "Co-authorship lift heatmap between countries (clean documents) "
        "— country pairs that co-author more/less than expected."
    ),
    "company-cooperation": (
        "Co-authorship lift heatmap between companies (clean documents) "
        "— company pairs that co-author more/less than expected."
    ),
    "presence-effect": (
        "Per-meeting contribution volume and country concentration "
        "versus online participation share."
    ),
}

# Fallbacks for artifact classes with no dedicated entry above, by kind.
KIND_CAPTIONS: dict[str, str] = {
    "image": (
        "A chart image produced by a statistics run. Open it to inspect the "
        "axes, legend and values at full size."
    ),
    "table": (
        "Machine-readable rows behind a chart, previewed as a table — use it "
        "to check the underlying numbers or reuse them elsewhere."
    ),
    "text": "Plain-text output or notes accompanying a run.",
    "graph": (
        "Network graph data (GEXF) for external graph tools; not previewed inline."
    ),
    "other": "A supporting file from a run; download it to inspect its contents.",
}

# File-name tokens that describe how a chart was rendered, not what it shows:
# sa3.plot writes e.g. meetings_clean.png beside meetings_unclean.png and
# sa3.animate writes <chart>_timeline.gif, so they must map to the chart class.
_VARIANT_TOKENS = {"clean", "unclean", "timeline", "data"}


# Semantic filter categories for the Latest views gallery.  Each artifact
# carries a set of tags: one form tag (static/timelines/tables) plus zero or
# more topic tags derived from its chart class.  Chips combine with OR.
CATEGORY_LABELS: list[tuple[str, str]] = [
    ("static", "Static"),
    ("timelines", "Timelines"),
    ("tables", "Tables"),
    ("meetings", "Meetings"),
    ("specs", "Specs"),
    ("work-items", "Work items"),
    ("agenda", "Agenda"),
    ("delegates", "Delegates"),
    ("cooperation", "Cooperation"),
    ("scas", "SCAS"),
    ("doc-types", "Doc types"),
    ("attendance", "Attendance"),
    ("contributions", "Contributions"),
    ("network", "Network"),
]

ARTIFACT_CATEGORIES: dict[str, list[str]] = {
    "meetings": ["meetings"],
    "meetings-positive": ["meetings"],
    "spec": ["specs"],
    "type": ["doc-types"],
    "wi": ["work-items"],
    "agenda": ["agenda"],
    "scas": ["scas"],
    "status": ["scas"],
    "roaming": ["meetings"],
    "delegate": ["delegates"],
    "coop": ["cooperation"],
    "single-wi": ["work-items"],
    "single-agenda": ["agenda", "meetings"],
    "pies": ["attendance"],
    "roles": ["attendance"],
    "countries": ["attendance"],
    "timeline": ["attendance"],
    "country": ["attendance"],
    "network": ["network"],
    "country-series": ["attendance"],
    "hhi": ["attendance"],
    "newcomers": ["attendance"],
    "f2f-ratio": ["attendance"],
    "org-churn": ["attendance"],
    "table": ["attendance"],
    "brokerage": ["network"],
    "graph": ["network"],
    "edges": ["network"],
    "country-pie": ["attendance"],
    "country-shares": ["attendance"],
    "roles-pie": ["attendance"],
    "role-shares": ["attendance"],
    "country-timeline": ["attendance"],
    "country-attendance-f2f": ["attendance"],
    "country-attendance-f2f-remote": ["attendance"],
    "animated-pie": ["attendance"],
    "country-shares-f2f": ["attendance"],
    "country-shares-f2f-remote": ["attendance"],
    "group-bridges-heatmap": ["network", "attendance"],
    "group-bridges": ["network", "attendance"],
    "org-lift-heatmap": ["network", "attendance"],
    "org-lift": ["network", "attendance"],
    "country-contributions": ["contributions"],
    "country-leverage": ["contributions"],
    "country-outcomes": ["contributions"],
    "company-outcomes": ["contributions"],
    "contribution-concentration": ["contributions", "meetings"],
    "host-effect": ["contributions", "meetings"],
    "company-efficiency": ["contributions"],
    "country-spec-heatmap": ["contributions", "specs"],
    "company-spec-heatmap": ["contributions", "specs"],
    "country-wi-heatmap": ["contributions", "work-items"],
    "company-wi-heatmap": ["contributions", "work-items"],
    "country-cooperation": ["contributions", "cooperation"],
    "company-cooperation": ["contributions", "cooperation"],
    "presence-effect": ["contributions", "meetings", "attendance"],
}

# Token fallback for classes not in ARTIFACT_CATEGORIES (older runs, new
# chart names): map file-name tokens to topic tags heuristically.
_TOKEN_CATEGORIES: dict[str, str] = {
    "spec": "specs",
    "wi": "work-items",
    "agenda": "agenda",
    "delegate": "delegates",
    "delegates": "delegates",
    "coop": "cooperation",
    "cooperation": "cooperation",
    "scas": "scas",
    "meeting": "meetings",
    "meetings": "meetings",
    "type": "doc-types",
    "country": "attendance",
    "countries": "attendance",
    "attendance": "attendance",
    "network": "network",
    "edges": "network",
    "graph": "network",
    "contributions": "contributions",
    "contribution": "contributions",
}


def artifact_tags(
    name: str, kind: str | None = None, class_id: str | None = None
) -> list[str]:
    """Semantic filter tags for an artifact: form tag(s) + topic tag(s)."""
    stem = Path(str(name or "")).stem.lower()
    suffix = Path(str(name or "")).suffix.lower().lstrip(".")
    tokens = [token for token in re.split(r"[_-]+", stem) if token]
    tags: list[str] = []
    if suffix == "gif" or "timeline" in tokens:
        tags.append("timelines")
    if kind == "image" and suffix != "gif" and "timeline" not in tokens:
        tags.append("static")
    if kind == "table":
        tags.append("tables")
    if class_id and class_id in ARTIFACT_CATEGORIES:
        topics = ARTIFACT_CATEGORIES[class_id]
    elif stem.startswith("contributions_per_wi"):
        topics = ["work-items"]
    elif stem.startswith("contributions_per_agenda"):
        topics = ["agenda", "meetings"]
    elif "edges" in tokens:
        topics = ["network"]
    else:
        topics = []
        for token in tokens:
            topic = _TOKEN_CATEGORIES.get(token)
            if topic and topic not in topics:
                topics.append(topic)
    for topic in topics:
        if topic not in tags:
            tags.append(topic)
    return tags


def artifact_caption(name: str, kind: str | None = None) -> tuple[str, str]:
    """Return ``(image_class, caption)`` for an artifact file name.

    The class is the normalised file stem (``spec_timeline.gif`` -> ``spec``,
    ``country_series.csv`` -> ``country-series``), falling back to the
    artifact kind (``image``/``table``/…) when no dedicated caption exists.
    """
    stem = Path(str(name or "")).stem.lower()
    tokens = [token for token in re.split(r"[_-]+", stem) if token]
    class_tokens = [token for token in tokens if token not in _VARIANT_TOKENS]
    class_id = "-".join(class_tokens or tokens)
    if class_id in ARTIFACT_CAPTIONS:
        return class_id, ARTIFACT_CAPTIONS[class_id]
    # Single-meeting charts (`stats.py single`): file names embed the
    # meeting file name, so the normalised stem never matches the class.
    # Older outputs' sidecars also lack a description header to refine it.
    if stem.startswith("contributions_per_wi_tdoc_list_meeting"):
        return "single-wi", ARTIFACT_CAPTIONS["single-wi"]
    if stem.startswith("contributions_per_agenda_tdoc_list_meeting"):
        return "single-agenda", ARTIFACT_CAPTIONS["single-agenda"]
    if "edges" in tokens:  # graph-build edge lists (person/org/mobility, ...)
        return "edges", (
            "Graph edge list — one row per link between two nodes: the raw "
            "relationships from which the network pictures are drawn."
        )
    fallback = kind or ""
    return fallback, KIND_CAPTIONS.get(fallback, KIND_CAPTIONS["other"])


def _param(
    name,
    label,
    *,
    type="text",
    default=None,
    min=None,
    max=None,
    step=None,
    choices=None,
    flag=None,
    multiple=False,
    nullable=False,
    help="",
    **extra,
):
    item = {
        "name": name,
        "label": label,
        "type": type,
        "default": default,
        "min": min,
        "max": max,
        "step": step,
        "choices": choices,
        "flag": flag,
        "multiple": multiple,
        "nullable": nullable,
        "help": help,
    }
    item.update(extra)
    return item


def _variant(default="both", *, allow_both=True):
    choices = ["clean", "unclean"] + (["both"] if allow_both else [])
    return _param(
        "variant",
        "Variant",
        type="select",
        default=default,
        choices=choices,
        flag="--variant",
        help="Cleaned rows, raw rows, or both.",
    )


def _source(default="bsi"):
    return _param(
        "source",
        "Source",
        default=default,
        flag="--source",
        max_length=500,
        help="bsi, huawei, or a regular expression.",
    )


def _dpi(default=300, minimum=72, maximum=600, step=6):
    return _param(
        "dpi",
        "DPI",
        type="slider",
        default=default,
        min=minimum,
        max=maximum,
        step=step,
        flag="--dpi",
    )


def _figsize():
    return _param(
        "figsize",
        "Figure size",
        default="",
        flag="--figsize",
        pattern=r"\d+(?:\.\d+)?x\d+(?:\.\d+)?",
        help="WIDTHxHEIGHT in inches, for example 12x7.",
    )


def _countries_range_params(prefix: str) -> list[dict]:
    """Start/end date params for the country charts (both or neither)."""
    return [
        _param(
            f"{prefix}start",
            "From date",
            default="",
            flag=f"--{prefix.replace('_', '-')}start" if prefix else "--start",
            nullable=True,
            pattern=r"\d{4}-\d{2}-\d{2}",
            help="Start date YYYY-MM-DD; give both dates or neither.",
        ),
        _param(
            f"{prefix}end",
            "To date",
            default="",
            flag=f"--{prefix.replace('_', '-')}end" if prefix else "--end",
            nullable=True,
            pattern=r"\d{4}-\d{2}-\d{2}",
            help="End date YYYY-MM-DD; give both dates or neither.",
        ),
    ]


RECIPES: list[dict] = [
    {
        "id": "sa3.plot",
        "kind": "sa3_stats",
        "title": "Static charts",
        "description": "Render PNG charts and optional .txt data tables from the meeting registry.",
        "command": ["plot"],
        "output": {"dir_flag": "--output-dir"},
        "params": [
            _param(
                "charts",
                "Charts",
                type="multiselect",
                default=list(STATIC_CHART_KEYS),
                choices=list(STATIC_CHART_KEYS),
                flag="--only",
                multiple=True,
                required=True,
                help="Charts to render; all are selected by default.",
            ),
            _variant("both"),
            _source(),
            _param(
                "top",
                "Top items",
                type="slider",
                default=15,
                min=0,
                max=50,
                step=1,
                flag="--top",
                help="Kept for CLI compatibility; no longer used by static charts.",
            ),
            _dpi(300, 72, 600, 6),
            _figsize(),
            _param(
                "data",
                "Write .txt data files",
                type="checkbox",
                default=True,
                flag="--no-data",
                invert=True,
                help="Uncheck to pass --no-data.",
            ),
        ],
    },
    {
        "id": "sa3.animate",
        "kind": "sa3_stats",
        "title": "Timeline animation",
        "description": "Render a GIF over the selected meetings, optionally writing the frame values.",
        "command": ["animate"],
        "output": {"sa3_animate": True},
        "params": [
            _param(
                "graph",
                "Graph",
                type="select",
                default="meetings",
                choices=list(ANIMATION_CHART_KEYS),
                positional=True,
            ),
            _variant("clean", allow_both=False),
            _source(),
            _param(
                "from",
                "From meeting",
                type="meeting",
                default="",
                flag="--from",
                nullable=True,
                help="First meeting; leave blank for the beginning.",
            ),
            _param(
                "to",
                "To meeting",
                type="meeting",
                default="",
                flag="--to",
                nullable=True,
                help="Last meeting; leave blank for the end.",
            ),
            _param(
                "last",
                "Last N meetings",
                type="slider",
                default=None,
                min=1,
                max=200,
                step=1,
                flag="--last",
                nullable=True,
                help="Alternative to from/to; cannot be combined with them.",
            ),
            _param(
                "step",
                "Meeting step",
                type="slider",
                default=1,
                min=1,
                max=10,
                step=1,
                flag="--step",
            ),
            _param(
                "mode",
                "Mode",
                type="select",
                default="auto",
                choices=["auto", "cumulative", "single"],
                flag="--mode",
            ),
            _param(
                "top",
                "Top categories",
                type="slider",
                default=15,
                min=0,
                max=40,
                step=1,
                flag="--top",
            ),
            _param(
                "sort",
                "Sort",
                type="select",
                default="",
                choices=[
                    {"value": "", "label": "Auto"},
                    {"value": "final", "label": "Final"},
                    {"value": "frame", "label": "Frame"},
                    {"value": "name", "label": "Name"},
                ],
                flag="--sort",
            ),
            _param(
                "scale",
                "Scale",
                type="select",
                default="fixed",
                choices=["fixed", "frame"],
                flag="--scale",
            ),
            _param(
                "frame_duration",
                "Frame duration (s)",
                type="slider",
                default=1.0,
                min=0.1,
                max=5,
                step=0.1,
                flag="--frame-duration",
                omit_if="fps",
                help="Ignored when FPS is set.",
            ),
            _param(
                "fps",
                "FPS",
                type="slider",
                default=None,
                min=0.2,
                max=10,
                step=0.1,
                flag="--fps",
                nullable=True,
                help="When set, replaces frame duration.",
            ),
            _param(
                "hold_last",
                "Hold last frame (s)",
                type="slider",
                default=3.0,
                min=0,
                max=10,
                step=0.5,
                flag="--hold-last",
            ),
            _param(
                "hold_first",
                "Hold first frame (s)",
                type="slider",
                default=0.0,
                min=0,
                max=10,
                step=0.5,
                flag="--hold-first",
            ),
            _dpi(120, 60, 300, 1),
            _figsize(),
            _param(
                "no_loop",
                "Play once",
                type="checkbox",
                default=False,
                flag="--no-loop",
            ),
            _param(
                "no_labels",
                "Hide value labels",
                type="checkbox",
                default=False,
                flag="--no-labels",
            ),
            _param(
                "title",
                "Title override",
                default="",
                flag="--title",
                max_length=200,
            ),
            _param(
                "save_data",
                "Save frame data CSV",
                type="checkbox",
                default=False,
                help="Also write <graph>_timeline.csv next to the GIF.",
            ),
            _param(
                "data",
                "Write .txt sidecar",
                type="checkbox",
                default=True,
                flag="--no-data",
                invert=True,
                help="Uncheck to pass --no-data (no metadata/data .txt next to the GIF).",
            ),
        ],
    },
    {
        "id": "sa3.single",
        "kind": "sa3_stats",
        "title": "Single meeting",
        "description": "Analyse one meeting spreadsheet (clean variant only) and render its WI/agenda bar charts.",
        "command": ["single"],
        "output": {"dir_flag": "--output-dir"},
        "params": [
            _param(
                "file",
                "Meeting file",
                type="file",
                default="",
                positional=True,
                required=True,
                help="An .xlsx file from the tool's data directory.",
            ),
            _source(),
            _dpi(300, 72, 600, 6),
        ],
    },
    {
        "id": "sa3.countries",
        "kind": "sa3_stats",
        "title": "Country & attendance charts",
        "description": (
            "Render only the attendance/country pies, timelines, animated "
            "pies and graph reports (gpp_stats) plus the joined "
            "contribution charts, optionally restricted to a time range."
        ),
        "command": ["countries"],
        "output": {"dir_flag": "--output-dir"},
        "params": [
            *_countries_range_params(""),
            _param(
                "presence",
                "Presence (pies)",
                type="select",
                default="confirmed_f2f",
                choices=["registered", "online", "confirmed", "confirmed_f2f"],
                flag="--presence",
                help="Attendance presence filter for the country pies; both timeline variants are always rendered.",
            ),
            _param(
                "grain",
                "Time grain",
                type="select",
                default="quarter",
                choices=["month", "quarter", "year"],
                flag="--grain",
                help="Time bucketing for the country timelines and animations.",
            ),
            _param(
                "basis",
                "Basis",
                type="select",
                default="owner",
                choices=["owner", "registration"],
                flag="--basis",
            ),
            _param(
                "version",
                "Data version",
                type="slider",
                default=1,
                min=1,
                max=10,
                step=1,
                flag="--version",
            ),
            _param(
                "weighted",
                "Weighted by publications",
                type="checkbox",
                default=False,
                flag="--weighted",
            ),
        ],
    },
    {
        "id": "sa3.all",
        "kind": "sa3_stats",
        "title": "Everything",
        "description": (
            "Render every static chart, every timeline GIF, and the "
            "attendance/country and contribution images and animations "
            "(gpp_stats, now part of 3gpp_stats) in one run."
        ),
        "warn": "Expensive: renders the full chart set, all animations and the country charts.",
        "command": ["all"],
        "output": {"dir_flag": "--output-dir"},
        # stats.py all only warns (exit 0) when the country step fails;
        # fail the hub run instead of silently caching a partial result.
        "fail_on": ["attendance/country charts skipped"],
        "params": [
            _param(
                "skip_countries",
                "Skip country charts",
                type="checkbox",
                default=False,
                flag="--skip-countries",
                help="Skip the attendance/country (gpp_stats) images and animations.",
            ),
            *_countries_range_params("countries_"),
            _param(
                "countries_presence",
                "Country presence (pies)",
                type="select",
                default="confirmed_f2f",
                choices=["registered", "online", "confirmed", "confirmed_f2f"],
                flag="--countries-presence",
            ),
            _param(
                "countries_grain",
                "Country time grain",
                type="select",
                default="quarter",
                choices=["month", "quarter", "year"],
                flag="--countries-grain",
            ),
        ],
    },

]


def recipes_for(kind: str) -> list[dict]:
    """Return deep copies of the recipes that apply to ``kind``."""
    return [copy.deepcopy(recipe) for recipe in RECIPES if recipe["kind"] == kind]


def get_recipe(recipe_id: str) -> dict | None:
    for recipe in RECIPES:
        if recipe["id"] == recipe_id:
            return copy.deepcopy(recipe)
    return None


def normalize_choices(choices) -> list[dict]:
    """Normalise choices to ``[{"value": ..., "label": ...}]`` for the browser."""
    result = []
    for choice in choices or []:
        if isinstance(choice, dict):
            value = str(choice.get("value", ""))
            result.append({"value": value, "label": str(choice.get("label", value))})
        else:
            result.append({"value": str(choice), "label": str(choice)})
    return result


def choice_values(param: dict) -> list[str]:
    return [choice["value"] for choice in normalize_choices(param.get("choices"))]


def meeting_choices(data_dir) -> list[dict]:
    """Read ``meetings.toml`` and return label/file choices for from/to controls."""
    if not data_dir:
        return []
    path = Path(data_dir) / "meetings.toml"
    if not path.is_file():
        return []
    try:
        entries = tomllib.loads(path.read_text()).get("meetings", [])
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        return []

    choices: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        filename = entry.get("file")
        if not filename:
            continue
        label = entry.get("label") or Path(filename).stem
        value = label
        if value in seen:
            value = filename
        if value in seen:
            continue
        seen.add(value)
        text = f"{label} ({entry['date']})" if entry.get("date") else label
        choices.append({"value": value, "label": text})
    return choices


def xlsx_choices(data_dir) -> list[dict]:
    if not data_dir:
        return []
    directory = Path(data_dir)
    if not directory.is_dir():
        return []
    try:
        paths = sorted(directory.glob("*.xlsx"))
    except OSError:
        return []
    return [
        {"value": path.name, "label": path.name}
        for path in paths
        if path.is_file()
    ]


def public_recipes_for(kind: str, tool=None) -> list[dict]:
    """Serialise recipes for embedding in the page, resolving dynamic choices."""
    result = []
    for recipe in recipes_for(kind):
        params = []
        for param in recipe["params"]:
            param = copy.deepcopy(param)
            if param["type"] == "meeting":
                choices = meeting_choices(getattr(tool, "data_dir", None))
                if choices:
                    param["choices"] = choices
                else:
                    param["type"] = "text"
                    param["choices"] = None
                    param["help"] = (
                        (param.get("help") or "").rstrip()
                        + " No meetings.toml found; enter a label or file name."
                    ).strip()
            elif param["type"] == "file":
                param["choices"] = xlsx_choices(getattr(tool, "data_dir", None))
            else:
                param["choices"] = normalize_choices(param.get("choices"))
            params.append(param)
        result.append(
            {
                "id": recipe["id"],
                "kind": recipe["kind"],
                "title": recipe["title"],
                "description": recipe.get("description", ""),
                "warn": recipe.get("warn", ""),
                "params": params,
            }
        )
    return result


__all__ = [
    "ANIMATION_CHART_KEYS",
    "ARTIFACT_CAPTIONS",
    "ARTIFACT_CATEGORIES",
    "CATEGORY_LABELS",
    "CHART_KEYS",
    "KIND_CAPTIONS",
    "artifact_tags",
    "RECIPES",
    "STATIC_CHART_KEYS",
    "artifact_caption",
    "choice_values",
    "get_recipe",
    "meeting_choices",
    "normalize_choices",
    "public_recipes_for",
    "recipes_for",
    "xlsx_choices",
]
