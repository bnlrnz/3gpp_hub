"""Declarative parameter schemas for the analytics recipes.

Both the server-side validator/argv builder and the browser form builder read
these structures.  Every non-destructive CLI knob lives here so the UI never
needs free-form shell input.
"""

from __future__ import annotations

import copy
import re
import tomllib
from datetime import date
from pathlib import Path

# Default analytics range: from 2016-01-01 through the current date.
DEFAULT_START_DATE = "2016-01-01"


def current_date_iso() -> str:
    """Today's date as YYYY-MM-DD (the default analytics end date)."""
    return date.today().isoformat()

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
        "Contributions from the selected source per SA3 meeting. Read: bar "
        "height = that meeting's output; single spikes are meeting-specific "
        "pushes, a rising run is a trend."
    ),
    "meetings-positive": (
        "Contributions per SA3 meeting with positively decided ones "
        "(approved/agreed/merged/endorsed) overlaid yellow; labels read "
        "positive/total. Read: yellow share = success rate — tall + mostly "
        "yellow = productive and effective."
    ),
    "spec": (
        "Contributions by 3GPP specification. Read: tallest bars = specs "
        "this source invests in; one dominant bar = specialist. Title "
        "matching can count a doc under several specs."
    ),
    "type": (
        "Contributions from the selected source grouped by TDoc type — the "
        "mix of contribution kinds (e.g. CRs vs. discussion documents)."
    ),
    "wi": (
        "Contributions grouped by related work item. Read: tall bars = "
        "current WI commitments; WIs are short-lived, so this is a snapshot, "
        "not a ranking over time."
    ),
    "agenda": (
        "Pie of all documents grouped by agenda item, showing the largest "
        "items (top N) with counts and shares — the topic distribution "
        "across the agenda."
    ),
    "scas": (
        "SCAS-related contributions by contributor (all sources). Read: "
        "bar length = who carries SCAS work; locate the selected source "
        "relative to the field."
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
        "Contributions per named delegate (Contact match, fixed order). "
        "Read: distribution of load across people; docs with unlisted "
        "contacts are not shown."
    ),
    "coop": (
        "Co-authored contributions by cooperation partner. Read: tallest "
        "bars = habitual allies; a long 1-2 tail = incidental co-authorship. "
        "Huawei and HiSilicon are separate partners."
    ),
    # Single-meeting charts (`stats.py single`, clean variant only).
    "single-wi": (
        "One meeting's contributions by work item (clean). Read: tall bars "
        "= what the source pushed that week; compare across meeting files, "
        "not within one chart."
    ),
    "single-agenda": (
        "All documents in one meeting by agenda item (clean). Read: tall "
        "bars = topics that consumed the meeting; only meaningful per "
        "meeting, not as a time series."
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
        "Delegate share by country as a pie. Read: slice = share of delegates; "
        "the others/unresolved remainder shows long tail vs unattributed. "
        "Relative share only — use the timeline for absolutes."
    ),
    "country-shares": (
        "Delegate share by country as a pie. Read: slice = share of delegates; "
        "the others/unresolved remainder shows long tail vs unattributed. "
        "Relative share only — use the timeline for absolutes."
    ),
    "roles-pie": (
        "Chair/vice-chair by country as paired pies. Read: compare a slice "
        "across pies vs the delegate pie — larger in leadership than in "
        "attendance = over-represented in roles."
    ),
    "role-shares": (
        "Chair/vice-chair by country as paired pies. Read: compare a slice "
        "across pies vs the delegate pie — larger in leadership than in "
        "attendance = over-represented in roles."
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
        "Animated delegate-share pie over periods, fixed order/colours. "
        "Read: growing slices gain relative share; the pie always sums to "
        "100%, so use the timeline for absolute headcounts."
    ),
    "country-shares-f2f": (
        "Animated F2F delegate-share pie over time. Read: slice movement = "
        "relative share shifts (always 100%); absolutes are in the timeline."
    ),
    "country-shares-f2f-remote": (
        "Animated F2F+remote delegate-share pie over time. Read: slice "
        "movement = relative share shifts (always 100%); absolutes are in "
        "the timeline."
    ),
    "group-bridges-heatmap": (
        "Heatmap of distinct people shared between working-group pairs. "
        "Read: bright off-diagonal = large shared delegate pools; diagonal "
        "= each group's own size."
    ),
    "group-bridges": (
        "Heatmap of distinct people shared between working-group pairs. "
        "Read: bright off-diagonal = large shared delegate pools; diagonal "
        "= each group's own size."
    ),
    "org-lift-heatmap": (
        "Organisation co-presence lift heatmap: >1 = attend same meetings "
        "more than chance, <1 = separately. Dark cells move in the same "
        "circles; rare orgs can spike on few meetings."
    ),
    "org-lift": (
        "Organisation co-presence lift heatmap: >1 = attend same meetings "
        "more than chance, <1 = separately. Dark cells move in the same "
        "circles; rare orgs can spike on few meetings."
    ),
    "country-contributions": (
        "Clean SA3 contributions by owner country (all sources, 1/n split, "
        "institutions excluded). Read: length = written agenda influence, "
        "not attendance."
    ),
    "country-leverage": (
        "Contribution share (y) vs F2F delegate share (x) by country. "
        "Read: above the diagonal = punches above physical presence (more "
        "docs per delegate); below = presence-heavy, document-light."
    ),
    "country-outcomes": (
        "Outcome mix (positive/pending/negative, 100%) of clean technical "
        "contributions by country. Read: green share = success rate, red = "
        "withdrawn/not pursued, orange = pending — compare similar volumes."
    ),
    "company-outcomes": (
        "Outcome mix (positive/pending/negative, 100%) of clean technical "
        "contributions by company. Read: green = success rate, red = "
        "rejection/withdrawal, orange = contested/unfinished work."
    ),
    "contribution-concentration": (
        "Per-meeting HHI and top-5 share of contributions (country/company) "
        "with attendance HHI. Read: rising HHI = input consolidating into "
        "fewer hands; gap vs attendance shows docs more concentrated than "
        "the room."
    ),
    "host-effect": (
        "Host-country share of clean contributions per meeting (top, "
        "diamond = that country's share at non-host meetings) and excess "
        "over that baseline in pp (bottom). Read the bottom panel: blue "
        "above zero = home-team boost; a tall top bar alone may just be a "
        "big contributing country at home."
    ),
    "negative-host-effect": (
        "Heatmap of confirmed-F2F presence ratios by host x delegate country "
        "(matched SA3 meetings; host country excluded from denominators). "
        "Read: red cells well below 1 = that country's delegates largely "
        "absent in person in that host country (consistent with visa/entry "
        "barriers); 1.0 = baseline presence."
    ),
    "negative-host-effect-all": (
        "All-3GPP-groups negative host effect, pooled over the complete "
        "period: confirmed-F2F presence ratios by host x delegate country "
        "(host excluded from denominators). Read: red cells well below 1 = "
        "delegates largely absent in person in that host country."
    ),
    "negative-host-effect-all-by-year": (
        "Per-calendar-year variant of negative-host-effect-all: same "
        "presence ratio pooled only over meetings starting in that year "
        "(year/period/coverage in the sidecar's generation settings), on a "
        "fixed colour scale shared by all years. Read like the pooled "
        "chart for that year; sparse years fall grey more often."
    ),
    "company-efficiency": (
        "Clean contributions (y) vs distinct F2F delegates summed per "
        "meeting (x) by company; bubble = meetings attended. Read: "
        "upper-left = high output per delegate (small expert teams); "
        "lower-right = large delegations, little drafting per head."
    ),
    "country-spec-heatmap": (
        "Country x specification heatmap, row-normalised %. Read: bright "
        "cell = that country's specialisation; focus, not volume."
    ),
    "company-spec-heatmap": (
        "Company x specification heatmap, row-normalised %. Read: bright "
        "cells = specialisations; one bright cell = specialist, even row = "
        "generalist."
    ),
    "country-wi-heatmap": (
        "Country x work-item heatmap, row-normalised %. Read: bright cells "
        "= countries engaged in that WI; WIs die fast, so check persistence "
        "in the sidecar."
    ),
    "company-wi-heatmap": (
        "Company x work-item heatmap, row-normalised %. Read: bright cells "
        "= WIs the company invests in; focus (% of own output), not volume."
    ),
    "country-cooperation": (
        "Co-authorship lift between countries: >1 = co-author more than "
        "chance. Read: dark off-diagonal cells = habitual alliances; "
        "verify rare pairs against sidecar doc counts."
    ),
    "company-cooperation": (
        "Co-authorship lift between companies: >1 = co-author more than "
        "chance. Read: dark cells = habitual partnerships; check counts "
        "for rare pairs. Agencies fold into UK Gov/US Gov nodes (always "
        "shown, like BSI); Radix Security counts as Montsecure."
    ),
    "presence-effect": (
        "Per-meeting clean volume (red = online) + country HHI line. "
        "Read: online meetings keeping volume but rising HHI = remote "
        "narrows the contributor base to big players."
    ),
    "rework-rate": (
        "Revised docs per clean doc by company. Read: 0.30 = 30 revisions "
        "per 100 clean docs — iteration/process cost; high = contested or "
        "churn-heavy work, not necessarily low quality."
    ),
    "company-lifecycle": (
        "New (green) / departing (red) / active (blue) SA3 companies per "
        "meeting (>=5 clean docs). Read: green above red = expanding base; "
        "discount the final meeting's departing bar (mechanically high)."
    ),
    "company-cross-group": (
        "Top SA3 contributors vs other 3GPP groups attended (F2F), annotated "
        "with people outside SA3. Read: long bar = broad footprint; high "
        "SA3 weight + short bar = SA3 specialist."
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

# Per-year negative-host-effect files carry the year in the filename
# (negative_host_effect_all_2025.png) while their sidecar chart_class is the
# single canonical "negative_host_effect_all_by_year". Map the filename form
# onto that class (mirrored in analytics.js) so captions/categories apply to
# every year; the year itself stays in the filename, tile title and sidecar
# settings, and each year remains a distinct gallery tile/counterpart.
_BY_YEAR_CLASS_RE = re.compile(r"^negative-host-effect-all-\d{4}$")


def _canonical_image_class(class_id: str) -> str:
    if class_id and _BY_YEAR_CLASS_RE.match(class_id):
        return "negative-host-effect-all-by-year"
    return class_id or ""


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
    ("attendance", "Attendance"),
    ("contributions", "Contributions"),
    ("network", "Network"),
]

ARTIFACT_CATEGORIES: dict[str, list[str]] = {
    "meetings": ["meetings"],
    "meetings-positive": ["meetings"],
    "spec": ["specs"],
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
    "negative-host-effect": ["attendance"],
    "negative-host-effect-all": ["attendance"],
    "negative-host-effect-all-by-year": ["attendance"],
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
    class_id = _canonical_image_class(class_id or "")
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
    class_id = _canonical_image_class("-".join(class_tokens or tokens))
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
    """Start/end date params for the country charts (both or neither).

    Pre-filled with the default range 2016-01-01 to the current date; the
    end default is marked ``date_default="today"`` so the page and the
    validator can refresh it instead of freezing the import-time date.
    """
    return [
        _param(
            f"{prefix}start",
            "From date",
            default=DEFAULT_START_DATE,
            flag=f"--{prefix.replace('_', '-')}start" if prefix else "--start",
            nullable=True,
            pattern=r"\d{4}-\d{2}-\d{2}",
            help="Start date YYYY-MM-DD; defaults to 2016-01-01. Give both dates.",
        ),
        _param(
            f"{prefix}end",
            "To date",
            default=current_date_iso(),
            flag=f"--{prefix.replace('_', '-')}end" if prefix else "--end",
            nullable=True,
            pattern=r"\d{4}-\d{2}-\d{2}",
            help="End date YYYY-MM-DD; defaults to the current date. Give both dates.",
            date_default="today",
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
            if param.get("date_default") == "today":
                param["default"] = current_date_iso()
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
    "DEFAULT_START_DATE",
    "KIND_CAPTIONS",
    "current_date_iso",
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
