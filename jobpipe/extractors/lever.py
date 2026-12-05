"""Lever Postings API extractor.

GET https://api.lever.co/v0/postings/{site}?mode=json&limit=&skip=

Two things make this the fiddliest of the three:

  * The response is a bare JSON array -- no envelope, so no total count. The only
    way to know we have the whole board is to page until a short page comes back.
  * Some companies are on the EU instance (api.eu.lever.co). We try the global
    host first and fall back, recording which one answered.

Verified on the Meesho board: omitting `limit` returned all 60 postings, and
`limit=5&skip=5` returned a correctly offset page, so pagination works as
documented.
"""

from __future__ import annotations

import json

from jobpipe.extractors.base import Company, ExtractResult, validate_postings
from jobpipe.schemas.lever import LeverPosting
from jobpipe.storage import LocalRawStore

PARSER_VERSION = "lever/1"
HOSTS = ("https://api.lever.co", "https://api.eu.lever.co")
PAGE_SIZE = 100
# A board bigger than this means something is wrong (our largest Lever board is
# 60 postings). Stops a pagination bug from looping forever against someone
# else's server.
MAX_PAGES = 50


def board_url(host: str, site: str, *, limit: int, skip: int) -> str:
    return f"{host}/v0/postings/{site}?mode=json&limit={limit}&skip={skip}"


def extract(
    client,
    store: LocalRawStore,
    company: Company,
    dt: str,
    run_id: str,
    result: ExtractResult,
) -> None:
    host, first = _pick_host(client, company.board_token, result)
    if first is None:
        return

    page_index = 0
    skip = 0
    fetched = first
    total = 0

    while True:
        page_index += 1
        url = board_url(host, company.board_token, limit=PAGE_SIZE, skip=skip)
        if page_index > 1:
            fetched = client.get(url)
            result.http_status = fetched.status
            result.attempts += len(fetched.attempts)
            if not fetched.ok:
                result.note = f"page {page_index} failed: {fetched.error}"
                return  # complete stays False -> `partial`

        page = store.write_page(
            source=company.ats,
            company_id=company.company_id,
            dt=dt,
            run_id=run_id,
            page_index=page_index,
            content=fetched.content,
            url=url,
            fetched_at=fetched.fetched_at,
            http_status=fetched.status,
            extension="json",
        )
        result.pages.append(page)

        items = json.loads(fetched.content)
        if not isinstance(items, list):
            result.note = f"expected a JSON array, got {type(items).__name__}"
            return

        valid = validate_postings(LeverPosting, items, result)
        page.n_postings = len(valid)
        total += len(valid)

        # A page shorter than the limit is the end of the board. This is the only
        # completeness signal Lever gives us.
        if len(items) < PAGE_SIZE:
            result.complete = True
            break
        if page_index >= MAX_PAGES:
            result.note = f"stopped after {MAX_PAGES} pages; board may be truncated"
            break
        skip += PAGE_SIZE

    result.n_postings = total


def _pick_host(client, site: str, result: ExtractResult):
    """Try the global Lever host, then the EU one.

    A 404 from the global host is a real answer ('no such board here'), so the EU
    fallback is only attempted on 404 -- not on a 5xx, where retrying a different
    datacentre would just be guessing.
    """
    last = None
    for host in HOSTS:
        url = board_url(host, site, limit=PAGE_SIZE, skip=0)
        fetched = client.get(url)
        result.http_status = fetched.status
        result.attempts += len(fetched.attempts)
        last = fetched
        if fetched.ok:
            if host != HOSTS[0]:
                result.note = f"served by {host}"
            return host, fetched
        if fetched.status != 404:
            break
    result.note = last.error if last else "no response"
    return HOSTS[0], None
