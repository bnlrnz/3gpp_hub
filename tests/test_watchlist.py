from pathlib import Path

from hub import feed
from hub.config import load


def make_config(tmp_path: Path, watchlist: str):
    path = tmp_path / "config.toml"
    path.write_text(
        """
[state]
dir = "state"

[jobs.ping]
type = "command"
command = ["true"]

"""
        + watchlist
    )
    return load(path)


def event(kind: str, severity: str = "info", subject: str = "") -> dict:
    return {"kind": kind, "severity": severity, "subject": subject}


def test_normalize_spec():
    assert feed.normalize_spec("33.128") == "33.128"
    assert feed.normalize_spec("33128") == "33.128"
    assert feed.normalize_spec("33511") == "33.511"
    assert feed.normalize_spec("33511-k00") == "33.511"
    assert feed.normalize_spec("33128-g30.pdf") == "33.128"
    assert feed.normalize_spec("TS 33.128") == "33.128"
    assert feed.normalize_spec("") == ""


def test_empty_watchlist_matches_everything(tmp_path):
    config = make_config(tmp_path, '[watchlist]\nspecs = []\nscas = []\nkinds = []\n')

    assert feed.matches_watchlist(config, event("scas.new_document", subject="33.511"))
    assert feed.matches_watchlist(config, event("job.failed", "error"))
    assert feed.matches_watchlist(config, event("spec.new_pdf", subject="33.128"))


def test_kind_restriction(tmp_path):
    config = make_config(tmp_path, '[watchlist]\nkinds = ["job.failed"]\n')

    assert feed.matches_watchlist(config, event("job.failed", "error"))
    assert not feed.matches_watchlist(config, event("scas.new_document", subject="33.511"))
    assert not feed.matches_watchlist(config, event("job.recovered"))


def test_scas_subject_filter(tmp_path):
    config = make_config(tmp_path, '[watchlist]\nscas = ["33511"]\n')

    assert feed.matches_watchlist(config, event("scas.new_document", subject="33.511"))
    assert not feed.matches_watchlist(config, event("scas.new_document", subject="33.128"))
    # A non-empty scas list also filters spec document events by the spec list.
    assert not feed.matches_watchlist(config, event("spec.new_pdf", subject="33.128"))


def test_spec_subject_filter(tmp_path):
    config = make_config(tmp_path, '[watchlist]\nspecs = ["33128"]\n')

    assert feed.matches_watchlist(config, event("spec.new_pdf", subject="33.128"))
    assert feed.matches_watchlist(config, event("spec.removed_pdf", "warn", subject="33.128"))
    assert not feed.matches_watchlist(config, event("spec.new_pdf", subject="33.129"))
    assert not feed.matches_watchlist(config, event("scas.new_document", subject="33.128"))


def test_errors_always_match_even_with_subject_filters(tmp_path):
    config = make_config(
        tmp_path, '[watchlist]\nspecs = ["33.128"]\nscas = ["33.511"]\n'
    )

    assert feed.matches_watchlist(config, event("job.failed", "error", subject="33.999"))
    assert feed.matches_watchlist(config, event("job.failed", "error"))
    assert not feed.matches_watchlist(config, event("job.recovered", subject="33.999"))


def test_events_without_subject_match_unless_kind_excluded(tmp_path):
    config = make_config(tmp_path, '[watchlist]\nspecs = ["33.128"]\nscas = ["33.511"]\n')
    assert feed.matches_watchlist(config, event("job.recovered"))
    assert feed.matches_watchlist(config, event("spec.catalog_updated"))

    config = make_config(
        tmp_path,
        '[watchlist]\nspecs = ["33.128"]\nscas = ["33.511"]\nkinds = ["job.failed"]\n',
    )
    assert not feed.matches_watchlist(config, event("job.recovered"))
