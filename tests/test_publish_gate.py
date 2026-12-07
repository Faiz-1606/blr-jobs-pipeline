"""Tests for the gate that stands between a run and the public `data` branch.

This is the one piece of Phase 2 whose failure mode is irreversible. A bug in
the workflow costs a missed day; a bug here publishes other people's contact
details, or the maintainer's own, into a public git history that cannot be
un-published -- GitHub keeps unreachable objects, forks and archives keep copies,
and a force-push does not recall any of them.

So the gate is tested from the outside, as the publish script calls it: build a
staging tree, run `check`, assert on what it refuses and on the reason given.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

# scripts/ is deliberately not a package -- the scripts are entry points, not
# library code. Loading this one by path keeps it that way while still letting
# the gate be tested rather than merely being run.
_spec = importlib.util.spec_from_file_location(
    "check_publishable", REPO / "scripts" / "check_publishable.py"
)
assert _spec and _spec.loader
gate = importlib.util.module_from_spec(_spec)
sys.modules["check_publishable"] = gate
_spec.loader.exec_module(gate)

RUN = "raw/source=greenhouse/company=groww/dt=2026-12-07/run_id=20261207T004712Z-aa11bb"

CONTACT = "someone@example.com"


def _write(stage: Path, rel: str, body: str) -> Path:
    path = stage / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def valid_tree(stage: Path, *, postings: int = 9, status: str = "success") -> Path:
    """A staging tree shaped like one the publish script builds."""
    _write(
        stage,
        f"{RUN}/_manifest.json",
        json.dumps(
            {
                "run_id": "20261207T004712Z-aa11bb",
                "source": "greenhouse",
                "company_id": "groww",
                "dt": "2026-12-07",
                "pages": [
                    {
                        "file": "page-0001.json.gz",
                        "url": "https://boards-api.greenhouse.io/v1/boards/groww/jobs",
                        "sha256": "0" * 64,
                        "bytes_raw": 12345,
                    }
                ],
            }
        ),
    )
    _write(
        stage,
        f"{RUN}/_fetch_runs.jsonl",
        json.dumps(
            {
                "run_id": "20261207T004712Z-aa11bb",
                "source": "greenhouse",
                "company_id": "groww",
                "status": status,
                "n_postings": postings,
                "dt": "2026-12-07",
            }
        )
        + "\n",
    )
    _write(stage, "reports/run_2026-12-07.md", "# Run report 2026-12-07\n\n- run_id: `x`\n")
    _write(stage, "README.md", "# data branch\n")
    _write(stage, ".gitattributes", "* -text\n")
    return stage


def check(stage: Path, contact: str | None = None, max_bytes: int | None = None) -> list[str]:
    return gate.check(stage, max_bytes or gate.DEFAULT_MAX_BYTES, contact)


# -- the happy path ---------------------------------------------------------


def test_a_provenance_tree_passes(tmp_path):
    assert check(valid_tree(tmp_path)) == []


def test_it_passes_with_the_contact_configured(tmp_path):
    """The gate must not flag a clean tree just because it knows the address."""
    assert check(valid_tree(tmp_path), contact=CONTACT) == []


# -- payload must never be published ---------------------------------------


def test_a_gzipped_page_is_refused(tmp_path):
    """The exact mistake this gate exists to stop (D-032)."""
    stage = valid_tree(tmp_path)
    (stage / RUN / "page-0001.json.gz").write_bytes(b"\x1f\x8b not really gzip")
    problems = check(stage)
    assert len(problems) == 1
    assert "page-0001.json.gz" in problems[0]
    assert "provenance only" in problems[0]


def test_an_unzipped_page_is_also_refused(tmp_path):
    """Payload is refused by name, not only by compression."""
    stage = valid_tree(tmp_path)
    _write(stage, f"{RUN}/page-0002.json", '[{"title": "Data Engineer"}]')
    assert any("page-0002.json" in p for p in check(stage))


def test_a_parquet_or_duckdb_file_is_refused(tmp_path):
    stage = valid_tree(tmp_path)
    _write(stage, "raw/everything.parquet", "x")
    _write(stage, "warehouse.duckdb", "x")
    problems = check(stage)
    assert any("everything.parquet" in p for p in problems)
    assert any("warehouse.duckdb" in p for p in problems)


# -- unknown things stop the publish, they are not skipped ------------------


def test_an_unrecognised_path_is_refused_rather_than_ignored(tmp_path):
    """A silent skip is how a corpus quietly becomes incomplete.

    The failure that matters is not "a stray file got published", it is "a file
    we did not recognise was dropped and nobody noticed". So the gate refuses
    the whole publish instead of filtering.
    """
    stage = valid_tree(tmp_path)
    _write(stage, "notes.txt", "a stray file")
    problems = check(stage)
    assert any("notes.txt" in p and "allowlist" in p for p in problems)


def test_a_provenance_file_outside_the_partition_layout_is_refused(tmp_path):
    stage = valid_tree(tmp_path)
    _write(stage, "raw/_manifest.json", "{}")
    assert any("raw/_manifest.json" in p for p in check(stage))


def test_an_empty_tree_is_refused(tmp_path):
    assert check(tmp_path) == ["staging directory is empty: there is nothing to publish"]


# -- content scanning ------------------------------------------------------


def test_an_email_in_a_manifest_is_refused(tmp_path):
    stage = valid_tree(tmp_path)
    path = stage / RUN / "_manifest.json"
    path.write_text(path.read_text(encoding="utf-8") + "\nrecruiter: hr@example.com\n", "utf-8")
    problems = check(stage)
    assert any("_manifest.json" in p and "1 email address" in p for p in problems)


def test_the_configured_contact_address_is_refused(tmp_path):
    """D-030: the address goes in the request header and nowhere else."""
    stage = valid_tree(tmp_path)
    _write(stage, "reports/run_2026-12-07.md", f"# Run report\n\n- user-agent: {CONTACT}\n")
    problems = check(stage, contact=CONTACT)
    assert any("the configured contact address" in p for p in problems)


def test_the_local_part_alone_is_refused(tmp_path):
    """The leak that a full-address check misses.

    `contact: someone` is not an email address and no email regex matches it,
    but it names the mailbox just as effectively once the domain is known -- and
    the domain is in the project's own documentation.
    """
    stage = valid_tree(tmp_path)
    _write(stage, "reports/run_2026-12-07.md", "# Run report\n\n- maintainer: someone\n")
    problems = check(stage, contact=CONTACT)
    assert any("the local part of the contact address" in p for p in problems)
    assert not any("email address(es)" in p for p in problems), "this is not email-shaped"


def test_a_short_local_part_is_not_used_as_a_needle(tmp_path):
    """`a@example.com` would otherwise make the gate refuse every file with an 'a'."""
    stage = valid_tree(tmp_path)
    assert check(stage, contact="a@example.com") == []


def test_the_published_user_agent_passes_the_gate(tmp_path):
    """The regression that produced D-033.

    The gate's first ever run refused this project's own run report, because the
    redacted user-agent read `f...@example.com` and that matches an email regex.
    The fix was to stop publishing an address-shaped string at all, so the gate
    needs no exemption -- which is the only reason this test can exist.
    """
    from jobpipe.config import Politeness, Settings

    settings = Settings(
        contact_email=CONTACT,
        storage_backend="local",
        local_raw_root=Path("data/raw"),
        s3_bucket=None,
        aws_region="ap-south-1",
        duckdb_path=Path("data/warehouse.duckdb"),
        politeness=Politeness(),
    )
    stage = valid_tree(tmp_path)
    _write(
        stage,
        "reports/run_2026-12-07.md",
        f"# Run report\n\n- user-agent: `{settings.user_agent_redacted}`\n",
    )
    assert check(stage, contact=CONTACT) == []


def test_the_gate_never_writes_the_address_it_found(tmp_path, capsys, monkeypatch):
    """A refusal message is itself published, into a public CI log."""
    stage = valid_tree(tmp_path)
    _write(stage, "reports/run_2026-12-07.md", f"# Run report\n\n- contact: {CONTACT}\n")
    monkeypatch.setenv("JOBPIPE_CONTACT_EMAIL", CONTACT)
    monkeypatch.setattr(sys, "argv", ["check_publishable.py", str(stage)])

    assert gate.main() == 1
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "REFUSING TO PUBLISH" in output
    assert CONTACT not in output
    assert "someone" not in output
    assert "example.com" not in output


# -- the size ceiling ------------------------------------------------------


def test_the_byte_ceiling_catches_payload_that_slipped_past_the_name_checks(tmp_path):
    """Belt and braces: a payload file named something unexpected still trips this."""
    stage = valid_tree(tmp_path)
    _write(stage, f"{RUN}/_fetch_runs.jsonl", "x" * 5000)
    problems = check(stage, max_bytes=1000)
    assert any("over the 1,000-byte ceiling" in p for p in problems)


# -- the commit message is derived, not asserted ---------------------------


def test_the_commit_message_counts_come_from_the_fetch_logs(tmp_path):
    stage = valid_tree(tmp_path, postings=9, status="success")
    _write(
        stage,
        "raw/source=lever/company=meesho/dt=2026-12-07/run_id=20261207T004712Z-aa11bb/"
        "_fetch_runs.jsonl",
        json.dumps({"run_id": "20261207T004712Z-aa11bb", "status": "failed", "n_postings": 0})
        + "\n",
    )
    message = gate.commit_message(stage, "2026-12-07")
    assert message.startswith("data(2026-12-07): 2 boards, 1 success, 9 postings")
    assert "success=1 partial=0 failed=1" in message
    assert "20261207T004712Z-aa11bb" in message


def test_a_null_posting_count_does_not_crash_the_message(tmp_path):
    """`n_postings` is null on a failed fetch, and a failed fetch is the normal case."""
    stage = valid_tree(tmp_path)
    _write(
        stage,
        f"{RUN}/_fetch_runs.jsonl",
        json.dumps({"run_id": "r", "status": "failed", "n_postings": None}) + "\n",
    )
    assert "0 postings" in gate.commit_message(stage, "2026-12-07")


def test_the_workflow_run_url_is_recorded_when_ci_provides_one(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBPIPE_RUN_URL", "https://github.com/o/r/actions/runs/1")
    assert "actions/runs/1" in gate.commit_message(valid_tree(tmp_path), "2026-12-07")


@pytest.mark.parametrize("name", ["_manifest.json", "_fetch_runs.jsonl"])
def test_both_provenance_files_are_allowed_at_the_partition_path(tmp_path, name):
    stage = tmp_path
    _write(stage, f"{RUN}/{name}", "{}\n" if name.endswith(".json") else "{}\n")
    assert check(stage) == []
