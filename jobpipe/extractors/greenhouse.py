"""Greenhouse Job Board API extractor.

GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true

One request per board: Greenhouse returns every posting in a single response and
does not paginate. It does return `meta.total`, which we use as a completeness
check -- verified on the Databricks board, where meta.total == len(jobs) == 858.
"""

from __future__ import annotations

import json

from jobpipe.extractors.base import Company, ExtractResult, validate_postings
from jobpipe.schemas.greenhouse import GreenhouseBoard, GreenhousePosting
from jobpipe.storage import LocalRawStore

PARSER_VERSION = "greenhouse/1"
BASE_URL = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs"


def board_url(token: str) -> str:
    # content=true is what makes the description available. It inflates the
    # response roughly 10x (Databricks: 738 KB -> 9.4 MB) but the description is
    # the entire basis of skill extraction, so it is not optional.
    return BASE_URL.format(token=token) + "?content=true"


def extract(
    client,
    store: LocalRawStore,
    company: Company,
    dt: str,
    run_id: str,
    result: ExtractResult,
) -> None:
    url = board_url(company.board_token)
    fetched = client.get(url)
    result.http_status = fetched.status
    result.attempts = len(fetched.attempts)

    if not fetched.ok:
        result.note = fetched.error
        return

    # Land the raw bytes BEFORE parsing. If the parse explodes we still have
    # exactly what the server sent, which is the entire point of D-002.
    page = store.write_page(
        source=company.ats,
        company_id=company.company_id,
        dt=dt,
        run_id=run_id,
        page_index=1,
        content=fetched.content,
        url=url,
        fetched_at=fetched.fetched_at,
        http_status=fetched.status,
        extension="json",
    )
    result.pages.append(page)

    payload = json.loads(fetched.content)
    board = GreenhouseBoard.model_validate({"jobs": [], "meta": payload.get("meta", {})})
    raw_jobs = payload.get("jobs", [])
    if not isinstance(raw_jobs, list):
        result.note = f"expected 'jobs' to be a list, got {type(raw_jobs).__name__}"
        return

    valid = validate_postings(GreenhousePosting, raw_jobs, result)
    result.n_postings = len(valid)
    page.n_postings = len(valid)

    declared = board.declared_total
    if declared is not None and declared != len(raw_jobs):
        # The board told us how many postings it has and sent a different number.
        # Treat as incomplete rather than guessing which is right: a short board
        # read as complete would close every missing posting (D-013).
        result.complete = False
        result.note = f"meta.total={declared} but received {len(raw_jobs)} postings"
    else:
        result.complete = True
