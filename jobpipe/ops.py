"""The fetch log: one record per (run, source, company).

This is the most interpretation-critical data in the project. Close detection
(D-013) reads it to decide whether a posting's absence from today's data means
"filled" or "we couldn't reach the board" -- and getting that backwards turns an
API outage into a fake mass-closure event that silently poisons every days-open
statistic.

So it is written into the raw landing zone, not just into DuckDB (D-022): the
warehouse is disposable, and the record of which fetches succeeded must not be.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from typing import Literal

from jobpipe.storage import LocalRawStore

FETCH_LOG_NAME = "_fetch_runs.jsonl"

# success -- we reached the board, got the whole thing, and parsed it. Absence of
#            a posting from a successful fetch is EVIDENCE it is gone.
# partial -- we got some of it: pagination stopped early, or some postings failed
#            schema validation. Treated as UNKNOWN by close detection.
# failed  -- we got nothing usable. Also UNKNOWN. Never closes anything.
FetchStatus = Literal["success", "partial", "failed"]


@dataclass
class FetchRun:
    run_id: str
    source: str
    company_id: str
    board_token: str
    dt: str
    started_at: str
    finished_at: str
    duration_ms: int
    http_status: int | None
    pages_fetched: int
    n_postings: int
    status: FetchStatus
    error: str | None
    attempts: int
    parser_version: str
    # Extra fields a source started sending that our schema does not know about.
    # Allowed, but recorded -- this is the early warning for upstream drift.
    unknown_fields: list[str] = field(default_factory=list)
    # Postings the source returned that failed validation and were skipped.
    n_invalid_postings: int = 0

    def to_json_line(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


class FetchRunBuilder:
    """Times a single company's fetch and produces its FetchRun record.

    Used as a context manager so that an unexpected exception still produces a
    `failed` record rather than a missing one. A fetch that leaves no trace is
    worse than a fetch that failed: close detection cannot treat it as unknown
    if it does not know it happened.
    """

    def __init__(
        self,
        *,
        run_id: str,
        source: str,
        company_id: str,
        board_token: str,
        dt: date | str,
        parser_version: str,
        now=lambda: datetime.now(UTC),
    ) -> None:
        self._now = now
        self.started = self._now()
        self.record = FetchRun(
            run_id=run_id,
            source=source,
            company_id=company_id,
            board_token=board_token,
            dt=dt.isoformat() if isinstance(dt, date) else str(dt),
            started_at=self.started.isoformat(),
            finished_at=self.started.isoformat(),
            duration_ms=0,
            http_status=None,
            pages_fetched=0,
            n_postings=0,
            status="failed",
            error="fetch did not complete",
            attempts=0,
            parser_version=parser_version,
        )

    def __enter__(self) -> FetchRunBuilder:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc is not None:
            self.record.status = "failed"
            self.record.error = f"{exc_type.__name__}: {exc}"
        self.finish()
        # Swallow the exception: one company's crash must not abandon the other 39.
        # The record says `failed`, which is what close detection needs.
        return exc is not None

    def finish(self) -> FetchRun:
        end = self._now()
        self.record.finished_at = end.isoformat()
        self.record.duration_ms = int((end - self.started).total_seconds() * 1000)
        return self.record

    def succeeded(self, *, http_status: int, pages: int, n_postings: int, attempts: int) -> None:
        self.record.http_status = http_status
        self.record.pages_fetched = pages
        self.record.n_postings = n_postings
        self.record.attempts = attempts
        self.record.status = "success"
        self.record.error = None

    def partial(self, *, reason: str, http_status: int | None = None, **kw) -> None:
        for k, v in kw.items():
            setattr(self.record, k, v)
        if http_status is not None:
            self.record.http_status = http_status
        self.record.status = "partial"
        self.record.error = reason

    def failed(self, *, reason: str, http_status: int | None = None, attempts: int = 0) -> None:
        self.record.http_status = http_status
        self.record.attempts = attempts
        self.record.status = "failed"
        self.record.error = reason


def write_fetch_log(store: LocalRawStore, record: FetchRun) -> None:
    """Land the record next to the pages it describes.

    One file per (source, company, dt, run) rather than one shared log, because a
    shared file would be a write-contention point and, worse, a single corrupted
    write would take out the log for every company in the run.
    """
    store.write_bytes(
        source=record.source,
        company_id=record.company_id,
        dt=record.dt,
        run_id=record.run_id,
        name=FETCH_LOG_NAME,
        data=(record.to_json_line() + "\n").encode("utf-8"),
    )
