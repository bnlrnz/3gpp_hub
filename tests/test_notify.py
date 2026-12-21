from hub.notify import format_digest


def test_digest_error_summary_keeps_exception_line():
    body = format_digest([
        {
            "name": "scas_update",
            "status": "failed",
            "duration_s": 12.3,
            "error": (
                "etsi_ingest.py exited with 1:\n"
                "Traceback (most recent call last):\n"
                '  File "etsi_ingest.py", line 92, in fetch_bytes\n'
                "TimeoutError: The read operation timed out"
            ),
        }
    ])
    assert "scas_update: failed (12.3s)" in body
    assert "etsi_ingest.py exited with 1: TimeoutError: The read operation timed out" in body
    assert "Traceback" not in body


def test_digest_error_summary_single_line():
    body = format_digest([
        {"name": "boom", "status": "failed", "error": "python3 exited with 4:"}
    ])
    assert "error: python3 exited with 4:" in body
