import csv
import io
import json
from pathlib import Path

from hub import feed
from hub.config import load
from hub.web import create_app


def make_config(tmp_path: Path, *, archive=None, catalog=None, watchlist=""):
    body = """
[state]
dir = "state"

[jobs.ping]
type = "command"
command = ["true"]
"""
    if archive is not None or catalog is not None:
        body += "\n[inventory]\n"
        if archive is not None:
            body += f'spec_archive = "{archive}"\n'
        if catalog is not None:
            body += f'spec_catalog = "{catalog}"\n'
    if watchlist:
        body += "\n" + watchlist
    path = tmp_path / "config.toml"
    path.write_text(body)
    return load(path)


def test_pdf_baseline_is_silent_then_new_pdf(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "33128-g30.pdf").write_text("pdf")
    config = make_config(tmp_path, archive=archive)

    assert feed.record_spec_changes(config) == []

    (archive / "33511-k00.pdf").write_text("pdf")
    events = feed.record_spec_changes(config)

    assert len(events) == 1
    event = events[0]
    assert event["kind"] == "spec.new_pdf"
    assert event["severity"] == "info"
    assert event["key"] == "spec.new_pdf:33511-k00.pdf"
    assert event["subject"] == "33.511"
    assert "33511-k00.pdf" in event["title"]

    # Repeating the scan does not duplicate the event.
    assert feed.record_spec_changes(config) == []
    assert len(feed.recent_events(config)) == 1


def test_removed_pdf_is_recorded(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "33128-g30.pdf").write_text("pdf")
    (archive / "33511-k00.pdf").write_text("pdf")
    config = make_config(tmp_path, archive=archive)
    assert feed.record_spec_changes(config) == []

    (archive / "33511-k00.pdf").unlink()
    events = feed.record_spec_changes(config)

    assert [event["kind"] for event in events] == ["spec.removed_pdf"]
    assert events[0]["severity"] == "warn"
    assert events[0]["subject"] == "33.511"
    assert events[0]["key"] == "spec.removed_pdf:33511-k00.pdf"


def test_docx_fallback_event_and_cleared(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "33128-g30.pdf").write_text("pdf")
    config = make_config(tmp_path, archive=archive)
    assert feed.record_spec_changes(config) == []

    (archive / "23502-k40.docx").write_bytes(b"PK")
    events = feed.record_spec_changes(config)
    assert [event["kind"] for event in events] == ["spec.docx_fallback"]
    event = events[0]
    assert event["severity"] == "warn"
    assert event["subject"] == "23.502"
    assert "23502-k40.docx" in event["title"]
    assert event["key"] == "spec.docx_fallback:23502-k40.docx"
    assert feed.record_spec_changes(config) == []

    (archive / "23502-k40.pdf").write_bytes(b"%PDF")
    kinds = [event["kind"] for event in feed.record_spec_changes(config)]
    assert "spec.new_pdf" in kinds
    assert "spec.docx_fallback_cleared" in kinds


def test_catalog_baseline_then_generated_at_change(tmp_path):
    catalog = tmp_path / "spec_titles.json"
    catalog.write_text(json.dumps({"generated_at": "2026-01-01T00:00:00Z"}))
    config = make_config(tmp_path, catalog=catalog)

    assert feed.record_spec_changes(config) == []

    catalog.write_text(json.dumps({"generated_at": "2026-02-02T00:00:00Z"}))
    events = feed.record_spec_changes(config)

    assert [event["kind"] for event in events] == ["spec.catalog_updated"]
    assert "2026-02-02T00:00:00Z" in events[0]["key"]
    assert "2026-02-02T00:00:00Z" in events[0]["detail"]

    assert feed.record_spec_changes(config) == []


def test_scas_new_document_subject_is_normalized(tmp_path):
    config = make_config(tmp_path)
    results = [
        {
            "name": "scas",
            "status": "ok",
            "started": "2026-12-10T01:00:00+00:00",
            "finished": "2026-12-10T01:01:00+00:00",
            "new_documents": ["33511-k00"],
        }
    ]

    events = feed.record_job_results(config, results, {})

    assert len(events) == 1
    event = events[0]
    assert event["kind"] == "scas.new_document"
    assert event["source"] == "scas"
    assert event["key"] == "scas.new_document:33511-k00"
    assert event["subject"] == "33.511"
    assert event["title"] == "New SCAS document 33511-k00"

    assert feed.record_job_results(config, results, {}) == []


def test_job_failure_and_recovery_transitions(tmp_path):
    config = make_config(tmp_path)
    failed = {
        "name": "update",
        "status": "failed",
        "started": "2026-12-10T01:00:00+00:00",
        "finished": "2026-12-10T01:01:00+00:00",
        "error": "boom: details\nsecond line",
    }

    events = feed.record_job_results(config, [failed], {"update": {"status": "ok"}})

    assert [event["kind"] for event in events] == ["job.failed"]
    assert events[0]["severity"] == "error"
    assert events[0]["detail"] == "boom: details"
    assert events[0]["key"] == "job.failed:update:2026-12-10T01:00:00+00:00"

    # A repeat while already failed is not a new transition.
    assert feed.record_job_results(config, [failed], {"update": {"status": "failed"}}) == []

    recovered = {
        "name": "update",
        "status": "ok",
        "started": "2026-12-11T01:00:00+00:00",
        "finished": "2026-12-11T01:01:00+00:00",
    }
    events = feed.record_job_results(
        config, [recovered], {"update": {"status": "failed"}}
    )

    assert [event["kind"] for event in events] == ["job.recovered"]
    assert events[0]["severity"] == "info"
    assert events[0]["key"] == "job.recovered:update:2026-12-11T01:01:00+00:00"


def test_divergence_transition_only(tmp_path):
    config = make_config(tmp_path)
    canonical = {"doc": 5, "test": 3, "test_to_doc": 9}
    viewer = {"doc": 4, "test": 3, "test_to_doc": 8}

    result = {
        "name": "scas",
        "status": "ok",
        "started": "2026-12-10T01:00:00+00:00",
        "finished": "2026-12-10T01:01:00+00:00",
        "new_documents": [],
        "divergence": {"canonical": canonical, "viewer": viewer, "differ": True},
    }

    # First run has no previous divergence to compare with.
    assert feed.record_job_results(config, [result], {"scas": {"status": "ok"}}) == []

    events = feed.record_job_results(
        config,
        [result],
        {
            "scas": {
                "status": "ok",
                "divergence": {
                    "canonical": canonical,
                    "viewer": canonical,
                    "differ": False,
                },
            }
        },
    )

    assert [event["kind"] for event in events] == ["scas.divergence"]
    assert events[0]["severity"] == "warn"
    assert "canonical" in events[0]["detail"]
    assert "viewer" in events[0]["detail"]

    cleared = dict(result)
    cleared["divergence"] = {
        "canonical": canonical,
        "viewer": canonical,
        "differ": False,
    }
    events = feed.record_job_results(
        config,
        [cleared],
        {
            "scas": {
                "status": "ok",
                "divergence": {
                    "canonical": canonical,
                    "viewer": viewer,
                    "differ": True,
                },
            }
        },
    )

    assert [event["kind"] for event in events] == ["scas.divergence_cleared"]
    assert events[0]["severity"] == "info"


def test_busy_results_are_ignored(tmp_path):
    config = make_config(tmp_path)
    results = [
        {
            "name": "scas",
            "status": "busy",
            "new_documents": ["33511-k00"],
            "error": "already running",
        }
    ]
    assert feed.record_job_results(config, results, {}) == []
    assert feed.recent_events(config) == []


def test_recent_events_filters(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "33128-g30.pdf").write_text("pdf")
    config = make_config(tmp_path, archive=archive)
    assert feed.record_spec_changes(config) == []

    feed.record_job_results(
        config,
        [
            {
                "name": "scas",
                "status": "ok",
                "started": "2026-12-10T01:00:00+00:00",
                "finished": "2026-12-10T01:01:00+00:00",
                "new_documents": ["33511-k00"],
            }
        ],
        {},
    )
    (archive / "33128-g31.pdf").write_text("pdf")
    feed.record_spec_changes(config)

    assert [event["kind"] for event in feed.recent_events(config)] == [
        "spec.new_pdf",
        "scas.new_document",
    ]
    assert [event["kind"] for event in feed.recent_events(config, kind="scas.new_document")] == [
        "scas.new_document"
    ]
    assert feed.recent_events(config, source="scas")[0]["kind"] == "scas.new_document"
    assert feed.recent_events(config, severity="warn") == []
    assert feed.recent_events(config, q="33128-g31")[0]["kind"] == "spec.new_pdf"
    assert len(feed.recent_events(config, limit=1)) == 1


def login(client):
    with client.session_transaction() as sess:
        sess["operator"] = True
        sess["csrf"] = "test-csrf"
    return "test-csrf"


def refresh(client, next_url=None):
    data = {"_csrf": login(client)}
    if next_url:
        data["next"] = next_url
    return client.post("/changes/refresh", data=data)


def test_page_get_refresh_and_json(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "33128-g30.pdf").write_text("pdf")
    config = make_config(tmp_path, archive=archive)
    app = create_app(config)
    client = app.test_client()

    response = client.get("/changes")
    assert response.status_code == 200
    assert "Changes" in response.get_data(as_text=True)
    assert "No events yet." in response.get_data(as_text=True)

    # The first refresh establishes the baseline and records nothing.
    assert refresh(client).status_code == 302
    assert feed.recent_events(config) == []

    (archive / "33511-k00.pdf").write_text("pdf")
    assert refresh(client).status_code == 302

    body = client.get("/changes").get_data(as_text=True)
    assert "33511-k00.pdf" in body
    assert "spec.new_pdf" in body

    data = client.get("/changes/data").get_json()
    assert len(data) == 1
    assert data[0]["kind"] == "spec.new_pdf"
    assert client.get("/changes/data?kind=job.failed").get_json() == []


def test_format_events(tmp_path):
    config = make_config(tmp_path)
    events = feed.record_job_results(
        config,
        [
            {
                "name": "scas",
                "status": "ok",
                "new_documents": ["33511-k00"],
            }
        ],
        {},
    )

    text = feed.format_events(events)

    assert "New SCAS document 33511-k00" in text
    assert "[info]" in text
    assert feed.format_events([]) == "No changes."


def test_refresh_requires_operator_and_csrf(tmp_path):
    config = make_config(tmp_path)
    client = create_app(config).test_client()
    response = client.post("/changes/refresh", data={"_csrf": "x"})
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]

    with client.session_transaction() as sess:
        sess["operator"] = True
        sess["csrf"] = "csrf"
    assert client.post("/changes/refresh", data={"_csrf": "bad"}).status_code == 400
    assert client.post("/changes/refresh", data={"_csrf": "csrf"}).status_code == 302


def test_feed_filters_dates_pagination_and_exports(tmp_path):
    config = make_config(tmp_path)
    feed.record_events(config, [
        feed.make_event(
            key="a", kind="job.failed", source="jobs", severity="error",
            title='Boom, "very" bad', detail="line1\nline2",
            created_at="2026-12-10T01:00:00+00:00",
        ),
        feed.make_event(
            key="b", kind="spec.new_pdf", source="spec", severity="info",
            title="New PDF", subject="33.511",
            created_at="2026-12-12T01:00:00+00:00",
        ),
        feed.make_event(
            key="c", kind="action.ok", source="actions", severity="info",
            title="Action ok",
            created_at="2026-12-14T01:00:00+00:00",
        ),
    ])
    client = create_app(config).test_client()

    # Date range (inclusive local dates) and search filter.
    data = client.get("/changes/data?from=2026-12-12&to=2026-12-12").get_json()
    assert [event["kind"] for event in data] == ["spec.new_pdf"]
    data = client.get("/changes/data?q=Boom").get_json()
    assert [event["kind"] for event in data] == ["job.failed"]

    # Pagination via limit/offset and Load more on the server-rendered page.
    page1 = client.get("/changes?limit=2").get_data(as_text=True)
    assert "Action ok" in page1
    assert "New PDF" in page1
    assert "Boom" not in page1
    assert "Load more" in page1
    assert "offset=2" in page1
    page2 = client.get("/changes?limit=2&offset=2").get_data(as_text=True)
    assert "Boom" in page2
    assert "New PDF" not in page2
    assert [event["kind"] for event in client.get("/changes/data?limit=1&offset=1").get_json()] == ["spec.new_pdf"]

    # Exports preserve filters and quote CSV fields properly.
    response = client.get("/changes/export.csv?kind=job.failed")
    assert response.status_code == 200
    assert response.mimetype == "text/csv"
    assert "attachment" in response.headers.get("Content-Disposition", "")
    rows = list(csv.reader(io.StringIO(response.get_data(as_text=True))))
    assert rows[1][6] == 'Boom, "very" bad'
    exported = client.get("/changes/export.json?from=2026-12-12&to=2026-12-14").get_json()
    assert [event["key"] for event in exported] == ["c", "b"]
    assert "Content-Disposition" in client.get("/changes/export.json").headers

    # Filter parameters persist across pagination and exports.
    body = client.get("/changes?kind=spec.new_pdf&q=PDF").get_data(as_text=True)
    assert "Clear filters" in body
    assert "export.csv?kind=spec.new_pdf&amp;q=PDF" in body
    assert "export.json?kind=spec.new_pdf&amp;q=PDF" in body


def test_feed_refresh_button_only_for_operator_with_csrf(tmp_path):
    config = make_config(tmp_path)
    body = create_app(config).test_client().get("/changes").get_data(as_text=True)
    assert 'action="/changes/refresh"' not in body

    client = create_app(config).test_client()
    with client.session_transaction() as sess:
        sess["operator"] = True
        sess["csrf"] = "csrf"
    body = client.get("/changes").get_data(as_text=True)
    assert 'action="/changes/refresh"' in body
    assert 'name="_csrf" value="csrf"' in body
