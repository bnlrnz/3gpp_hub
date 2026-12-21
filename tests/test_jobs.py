import sys
from pathlib import Path

import pytest

from hub.config import load
from hub.jobs import JobBusy, JobRunner


def make_config(tmp_path: Path, body: str):
    path = tmp_path / "config.toml"
    path.write_text(body)
    return load(path)


def test_command_job_records_success(tmp_path):
    config = make_config(tmp_path, f"""
[state]
dir = "state"

[jobs.hello]
type = "command"
command = ["{sys.executable}", "-c", "print('hello hub')"]
""")
    status = JobRunner(config).run("hello")
    assert status["status"] == "ok"
    assert "hello hub" in status["output"]
    assert status["duration_s"] is not None


def test_command_job_records_failure(tmp_path):
    config = make_config(tmp_path, f"""
[state]
dir = "state"

[jobs.boom]
type = "command"
command = ["{sys.executable}", "-c", "import sys; sys.exit(4)"]
""")
    status = JobRunner(config).run("boom")
    assert status["status"] == "failed"
    assert "exited with 4" in status["error"]


def test_command_job_reports_timeout_with_output_tail(tmp_path):
    config = make_config(tmp_path, f"""
[state]
dir = "state"

[jobs.slow]
type = "command"
timeout = 1
command = ["{sys.executable}", "-c", "import time; print('partial progress', flush=True); time.sleep(5)"]
""")
    status = JobRunner(config).run("slow")
    assert status["status"] == "failed"
    assert "timed out after 1s" in status["error"]
    assert "partial progress" in status["error"]


def test_command_job_reports_signal_name(tmp_path):
    config = make_config(tmp_path, f"""
[state]
dir = "state"

[jobs.signal]
type = "command"
command = ["{sys.executable}", "-c", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"]
""")
    status = JobRunner(config).run("signal")
    assert status["status"] == "failed"
    assert "was killed by SIGTERM (15)" in status["error"]
    assert "timeout: 3600s" in status["error"]


def test_scas_failure_names_failed_step(tmp_path):
    downloader, processor, scas_list = _fake_scas(
        tmp_path, "import sys\nprint('processor log')\nsys.exit(2)\n"
    )
    config = make_config(tmp_path, f"""
[state]
dir = "state"

[jobs.scas]
type = "scas"
downloader = "{downloader}"
processor = "{processor}"
scas_list = "{scas_list}"
""")
    status = JobRunner(config).run("scas")
    assert status["status"] == "failed"
    assert "processor.py exited with 2" in status["error"]
    assert "processor log" in status["error"]


def test_job_busy_when_lock_held(tmp_path):
    config = make_config(tmp_path, f"""
[state]
dir = "state"

[jobs.slow]
type = "command"
command = ["{sys.executable}", "-c", "import time; time.sleep(5)"]
""")
    runner = JobRunner(config)
    import fcntl

    lock_path = runner.jobs_dir / "slow.lock"
    with open(lock_path, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(JobBusy):
            runner.run("slow")


def _fake_scas(tmp_path: Path, processor_body: str):
    downloader = tmp_path / "downloader.py"
    downloader.write_text("import sys\n")
    processor = tmp_path / "processor.py"
    processor.write_text(processor_body)
    scas_list = tmp_path / "scas_list.txt"
    scas_list.write_text("33.511\n")
    return downloader, processor, scas_list


VALID_PROCESSOR = """
import sqlite3
con = sqlite3.connect("scas.db")
con.execute("CREATE TABLE IF NOT EXISTS doc(doc_id PRIMARY KEY)")
con.execute("CREATE TABLE IF NOT EXISTS test(test_id PRIMARY KEY)")
con.execute("CREATE TABLE IF NOT EXISTS test_to_doc(doc_id, test_id)")
con.execute("INSERT OR IGNORE INTO doc VALUES('33511-h00')")
con.commit()
"""


def test_scas_job_builds_database(tmp_path):
    downloader, processor, scas_list = _fake_scas(tmp_path, VALID_PROCESSOR)
    config = make_config(tmp_path, f"""
[state]
dir = "state"

[jobs.scas]
type = "scas"
downloader = "{downloader}"
processor = "{processor}"
scas_list = "{scas_list}"
""")
    status = JobRunner(config).run("scas")
    assert status["status"] == "ok", status
    assert status["new_documents"] == []
    database = tmp_path / "state" / "scas" / "scas.db"
    assert database.is_file()


SECOND_PROCESSOR = """
import sqlite3
con = sqlite3.connect("scas.db")
con.execute("CREATE TABLE IF NOT EXISTS doc(doc_id PRIMARY KEY)")
con.execute("CREATE TABLE IF NOT EXISTS test(test_id PRIMARY KEY)")
con.execute("CREATE TABLE IF NOT EXISTS test_to_doc(doc_id, test_id)")
con.execute("INSERT OR IGNORE INTO doc VALUES('33511-h00')")
con.execute("INSERT OR IGNORE INTO doc VALUES('33511-k00')")
con.commit()
"""


def test_scas_job_reports_only_new_documents(tmp_path):
    downloader, processor, scas_list = _fake_scas(tmp_path, VALID_PROCESSOR)
    config = make_config(tmp_path, f"""
[state]
dir = "state"

[jobs.scas]
type = "scas"
downloader = "{downloader}"
processor = "{processor}"
scas_list = "{scas_list}"
""")
    runner = JobRunner(config)
    assert runner.run("scas")["new_documents"] == []
    processor.write_text(SECOND_PROCESSOR)
    assert runner.run("scas")["new_documents"] == ["33511-k00"]
    assert runner.run("scas")["new_documents"] == []


def test_scas_job_accepts_log_written_by_processor(tmp_path):
    processor_body = VALID_PROCESSOR + "\nopen('update.log', 'w').write('ok')\n"
    downloader, processor, scas_list = _fake_scas(tmp_path, processor_body)
    config = make_config(tmp_path, f"""
[state]
dir = "state"

[jobs.scas]
type = "scas"
downloader = "{downloader}"
processor = "{processor}"
scas_list = "{scas_list}"
""")
    status = JobRunner(config).run("scas")
    assert status["status"] == "ok", status
    assert (tmp_path / "state" / "scas" / "update.log").read_text() == "ok"


def test_scas_job_runs_etsi_ingest(tmp_path):
    import sqlite3

    downloader, processor, scas_list = _fake_scas(tmp_path, VALID_PROCESSOR)
    marker = tmp_path / "etsi_args.txt"
    etsi = tmp_path / "etsi_ingest.py"
    etsi.write_text(f"""
import pathlib, sqlite3, sys
args = sys.argv[1:]
pathlib.Path({str(marker)!r}).write_text(repr(args))
db = args[args.index("--db") + 1]
con = sqlite3.connect(db)
con.execute("CREATE TABLE IF NOT EXISTS doc(doc_id PRIMARY KEY)")
con.execute("INSERT OR IGNORE INTO doc VALUES('NFV-SEC-028-5.1.1')")
con.commit()
""")
    config = make_config(tmp_path, f"""
[state]
dir = "state"

[jobs.scas]
type = "scas"
downloader = "{downloader}"
processor = "{processor}"
scas_list = "{scas_list}"
etsi_ingest = "{etsi}"
etsi_python = "{sys.executable}"
""")
    status = JobRunner(config).run("scas")
    assert status["status"] == "ok", status
    args = eval(marker.read_text())
    assert args[0] == "--db"
    assert args[1] == str(tmp_path / "state" / "scas" / "scas.db")
    assert args[2] == "--cache-dir"
    assert args[3] == str(tmp_path / "state" / "scas" / "etsi")
    con = sqlite3.connect(tmp_path / "state" / "scas" / "scas.db")
    docs = {row[0] for row in con.execute("SELECT doc_id FROM doc")}
    con.close()
    assert {"33511-h00", "NFV-SEC-028-5.1.1"} <= docs


def test_scas_failure_restores_previous_database(tmp_path):
    downloader, processor, scas_list = _fake_scas(
        tmp_path, "import sys\nsys.exit(1)\n"
    )
    workdir = tmp_path / "state" / "scas"
    workdir.mkdir(parents=True)
    database = workdir / "scas.db"
    database.write_bytes(b"previous")

    config = make_config(tmp_path, f"""
[state]
dir = "state"

[jobs.scas]
type = "scas"
downloader = "{downloader}"
processor = "{processor}"
scas_list = "{scas_list}"
""")
    status = JobRunner(config).run("scas")
    assert status["status"] == "failed"
    assert database.read_bytes() == b"previous"
