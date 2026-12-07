"""jobpipe command line.

    jobpipe extract --date 2026-12-04 [--company meesho] [--source lever]

One `run_id` is generated per invocation and shared by every company in it. That
is what makes a re-run idempotent downstream: the loader deletes and re-inserts
by `run_id`, so running the same date twice produces two complete, independent
runs rather than a half-merged mess (D-003).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import typer

from jobpipe.config import REPO_ROOT, load_settings
from jobpipe.extractors import REGISTRY, load_companies, run_extraction
from jobpipe.http import PoliteClient
from jobpipe.ops import FetchRun, write_fetch_log
from jobpipe.storage import LocalRawStore, new_run_id

app = typer.Typer(
    add_completion=False,
    help="Collect job postings from public ATS APIs and careers pages.",
    no_args_is_help=True,
)

# Exit codes, because CI needs to tell these apart (D-023).
EXIT_OK = 0
EXIT_DEGRADED = 1  # ran, but too many companies failed
EXIT_SYSTEMIC = 2  # nothing succeeded at all


@app.callback()
def main() -> None:
    """Declared so typer keeps subcommand dispatch.

    With exactly one registered command typer promotes it to the root and
    `jobpipe extract` becomes "unexpected extra argument". `load` arrives in
    Phase 4 and `scrape` in Phase 3, so subcommands are the right shape; this
    keeps the CLI stable until they land.
    """


@app.command()
def extract(
    run_date: str = typer.Option(
        None, "--date", help="Observation date, YYYY-MM-DD. Defaults to today (UTC)."
    ),
    company: list[str] = typer.Option(
        None, "--company", help="Only these company_ids. Repeatable."
    ),
    source: str = typer.Option(None, "--source", help="Only this ats (greenhouse, lever, ashby)."),
    min_success_rate: float = typer.Option(
        0.80,
        "--min-success-rate",
        help="Exit 1 if the share of successful fetches falls below this.",
    ),
    report: bool = typer.Option(True, help="Write reports/run_<date>.md."),
) -> None:
    """Fetch every configured board and land the responses in the raw zone."""
    settings = load_settings()
    # UTC, explicitly. `date.today()` is the LOCAL date, which on this laptop is
    # IST and on a GitHub runner is UTC -- so the same command would have
    # produced different `dt` partitions in the two places, and between 18:30
    # and 00:00 UTC the laptop would have landed a run under tomorrow's date.
    # The partition key has to mean one thing everywhere. See D-036.
    dt = run_date or datetime.now(UTC).date().isoformat()
    # Validate early: a typo'd date would silently create a junk partition.
    datetime.strptime(dt, "%Y-%m-%d")

    run_id = new_run_id()
    store = LocalRawStore(settings.local_raw_root)

    companies = load_companies(ats=source)
    if company:
        wanted = {c.strip() for c in company}
        companies = [c for c in companies if c.company_id in wanted]
    # careers_page companies are handled by the Playwright scrapers (Phase 3);
    # skip them here rather than recording 37 spurious failures.
    runnable = [c for c in companies if c.ats in REGISTRY]
    skipped = [c for c in companies if c.ats not in REGISTRY]

    if not runnable:
        typer.echo("No companies matched. Nothing to do.", err=True)
        raise typer.Exit(EXIT_SYSTEMIC)

    typer.echo(f"run_id={run_id}  dt={dt}  companies={len(runnable)}")
    typer.echo(f"user-agent: {settings.user_agent_redacted}")
    if skipped:
        typer.echo(f"skipped (no extractor yet): {', '.join(c.company_id for c in skipped)}")
    typer.echo("")

    records: list[FetchRun] = []
    with PoliteClient(settings.user_agent, settings.politeness) as client:
        # Grouped by source so the per-host throttle paces each API independently
        # rather than interleaving and making every request wait.
        for ats in sorted({c.ats for c in runnable}):
            spec = REGISTRY[ats]
            for c in [x for x in runnable if x.ats == ats]:
                record = run_extraction(
                    client=client,
                    store=store,
                    company=c,
                    dt=dt,
                    run_id=run_id,
                    extractor=spec.fn,
                    parser_version=spec.parser_version,
                )
                write_fetch_log(store, record)
                records.append(record)
                _echo_record(record)

    typer.echo("")
    counts = {s: sum(1 for r in records if r.status == s) for s in ("success", "partial", "failed")}
    postings = sum(r.n_postings for r in records)
    stored = _stored_bytes(store, dt, run_id)
    typer.echo(
        f"success={counts['success']} partial={counts['partial']} failed={counts['failed']}  "
        f"postings={postings:,}  landed={stored / 1e6:.2f} MB"
    )

    if report:
        path = _write_report(dt, run_id, records, stored, settings.user_agent_redacted)
        typer.echo(f"report: {path.relative_to(REPO_ROOT)}")

    ok = counts["success"]
    if ok == 0:
        typer.echo("FAILED: no company fetched successfully.", err=True)
        raise typer.Exit(EXIT_SYSTEMIC)
    rate = ok / len(records)
    if rate < min_success_rate:
        typer.echo(
            f"DEGRADED: success rate {rate:.0%} is below --min-success-rate "
            f"{min_success_rate:.0%}.",
            err=True,
        )
        raise typer.Exit(EXIT_DEGRADED)


def _echo_record(r: FetchRun) -> None:
    mark = {"success": "ok  ", "partial": "PART", "failed": "FAIL"}[r.status]
    extra = ""
    if r.n_invalid_postings:
        extra += f" invalid={r.n_invalid_postings}"
    if r.unknown_fields:
        extra += f" new_fields={','.join(r.unknown_fields[:4])}"
    if r.error:
        extra += f" :: {r.error[:70]}"
    typer.echo(
        f"{mark} {r.source:<11}{r.company_id:<14}{r.n_postings:>5} postings  "
        f"{r.duration_ms:>6} ms  http={r.http_status}{extra}"
    )


def _stored_bytes(store: LocalRawStore, dt: str, run_id: str) -> int:
    """Sum the bytes this run actually wrote, by walking its run directories."""
    total = 0
    for path in store.root.glob(f"**/dt={dt}/run_id={run_id}/*"):
        if path.is_file():
            total += path.stat().st_size
    return total


def _write_report(
    dt: str, run_id: str, records: list[FetchRun], stored: int, user_agent: str
) -> Path:
    out = REPO_ROOT / "reports" / f"run_{dt}.md"
    out.parent.mkdir(parents=True, exist_ok=True)

    by_source: dict[str, list[FetchRun]] = {}
    for r in records:
        by_source.setdefault(r.source, []).append(r)

    lines = [
        f"# Run report {dt}",
        "",
        f"- run_id: `{run_id}`",
        f"- generated: {datetime.now(UTC).isoformat()}",
        f"- user-agent: `{user_agent}`",
        f"- raw landed this run: {stored / 1e6:.2f} MB gzipped",
        "",
        "## Per source",
        "",
        "| source | companies | success | partial | failed | postings |",
        "|---|---|---|---|---|---|",
    ]
    for src, rs in sorted(by_source.items()):
        lines.append(
            f"| {src} | {len(rs)} "
            f"| {sum(1 for r in rs if r.status == 'success')} "
            f"| {sum(1 for r in rs if r.status == 'partial')} "
            f"| {sum(1 for r in rs if r.status == 'failed')} "
            f"| {sum(r.n_postings for r in rs):,} |"
        )

    lines += [
        "",
        "## Per company",
        "",
        "| company | source | status | postings | ms | note |",
        "|---|---|---|---|---|---|",
    ]
    for r in sorted(records, key=lambda r: (r.status != "success", r.source, r.company_id)):
        note = (r.error or "")[:90].replace("|", "\\|")
        lines.append(
            f"| {r.company_id} | {r.source} | {r.status} | {r.n_postings:,} "
            f"| {r.duration_ms} | {note} |"
        )

    drift = {f for r in records for f in r.unknown_fields}
    if drift:
        lines += [
            "",
            "## Schema drift",
            "",
            "Fields present in responses that our models do not declare. Allowed, "
            "but worth watching -- a new field is occasionally the first sign of a "
            "rename elsewhere.",
            "",
            "".join(f"\n- `{f}`" for f in sorted(drift)),
        ]

    failures = [r for r in records if r.status != "success"]
    if failures:
        lines += [
            "",
            "## Failures and partials",
            "",
            "Under D-013 these count as **unknown**, not as absence: no posting can "
            "close on the strength of a fetch that did not fully succeed.",
            "",
        ]
        for r in failures:
            lines.append(f"- **{r.company_id}** ({r.source}, {r.status}): {r.error}")

    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


if __name__ == "__main__":
    app()
