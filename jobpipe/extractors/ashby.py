"""Ashby Posting API extractor.

GET https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true

Single request, no pagination. Verified on the Snowflake board (396 postings in
one response, apiVersion 1).

Ashby has no total-count field, so unlike Greenhouse there is no independent
completeness check available -- a successful 200 with a parseable array is all
the evidence there is. Recorded as a known limitation in docs/sources/ashby.md.
"""

from __future__ import annotations

import json

from jobpipe.extractors.base import Company, ExtractResult, validate_postings
from jobpipe.schemas.ashby import AshbyPosting
from jobpipe.storage import LocalRawStore

PARSER_VERSION = "ashby/1"
BASE_URL = "https://api.ashbyhq.com/posting-api/job-board/{board}"


def board_url(board: str) -> str:
    return BASE_URL.format(board=board) + "?includeCompensation=true"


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
    raw_jobs = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(raw_jobs, list):
        result.note = "expected an object with a 'jobs' list"
        return

    valid = validate_postings(AshbyPosting, raw_jobs, result)
    result.n_postings = len(valid)
    page.n_postings = len(valid)
    result.complete = True
