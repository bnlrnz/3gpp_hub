import csv
import io
import json
from pathlib import Path

from hub import aisreport
from hub.config import Job, load
from hub.timefmt import format_timestamp
from hub.web import create_app


def make_config(tmp_path: Path, browser: bool = True):
    apps = """
[[apps]]
name = "SCAS Browser"
url = "https://scas.example/"
description = "Browse SCAS"
""" if browser else ""
    path = tmp_path / "config.toml"
    path.write_text(f"""
[state]
dir = "state"
{apps}
[jobs.ping]
type = "command"
command = ["true"]
""")
    return load(path)


def fixture_payload():
    return {
        "generated_at": "2026-12-15T10:00:00+00:00",
        "inputs": {
            "verz_old": "/srv/state/ais/Verzeichnisse.pdf",
            "verz_new": None,
            "new_source": "latest",
            "ais_version": "AIS-N2-2026-04",
        },
        "specs": [
            {
                "key": "TS 33.117",
                "doc_number": "33.117",
                "db_doc_number": "33117",
                "old_ver": "17.0.0",
                "new_ver": "17.1.0",
                "old_doc": "33117-k10",
                "new_doc": "33117-k20",
                "status": "changed",
                "changed": 2,
                "added": 1,
                "removed": 0,
                "unchanged": 40,
            }
        ],
        "refinements": [
            {
                "refinement_id": "AIS-33117-001",
                "doc_number": "33.117",
                "db_doc_number": "33117",
                "section_nr": "4.2.3.2.3",
                "test_name": "TC_SCAS_01",
                "valid_as_of": "2026-04-01",
                "old_ver": "17.0.0",
                "new_ver": "17.1.0",
                "old_doc": "33117-k10",
                "new_doc": "33117-k20",
                "baseline_changed": True,
                "changed_fields": ["text"],
                "verdict": "covered_identical",
                "truncated": True,
                "spans": [
                    {
                        "field": "text",
                        "kind": "replacement",
                        "text": "old wording",
                        "verdict": "covered_identical",
                    }
                ],
            }
        ],
        "non_scas": [],
        "warnings": ["one warning"],
    }


def write_report(config, payload=None, markdown="# AIS report\n\nbody\n"):
    reports = config.state_dir / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    if payload is not None:
        (reports / "latest.json").write_text(json.dumps(payload))
    if markdown is not None:
        (reports / "latest.md").write_text(markdown)
    return reports


def test_no_latest_json_renders_unavailable_page(tmp_path):
    config = make_config(tmp_path)
    response = create_app(config).test_client().get("/ais-report")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "no report" in body.lower()
    assert "ais_report" in body


def test_invalid_latest_json_renders_unavailable_page(tmp_path):
    config = make_config(tmp_path)
    reports = config.state_dir / "reports"
    reports.mkdir(parents=True)
    (reports / "latest.json").write_text("{not json")
    response = create_app(config).test_client().get("/ais-report")
    assert response.status_code == 200
    assert "no report" in response.get_data(as_text=True).lower()


def test_report_page_renders_refinements_and_links(tmp_path):
    config = make_config(tmp_path)
    write_report(config, fixture_payload())
    response = create_app(config).test_client().get("/ais-report")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    # meta line (24-hour local time, not raw ISO)
    assert format_timestamp("2026-12-15T10:00:00+00:00") in body
    assert "2026-12-15T10:00:00+00:00" not in body
    assert "AIS-N2-2026-04" in body
    assert "Verzeichnisse.pdf" in body
    assert "1 warning" in body
    # no top Specs table (covered more comprehensively by the full report)
    assert "<h2>Specs</h2>" not in body
    assert "Old approved" not in body
    assert "Changed/Added/Removed/Unchanged" not in body
    assert "33.117" in body
    assert "17.0.0" in body
    # refinement row: id, verdict, truncated note, browser links (trailing
    # slash on the configured browser URL is stripped)
    assert "AIS-33117-001" in body
    assert '<span class="pill warn">covered_identical</span>' in body
    assert '<span class="pill warn">yes</span>' in body
    assert "truncated" in body
    assert "/33117/33117-k10/33117-k20#4.2.3.2.3" in body
    assert "https://scas.example/33117/33117-k10/33117-k20#4.2.3.2.3" in body
    assert "https://scas.example/33117/33117-k20#4.2.3.2.3" in body
    assert 'href="https://scas.example/33117/33117-k10/33117-k20#4.2.3.2.3" target="_blank"' in body
    assert 'href="https://scas.example/33117/33117-k20#4.2.3.2.3" target="_blank"' in body
    assert "Compare" in body
    assert ">Test<" in body
    # full markdown link
    assert "/ais-report/report.md" in body
    assert "Download Markdown" in body
    # top link to the operation that regenerates the report
    assert 'href="/actions#operation-ais_report"' in body
    assert "Generate new AIS report" in body
    # top-nav entry (base.html) with the AIS section active
    assert 'href="/ais-report"' in body
    assert ">AIS report</a>" in body


def test_report_page_highlights_keep_as_is_and_unchanged_baseline(tmp_path):
    config = make_config(tmp_path)
    payload = fixture_payload()
    refinement = payload["refinements"][0]
    refinement["verdict"] = "still_open"
    refinement["baseline_changed"] = False
    write_report(config, payload)
    body = create_app(config).test_client().get("/ais-report").get_data(as_text=True)
    assert '<span class="pill ok">KEEP_AS_IS</span>' in body
    assert '<span class="pill ok">no</span>' in body
    assert "still_open" not in body


def test_report_chapter2_compare_links_open_in_new_tab(tmp_path):
    config = make_config(tmp_path)
    markdown = (
        "# AIS report\n\n"
        "## 2. SCAS test-case changes per document\n\n"
        "### TS 33.117: 17.0.0 → 17.1.0\n\n"
        "| Status | Section | Test | Changed fields |\n"
        "|---|---|---|---|\n"
        "| changed | 4.2.3.2.3 | TC_SCAS_01 | Purpose |\n"
    )
    write_report(config, fixture_payload(), markdown=markdown)
    body = create_app(config).test_client().get("/ais-report").get_data(as_text=True)
    heading_url = "https://scas.example/33117/33117-k10/33117-k20"
    row_url = f"{heading_url}#4.2.3.2.3"
    assert f'href="{heading_url}" target="_blank"' in body
    assert f'href="{row_url}" target="_blank"' in body


def test_report_page_without_browser_shows_plain_doc_ids(tmp_path):
    config = make_config(tmp_path, browser=False)
    write_report(config, fixture_payload())
    body = create_app(config).test_client().get("/ais-report").get_data(as_text=True)
    assert "AIS-33117-001" in body
    assert "33117-k10" in body
    assert "33117-k20" in body
    assert "/33117/33117-k10/33117-k20" not in body
    assert ">Compare<" not in body


REPORT_MD = (
    "# AIS report\n\n"
    "Intro with **bold** text.\n\n"
    "## Specs\n\n"
    "| Spec | Old | New |\n"
    "|---|---|---|\n"
    "| 33.117 | 17.0.0 | 17.1.0 |\n\n"
    "- one\n- two\n"
)


def test_report_page_renders_full_markdown(tmp_path):
    config = make_config(tmp_path)
    write_report(config, fixture_payload(), markdown=REPORT_MD)
    body = create_app(config).test_client().get("/ais-report").get_data(as_text=True)
    assert "Full report" in body
    assert "download as Markdown" in body
    # leading H1 dropped (template renders the page title); later headings,
    # table and list rendered with heading anchors from the toc extension
    assert '<h2 id="specs">' in body
    assert "<table>" in body
    assert "<td>33.117</td>" in body
    assert "<li>one</li>" in body
    assert "<strong>bold</strong>" in body
    assert "# AIS report" not in body


def test_render_report_markdown_strips_leading_h1_only():
    html = aisreport.render_report_markdown("Title\n=====\n\n# Later\n\nbody\n")
    assert "Title" not in html
    assert ">Later</h1>" in html
    assert aisreport.render_report_markdown("no heading\n") == "<p>no heading</p>"


def test_report_page_without_markdown_shows_refinements_only(tmp_path):
    config = make_config(tmp_path)
    write_report(config, fixture_payload(), markdown=None)
    response = create_app(config).test_client().get("/ais-report")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "AIS-33117-001" in body
    assert "Download Markdown" not in body
    assert "Full report" not in body
    assert "No Markdown report" in body


def test_report_md_serves_file_and_404s_when_missing(tmp_path):
    config = make_config(tmp_path)
    client = create_app(config).test_client()
    assert client.get("/ais-report/report.md").status_code == 404

    write_report(config, fixture_payload())
    response = client.get("/ais-report/report.md")
    assert response.status_code == 200
    assert response.get_data(as_text=True) == "# AIS report\n\nbody\n"
    disposition = response.headers.get("Content-Disposition", "")
    assert "attachment" in disposition
    assert "filename=ais-n2-report.md" in disposition
    assert response.mimetype == "text/markdown"


def test_latest_summary_and_index_tile(tmp_path):
    config = make_config(tmp_path)
    assert aisreport.latest_summary(config) is None

    write_report(config, fixture_payload())
    summary = aisreport.latest_summary(config)
    assert summary is not None
    assert summary["generated_at"] == "2026-12-15T10:00:00+00:00"
    assert summary["verdict_counts"] == {"covered_identical": 1}
    assert summary["refinements_count"] == 1
    assert summary["warnings_count"] == 1

    body = create_app(config).test_client().get("/").get_data(as_text=True)
    assert "/ais-report" in body
    assert format_timestamp("2026-12-15T10:00:00+00:00") in body
    assert "2026-12-15T10:00:00+00:00" not in body
    assert "covered_identical: 1" in body


def test_command_job_without_schedule_defaults_to_manual():
    job = Job(name="ais_report", type="command", command=["true"], timeout=900)
    assert job.schedule == "manual"


def test_example_ais_report_job_and_action_parse(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("""
[state]
dir = "state"

[jobs.ais_report]
type = "command"
command = ["python3", "/opt/scas_doc_processor/nesas_report.py", "--db", "./state/scas/scas.db", "--verz-old", "./state/ais/Verzeichnisse.pdf", "--ais-pdf", "./state/ais/AIS_N2.pdf", "--out", "./state/reports/latest.md", "--json", "./state/reports/latest.json"]
timeout = 900

[actions.ais_report]
label = "Generate AIS report"
type = "job"
job = "ais_report"
confirm = true
timeout = 900
""")
    config = load(path)
    job = config.jobs["ais_report"]
    assert job.type == "command"
    assert job.schedule == "manual"
    assert job.timeout == 900
    assert job.command[1].endswith("nesas_report.py")
    assert "--json" in job.command
    action = config.actions["ais_report"]
    assert action.type == "job"
    assert action.job == "ais_report"
    assert action.confirm is True


def test_report_page_toc_and_verdict_filter_sort(tmp_path):
    config = make_config(tmp_path)
    payload = fixture_payload()
    second = dict(payload["refinements"][0])
    second.update({
        "refinement_id": "AIS-33117-002",
        "test_name": "TC_SCAS_02",
        "verdict": "still_open",
        "baseline_changed": False,
    })
    payload["refinements"].append(second)
    markdown = (
        "# AIS report\n\n"
        "## Specs\n\n"
        "### Detail\n\n"
        "body\n"
    )
    write_report(config, payload, markdown=markdown)
    client = create_app(config).test_client()

    body = client.get("/ais-report").get_data(as_text=True)
    assert 'class="report-toc"' in body
    assert 'href="#specs"' in body
    assert 'href="#detail"' in body
    assert '<h2 id="specs">' in body

    filtered = client.get("/ais-report?verdict=KEEP_AS_IS").get_data(as_text=True)
    assert "AIS-33117-002" in filtered
    assert "AIS-33117-001" not in filtered
    assert "still_open" not in filtered

    sorted_desc = client.get("/ais-report?sort=refinement_id&dir=desc").get_data(as_text=True)
    assert sorted_desc.find("AIS-33117-002") < sorted_desc.find("AIS-33117-001")


def test_refinements_csv_download_quotes_fields(tmp_path):
    config = make_config(tmp_path)
    payload = fixture_payload()
    payload["refinements"][0]["test_name"] = 'TC, "quoted"\nline'
    write_report(config, payload)
    client = create_app(config).test_client()
    response = client.get("/ais-report/refinements.csv")
    assert response.status_code == 200
    assert response.mimetype == "text/csv"
    assert "attachment" in response.headers.get("Content-Disposition", "")
    assert "ais-n2-refinements.csv" in response.headers.get("Content-Disposition", "")
    rows = list(csv.reader(io.StringIO(response.get_data(as_text=True))))
    assert rows[0][0] == "refinement_id"
    record = dict(zip(rows[0], rows[1]))
    assert record["refinement_id"] == "AIS-33117-001"
    assert record["test_name"] == 'TC, "quoted"\nline'
    assert record["verdict"] == "covered_identical"


def test_refinements_csv_404_without_report(tmp_path):
    config = make_config(tmp_path)
    assert create_app(config).test_client().get("/ais-report/refinements.csv").status_code == 404


def test_ais_report_inline_run_button_and_login_link(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("""
[state]
dir = "state"

[auth]
operator_token = "secret"

[jobs.ais_report]
type = "command"
command = ["true"]

[actions.ais_report]
label = "Generate AIS report"
type = "job"
job = "ais_report"
confirm = true
""")
    config = load(path)
    write_report(config, fixture_payload())
    client = create_app(config).test_client()
    body = client.get("/ais-report").get_data(as_text=True)
    assert "Log in to run Generate AIS report" in body
    assert "/login" in body

    with client.session_transaction() as sess:
        sess["operator"] = True
        sess["csrf"] = "csrf-token"
    body = client.get("/ais-report").get_data(as_text=True)
    assert 'action="/actions/ais_report/run"' in body
    assert 'name="_csrf" value="csrf-token"' in body
    assert 'name="next" value="/ais-report"' in body
    assert 'data-confirm="Run Generate AIS report?"' in body
    assert ">Run Generate AIS report</button>" in body
