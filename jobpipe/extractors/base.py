"""Shared pieces for the per-ATS extractors.

Each ATS gets its own module (`greenhouse.py`, `lever.py`, `ashby.py`) because
their response shapes have nothing in common. What IS common -- loading the
company list, validating postings, landing raw, and deciding whether a fetch
counts as success / partial / failed -- lives here, once.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ValidationError

from jobpipe.config import REPO_ROOT
from jobpipe.ops import FetchRun, FetchRunBuilder, FetchStatus
from jobpipe.storage import LocalRawStore, PageRecord, RunManifest

COMPANIES_SEED = REPO_ROOT / "dbt" / "seeds" / "companies.csv"


@dataclass(frozen=True)
class Company:
    company_id: str
    name: str
    ats: str
    board_token: str
    careers_url: str


def load_companies(path: Path | None = None, *, ats: str | None = None) -> list[Company]:
    """Read the verified company list. This seed is the only source of truth for
    which boards we fetch -- there is no hardcoded list anywhere in the pipeline."""
    path = path or COMPANIES_SEED
    with Path(path).open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    companies = [
        Company(
            company_id=r["company_id"].strip(),
            name=r["name"].strip(),
            ats=r["ats"].strip(),
            board_token=r["board_token"].strip(),
            careers_url=r["careers_url"].strip(),
        )
        for r in rows
    ]
    if ats:
        companies = [c for c in companies if c.ats == ats]
    return companies


@dataclass
class ExtractResult:
    """Accumulates what happened during one company's fetch.

    Passed INTO the extractor and mutated, rather than returned, so that if the
    extractor raises halfway through a paginated board we still have the pages it
    already landed and can record them. A crash that loses the record of what we
    already wrote would leave orphan files with no manifest.
    """

    pages: list[PageRecord] = field(default_factory=list)
    n_postings: int = 0
    n_invalid: int = 0
    unknown_fields: set[str] = field(default_factory=set)
    http_status: int | None = None
    attempts: int = 0
    # Did we get the WHOLE board? False means absence of a posting is not
    # evidence it closed (D-013), so the fetch is `partial`, never `success`.
    complete: bool = False
    note: str | None = None


class ExtractorFn(Protocol):
    def __call__(
        self,
        client,
        store: LocalRawStore,
        company: Company,
        dt: str,
        run_id: str,
        result: ExtractResult,
    ) -> None: ...


def validate_postings(
    model: type[BaseModel], raw_items: list[dict], result: ExtractResult
) -> list[BaseModel]:
    """Validate each posting independently.

    Per-posting rather than whole-response validation on purpose: one malformed
    posting should cost us that posting plus a `partial` status, not the entire
    company's board. The raw bytes are already landed either way, so nothing is
    lost -- a fixed parser can re-read them (D-002).
    """
    valid: list[BaseModel] = []
    for item in raw_items:
        try:
            obj = model.model_validate(item)
        except ValidationError:
            result.n_invalid += 1
            continue
        valid.append(obj)
        # Extra fields are allowed but recorded: a source adding a field is
        # normal, and is occasionally the first sign of a rename elsewhere.
        if obj.model_extra:
            result.unknown_fields.update(obj.model_extra.keys())
    return valid


def classify(company: Company, result: ExtractResult) -> tuple[FetchStatus, str | None]:
    """Map what happened onto the three statuses close detection cares about.

    The only status that lets a posting close is `success`. Everything else is
    "we don't know", which is the whole point of D-013: our own unreliability
    must never read as a hiring signal.
    """
    # Order matters. `http_status` holds only the LAST response's status, which
    # for a paginated board is not the whole story: if page 1 landed 100 postings
    # and page 2 returned 503, we have real data and an incomplete board -- that
    # is `partial`, not `failed`. So the question "did anything land?" is asked
    # first, and the last status is never consulted on its own.
    if not result.pages:
        return "failed", result.note or f"nothing landed (HTTP {result.http_status})"
    if not result.complete:
        return "partial", result.note or "board may be incomplete"
    if result.n_invalid:
        return "partial", f"{result.n_invalid} postings failed schema validation"
    # A scraped careers page returning zero postings means the selectors broke,
    # not that the company stopped hiring -- the brief is explicit about this.
    # An API returning an empty array with a 200 is a genuine "no openings".
    if company.ats == "careers_page" and result.n_postings == 0:
        return "failed", "careers-page scrape returned 0 postings"
    return "success", None


def run_extraction(
    *,
    client,
    store: LocalRawStore,
    company: Company,
    dt: str,
    run_id: str,
    extractor: ExtractorFn,
    parser_version: str,
) -> FetchRun:
    """Fetch one company, land everything, and always produce a FetchRun.

    'Always' is load-bearing. A company that raises an unexpected exception still
    gets a `failed` record and a manifest, because a fetch that leaves no trace
    cannot be treated as unknown by close detection -- it would simply look like
    the postings were absent.
    """
    builder = FetchRunBuilder(
        run_id=run_id,
        source=company.ats,
        company_id=company.company_id,
        board_token=company.board_token,
        dt=dt,
        parser_version=parser_version,
    )
    result = ExtractResult()
    try:
        extractor(client, store, company, dt, run_id, result)
    except Exception as exc:  # noqa: BLE001 -- one company must not abort the run
        result.note = f"{type(exc).__name__}: {exc}"

    status, error = classify(company, result)
    builder.record.http_status = result.http_status
    builder.record.pages_fetched = len(result.pages)
    builder.record.n_postings = result.n_postings
    builder.record.n_invalid_postings = result.n_invalid
    builder.record.unknown_fields = sorted(result.unknown_fields)
    builder.record.attempts = result.attempts
    builder.record.status = status
    builder.record.error = error
    record = builder.finish()

    # Manifest is written even with zero pages: an empty manifest is the evidence
    # that we tried and failed, as opposed to never having run.
    store.write_manifest(
        RunManifest(
            run_id=run_id,
            source=company.ats,
            company_id=company.company_id,
            board_token=company.board_token,
            dt=dt,
            parser_version=parser_version,
            pages=result.pages,
        )
    )
    return record
