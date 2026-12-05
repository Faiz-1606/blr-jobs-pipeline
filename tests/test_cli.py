"""CLI smoke tests.

These exist because a field-name typo in the summary printer
(`r.n_invalid` where the field is `r.n_invalid_postings`) reached a real run and
crashed it AFTER all 37 boards had been fetched. Every unit test passed, because
nothing exercised the CLI. The lesson is cheap to encode: run the actual entry
point.
"""

from __future__ import annotations

import json

from typer.testing import CliRunner

from jobpipe.cli import EXIT_DEGRADED, EXIT_OK, EXIT_SYSTEMIC, app

runner = CliRunner()
GH_URL = "https://boards-api.greenhouse.io/v1/boards/groww/jobs?content=true"
HR_URL = "https://boards-api.greenhouse.io/v1/boards/hackerrank/jobs?content=true"

OK_BODY = {
    "jobs": [{"id": 1, "title": "Data Engineer", "absolute_url": "https://x.test/1"}],
    "meta": {"total": 1},
}


def env(tmp_path):
    return {
        "JOBPIPE_CONTACT_EMAIL": "test@example.test",
        "JOBPIPE_LOCAL_RAW_ROOT": str(tmp_path / "raw"),
        # No throttling wait in tests; politeness is tested in test_http.py.
        "JOBPIPE_REQUESTS_PER_SECOND": "1000",
    }


def test_extract_one_company_succeeds(httpx_mock, tmp_path):
    httpx_mock.add_response(
        url=GH_URL,
        json={
            "jobs": [{"id": 1, "title": "Data Engineer", "absolute_url": "https://x.test/1"}],
            "meta": {"total": 1},
        },
    )
    result = runner.invoke(
        app,
        ["extract", "--date", "2026-12-04", "--company", "groww", "--no-report"],
        env=env(tmp_path),
    )
    assert result.exit_code == EXIT_OK, result.output
    assert "success=1" in result.output
    assert "postings=1" in result.output


def test_summary_line_renders_every_field_it_references(httpx_mock, tmp_path):
    """The exact bug this file was written for: invalid rows and drifted fields
    both take the rarely-hit branches of the summary printer."""
    httpx_mock.add_response(
        url=GH_URL,
        json={
            "jobs": [
                {"id": 1, "title": "Ok", "absolute_url": "https://x.test/1", "surprise": 1},
                {"id": 2, "title": "No URL"},
            ],
            "meta": {"total": 2},
        },
    )
    result = runner.invoke(
        app,
        ["extract", "--date", "2026-12-04", "--company", "groww", "--no-report"],
        env=env(tmp_path),
    )
    # One company, status `partial` -> zero successes -> systemic, not degraded.
    assert result.exit_code == EXIT_SYSTEMIC, result.output
    assert "invalid=1" in result.output
    assert "new_fields=surprise" in result.output


def test_total_failure_exits_systemic(httpx_mock, tmp_path):
    # 404 rather than 503: not retryable, so no backoff sleeps. The retry path
    # itself is covered with a fake clock in test_http.py.
    httpx_mock.add_response(url=GH_URL, status_code=404)
    result = runner.invoke(
        app,
        ["extract", "--date", "2026-12-04", "--company", "groww", "--no-report"],
        env=env(tmp_path),
    )
    assert result.exit_code == EXIT_SYSTEMIC
    assert "no company fetched successfully" in result.output


def test_unknown_company_is_systemic_not_a_silent_success(tmp_path):
    result = runner.invoke(
        app,
        ["extract", "--date", "2026-12-04", "--company", "not-a-company", "--no-report"],
        env=env(tmp_path),
    )
    assert result.exit_code == EXIT_SYSTEMIC
    assert "No companies matched" in result.output


def test_bad_date_is_rejected_before_any_request(tmp_path):
    """A typo'd date would otherwise create a junk partition that looks real."""
    result = runner.invoke(
        app,
        ["extract", "--date", "04-12-2026", "--company", "groww", "--no-report"],
        env=env(tmp_path),
    )
    assert result.exit_code != EXIT_OK
    assert not (tmp_path / "raw").exists()


def test_missing_contact_email_refuses_to_run(tmp_path):
    """D-016: no anonymous traffic, ever."""
    result = runner.invoke(
        app,
        ["extract", "--date", "2026-12-04", "--company", "groww", "--no-report"],
        env={"JOBPIPE_CONTACT_EMAIL": "", "JOBPIPE_LOCAL_RAW_ROOT": str(tmp_path / "raw")},
    )
    assert result.exit_code != EXIT_OK
    assert "JOBPIPE_CONTACT_EMAIL" in str(result.exception) + result.output


def test_report_is_written_and_names_the_failures(httpx_mock, tmp_path, monkeypatch):
    httpx_mock.add_response(
        url=GH_URL,
        json={
            "jobs": [{"id": 1, "title": "Ok", "absolute_url": "https://x.test/1"}],
            "meta": {"total": 1},
        },
    )
    import jobpipe.cli as cli

    monkeypatch.setattr(cli, "REPO_ROOT", tmp_path)
    result = runner.invoke(
        app, ["extract", "--date", "2026-12-04", "--company", "groww"], env=env(tmp_path)
    )
    assert result.exit_code == EXIT_OK, result.output
    report = tmp_path / "reports" / "run_2026-12-04.md"
    assert report.exists()
    text = report.read_text(encoding="utf-8")
    assert "# Run report 2026-12-04" in text
    assert "groww" in text


def test_fetch_log_is_landed_for_every_company(httpx_mock, tmp_path):
    httpx_mock.add_response(
        url=GH_URL,
        json={
            "jobs": [{"id": 1, "title": "Ok", "absolute_url": "https://x.test/1"}],
            "meta": {"total": 1},
        },
    )
    runner.invoke(
        app,
        ["extract", "--date", "2026-12-04", "--company", "groww", "--no-report"],
        env=env(tmp_path),
    )
    logs = list((tmp_path / "raw").rglob("_fetch_runs.jsonl"))
    assert len(logs) == 1
    rec = json.loads(logs[0].read_text(encoding="utf-8").strip())
    assert rec["company_id"] == "groww"
    assert rec["status"] == "success"


def test_a_partial_run_is_degraded_not_systemic(httpx_mock, tmp_path):
    """Two companies, one dead: the pipeline worked, the data is thin. That is
    exit 1, and it is the case the 80% threshold exists to catch (D-023)."""
    httpx_mock.add_response(url=GH_URL, json=OK_BODY)
    httpx_mock.add_response(url=HR_URL, status_code=404)
    result = runner.invoke(
        app,
        [
            "extract",
            "--date",
            "2026-12-04",
            "--company",
            "groww",
            "--company",
            "hackerrank",
            "--no-report",
        ],
        env=env(tmp_path),
    )
    assert result.exit_code == EXIT_DEGRADED, result.output
    assert "success=1" in result.output
    assert "failed=1" in result.output
    assert "DEGRADED" in result.output


def test_a_failing_company_does_not_stop_the_others(httpx_mock, tmp_path):
    """The whole reason run_extraction swallows exceptions per company."""
    httpx_mock.add_response(url=HR_URL, status_code=404)
    httpx_mock.add_response(url=GH_URL, json=OK_BODY)
    result = runner.invoke(
        app,
        [
            "extract",
            "--date",
            "2026-12-04",
            "--company",
            "hackerrank",
            "--company",
            "groww",
            "--no-report",
        ],
        env=env(tmp_path),
    )
    assert "postings=1" in result.output
    logs = sorted(
        p.parent.parent.parent.name for p in (tmp_path / "raw").rglob("_fetch_runs.jsonl")
    )
    assert logs == ["company=groww", "company=hackerrank"]
