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

CHART_KEYS = [
    "meetings",
    "meetings-positive",
    "spec",
    "type",
    "wi",
    "agenda",
    "scas",
    "status",
    "roaming",
    "delegate",
    "coop",
]

PRESENCE = ["registered", "online", "confirmed", "confirmed_f2f"]
GRAINS = ["month", "quarter", "year"]

# One-line explanations of what each generated picture/table class shows.
# Keys are normalised file-name stems (see artifact_caption): lower-cased,
# split on "_" / "-", with variant/animation tokens dropped, joined by "-".
# The browser uses the serialised copy of this map for cached runs that
# predate captions in their manifests.
ARTIFACT_CAPTIONS: dict[str, str] = {
    # sa3_stats chart keys (CHART_KEYS above; also used for <key>_timeline.gif).
    "meetings": (
        "SA3 contributions per meeting over time — how much work each meeting "
        "produced, so growth, dips and outlier meetings are visible at a glance."
    ),
    "meetings-positive": (
        "Like the meetings chart, but only for positively disposed items — "
        "comparing the two shows how much of the discussion actually progressed."
    ),
    "spec": (
        "Contributions grouped by the specification they target — which specs "
        "attract most SA3 work, and whether effort is spread out or concentrated."
    ),
    "type": (
        "Contributions grouped by document/input type — the mix of contribution "
        "kinds arriving at SA3, rather than a single total."
    ),
    "wi": (
        "Contributions grouped by work item — which work items dominate SA3 "
        "discussion and how concentrated effort is on a few of them."
    ),
    "agenda": (
        "Share of contributions by agenda item (top items kept, the rest "
        "grouped) — a pie-style view of what SA3 meetings spend their time on."
    ),
    "scas": (
        "The slice of SA3 work touching SCAS (security assurance) topics, "
        "tracked separately from SA3 contributions overall."
    ),
    "status": (
        "Contributions by current status/disposition — how much is open, "
        "agreed or otherwise closed: the pipeline health of SA3 items."
    ),
    "roaming": (
        "Roaming-related contributions — how much SA3 work concerns roaming "
        "topics compared with everything else."
    ),
    "delegate": (
        "Contributions by delegate — who (which person/company) contributes "
        "to SA3, revealing the most active delegates and any concentration."
    ),
    "coop": (
        "Cooperation between delegates/companies — who contributes together, "
        "showing collaboration links instead of isolated totals."
    ),
    # gpp_stats report / graph outputs.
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


def _gpp_report_common(*, presence="confirmed_f2f"):
    return [
        _param(
            "basis",
            "Basis",
            type="select",
            default="owner",
            choices=["owner", "registration"],
            flag="--basis",
        ),
        _param(
            "presence",
            "Presence",
            type="select",
            default=presence,
            choices=list(PRESENCE),
            flag="--presence",
        ),
        _param(
            "weighted",
            "Weighted",
            type="checkbox",
            default=False,
            flag="--weighted",
            help="Weight attendance by meeting size.",
        ),
        _param(
            "version",
            "Version",
            type="slider",
            default=1,
            min=1,
            max=5,
            step=1,
            flag="--version",
        ),
        _param(
            "start",
            "Start",
            default="",
            flag="--start",
            max_length=40,
            help="YYYY-MM-DD; blank for the earliest period.",
        ),
        _param(
            "end",
            "End",
            default="",
            flag="--end",
            max_length=40,
            help="YYYY-MM-DD; blank for the latest period.",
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
                default=list(CHART_KEYS),
                choices=list(CHART_KEYS),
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
                help="For the agenda pie; 0 keeps every item.",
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
                choices=list(CHART_KEYS),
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
        ],
    },
    {
        "id": "sa3.single",
        "kind": "sa3_stats",
        "title": "Single meeting",
        "description": "Analyse one meeting spreadsheet and render its WI/agenda bar charts.",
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
            _variant("both"),
            _source(),
            _dpi(300, 72, 600, 6),
        ],
    },
    {
        "id": "sa3.all",
        "kind": "sa3_stats",
        "title": "Everything",
        "description": "Render every static chart and every timeline GIF in one run.",
        "warn": "Expensive: renders the full chart set and all animations.",
        "command": ["all"],
        "output": {"dir_flag": "--output-dir"},
        "params": [],
    },
    {
        "id": "gpp.report.pies",
        "kind": "gpp_stats",
        "title": "Country share pies",
        "description": "Write pies.png and roles.png from the participation database.",
        "command": ["report", "pies"],
        "output": {
            "files": [
                {"flag": "--out", "name": "pies.png"},
                {"flag": "--roles-out", "name": "roles.png"},
            ]
        },
        "params": _gpp_report_common(),
    },
    {
        "id": "gpp.report.series",
        "kind": "gpp_stats",
        "title": "Country series tables",
        "description": "Write the five series CSVs (country_series, hhi, newcomers, f2f_ratio, org_churn).",
        "command": ["report", "series"],
        "output": {"dir_flag": "--out-dir"},
        "params": _gpp_report_common()
        + [
            _param(
                "grain",
                "Grain",
                type="select",
                default="quarter",
                choices=list(GRAINS),
                flag="--grain",
            )
        ],
    },
    {
        "id": "gpp.report.animate",
        "kind": "gpp_stats",
        "title": "Country timeline GIF",
        "description": "Write countries.gif showing the leading countries over time.",
        "command": ["report", "animate"],
        "output": {"files": [{"flag": "--out", "name": "countries.gif"}]},
        "params": _gpp_report_common()
        + [
            _param(
                "grain",
                "Grain",
                type="select",
                default="quarter",
                choices=list(GRAINS),
                flag="--grain",
            ),
            _param(
                "top",
                "Top countries",
                type="slider",
                default=13,
                min=1,
                max=30,
                step=1,
                flag="--top",
            ),
            _param(
                "fps",
                "FPS",
                type="slider",
                default=1.5,
                min=0.2,
                max=10,
                step=0.1,
                flag="--fps",
            ),
        ],
    },
    {
        "id": "gpp.report.timeline",
        "kind": "gpp_stats",
        "title": "Attendance timeline",
        "description": "Write timeline.png with smoothed attendance curves.",
        "command": ["report", "timeline"],
        "output": {"files": [{"flag": "--out", "name": "timeline.png"}]},
        "params": _gpp_report_common(presence="confirmed")
        + [
            _param(
                "grain",
                "Grain",
                type="select",
                default="quarter",
                choices=list(GRAINS),
                flag="--grain",
            ),
            _param(
                "top",
                "Top countries",
                type="slider",
                default=6,
                min=1,
                max=20,
                step=1,
                flag="--top",
            ),
            _param(
                "smooth",
                "Smoothing window",
                type="slider",
                default=4,
                min=1,
                max=12,
                step=1,
                flag="--smooth",
                help="Rolling mean in periods; 1 keeps raw values.",
            ),
            _param(
                "min_attendees",
                "Minimum attendees",
                type="slider",
                default=0,
                min=0,
                max=1000,
                step=1,
                flag="--min-attendees",
            ),
            _param(
                "exclude_remote",
                "Exclude remote attendance",
                type="checkbox",
                default=False,
                flag="--exclude-remote",
            ),
        ],
    },
    {
        "id": "gpp.report.table",
        "kind": "gpp_stats",
        "title": "Country totals table",
        "description": "Capture the CLI's country-share table as table.txt.",
        "command": ["report", "table"],
        "output": {"stdout": "table.txt"},
        "params": _gpp_report_common(),
    },
    {
        "id": "gpp.graph.build",
        "kind": "gpp_stats",
        "title": "Build graph tables",
        "description": "Write the person, organisation and mobility graph CSVs.",
        "command": ["graph", "build"],
        "output": {"dir_flag": "--out-dir"},
        "params": [
            _param(
                "min_meetings",
                "Minimum meetings",
                type="slider",
                default=5,
                min=1,
                max=30,
                step=1,
                flag="--min-meetings",
            ),
            _param(
                "meeting_size",
                "Meeting size cap",
                type="slider",
                default=100,
                min=10,
                max=1000,
                step=10,
                flag="--meeting-size",
            ),
            _param(
                "top",
                "Top brokers",
                type="slider",
                default=20,
                min=1,
                max=100,
                step=1,
                flag="--top",
            ),
        ],
    },
    {
        "id": "gpp.graph.report",
        "kind": "gpp_stats",
        "title": "Network report",
        "description": "Write the network PNGs, CSVs and GEXF report.",
        "command": ["graph", "report"],
        "output": {"dir_flag": "--out-dir"},
        "params": [
            _param(
                "min_meetings",
                "Minimum meetings",
                type="slider",
                default=5,
                min=1,
                max=30,
                step=1,
                flag="--min-meetings",
            ),
            _param(
                "meeting_size",
                "Meeting size cap",
                type="slider",
                default=100,
                min=10,
                max=1000,
                step=10,
                flag="--meeting-size",
            ),
            _param(
                "top",
                "Top brokers",
                type="slider",
                default=20,
                min=1,
                max=100,
                step=1,
                flag="--top",
            ),
            _param(
                "network_nodes",
                "Network nodes",
                type="slider",
                default=100,
                min=10,
                max=500,
                step=10,
                flag="--network-nodes",
            ),
            _param(
                "gexf_nodes",
                "GEXF nodes",
                type="slider",
                default=300,
                min=10,
                max=500,
                step=10,
                flag="--gexf-nodes",
            ),
            _param(
                "org_top",
                "Top organisations",
                type="slider",
                default=30,
                min=5,
                max=100,
                step=5,
                flag="--org-top",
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
    "ARTIFACT_CAPTIONS",
    "CHART_KEYS",
    "KIND_CAPTIONS",
    "RECIPES",
    "artifact_caption",
    "choice_values",
    "get_recipe",
    "meeting_choices",
    "normalize_choices",
    "public_recipes_for",
    "recipes_for",
    "xlsx_choices",
]
