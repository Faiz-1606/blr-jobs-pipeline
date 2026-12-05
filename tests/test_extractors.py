"""Extractor tests. No network: every response is a mocked fixture.

The assertions that matter most are about STATUS, because status is what close
detection reads (D-013). A fetch that half-worked must never be recorded as
`success`, or the postings it missed will look like they closed.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

from jobpipe.config import Politeness
from jobpipe.extractors import REGISTRY, run_extraction
from jobpipe.extractors.base import Company, ExtractResult, classify, load_companies
from jobpipe.http import PoliteClient
from jobpipe.ops import FETCH_LOG_NAME, write_fetch_log
from jobpipe.storage import LocalRawStore

FIXTURES = Path(__file__).parent / "fixtures"

GH = Company("groww", "Groww", "greenhouse", "groww", "https://groww.in/careers")
LV = Company("cred", "CRED", "lever", "cred", "https://careers.cred.club/")
AB = Company("spotdraft", "SpotDraft", "ashby", "spotdraft", "https://spotdraft.com/careers")
PAGE = Company("swiggy", "Swiggy", "careers_page", "", "https://careers.swiggy.com/")

GH_URL = "https://boards-api.greenhouse.io/v1/boards/groww/jobs?content=true"
AB_URL = "https://api.ashbyhq.com/posting-api/job-board/spotdraft?includeCompensation=true"


def lever_url(host="https://api.lever.co", site="cred", skip=0):
    return f"{host}/v0/postings/{site}?mode=json&limit=100&skip={skip}"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def client(clock, rng):
    return PoliteClient(
        "blr-jobs-pipeline/0.1 (+x; contact: t@e.test)",
        Politeness(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        rng=rng,
    )


def do(company, tmp_path, clock, rng):
    store = LocalRawStore(tmp_path / "raw")
    spec = REGISTRY[company.ats]
    with client(clock, rng) as c:
        rec = run_extraction(
            client=c,
            store=store,
            company=company,
            dt="2026-12-04",
            run_id="RID",
            extractor=spec.fn,
            parser_version=spec.parser_version,
        )
    return rec, store


# -- Greenhouse --------------------------------------------------------------


def test_greenhouse_happy_path(httpx_mock, tmp_path, clock, rng):
    body = fixture("greenhouse_groww.json")
    body["meta"]["total"] = len(body["jobs"])  # make the board self-consistent
    httpx_mock.add_response(url=GH_URL, json=body)
    rec, store = do(GH, tmp_path, clock, rng)

    assert rec.status == "success"
    assert rec.n_postings == 3
    assert rec.pages_fetched == 1
    assert rec.http_status == 200
    assert rec.parser_version == "greenhouse/1"
    landed = store.run_dir("greenhouse", "groww", "2026-12-04", "RID") / "page-0001.json.gz"
    assert json.loads(gzip.decompress(landed.read_bytes()))["jobs"][0]["title"]


def test_greenhouse_meta_total_mismatch_is_partial_not_success(httpx_mock, tmp_path, clock, rng):
    """The trimmed fixture says total=9 but carries 3 postings. If we called that
    `success`, close detection would conclude the 6 missing postings had closed."""
    httpx_mock.add_response(url=GH_URL, json=fixture("greenhouse_groww.json"))
    rec, _ = do(GH, tmp_path, clock, rng)
    assert rec.status == "partial"
    assert "meta.total" in rec.error


def test_greenhouse_http_500_is_failed_and_lands_no_page(httpx_mock, tmp_path, clock, rng):
    for _ in range(5):
        httpx_mock.add_response(url=GH_URL, status_code=500)
    rec, store = do(GH, tmp_path, clock, rng)
    assert rec.status == "failed"
    assert rec.pages_fetched == 0
    assert rec.n_postings == 0
    # but the manifest still exists, as the record that we tried
    assert (store.run_dir("greenhouse", "groww", "2026-12-04", "RID") / "_manifest.json").exists()


def test_greenhouse_404_is_failed_without_retrying(httpx_mock, tmp_path, clock, rng):
    httpx_mock.add_response(url=GH_URL, status_code=404, json={"error": "Job not found"})
    rec, _ = do(GH, tmp_path, clock, rng)
    assert rec.status == "failed"
    assert rec.attempts == 1


def test_greenhouse_invalid_rows_make_it_partial(httpx_mock, tmp_path, clock, rng):
    body = fixture("greenhouse_malformed.json")
    body["meta"]["total"] = len(body["jobs"])
    httpx_mock.add_response(url=GH_URL, json=body)
    rec, _ = do(GH, tmp_path, clock, rng)
    assert rec.status == "partial"
    assert rec.n_invalid_postings == 2
    assert rec.n_postings == 3
    assert "brand_new_field_2027" in rec.unknown_fields


def test_greenhouse_garbage_body_is_recorded_not_raised(httpx_mock, tmp_path, clock, rng):
    httpx_mock.add_response(url=GH_URL, content=b"<html>503 from a CDN</html>")
    rec, store = do(GH, tmp_path, clock, rng)
    assert rec.status == "partial"  # a page landed, but we could not parse it
    assert "JSONDecodeError" in rec.error
    # The unparseable bytes are still on disk -- that is how we debug it later.
    landed = store.run_dir("greenhouse", "groww", "2026-12-04", "RID") / "page-0001.json.gz"
    assert gzip.decompress(landed.read_bytes()) == b"<html>503 from a CDN</html>"


# -- Lever -------------------------------------------------------------------


def test_lever_single_short_page_is_complete(httpx_mock, tmp_path, clock, rng):
    httpx_mock.add_response(url=lever_url(), json=fixture("lever_cred.json"))
    rec, _ = do(LV, tmp_path, clock, rng)
    assert rec.status == "success"
    assert rec.n_postings == 3
    assert rec.pages_fetched == 1


def test_lever_paginates_until_a_short_page(httpx_mock, tmp_path, clock, rng):
    """Lever gives no total, so a full page means 'there may be more'. Stopping
    after one full page would silently truncate the board."""
    template = fixture("lever_cred.json")[0]
    full = [{**template, "id": f"id-{i:04d}"} for i in range(100)]
    httpx_mock.add_response(url=lever_url(skip=0), json=full)
    httpx_mock.add_response(url=lever_url(skip=100), json=full[:7])
    rec, _ = do(LV, tmp_path, clock, rng)
    assert rec.status == "success"
    assert rec.pages_fetched == 2
    assert rec.n_postings == 107


def test_lever_second_page_failure_is_partial(httpx_mock, tmp_path, clock, rng):
    template = fixture("lever_cred.json")[0]
    full = [{**template, "id": f"id-{i:04d}"} for i in range(100)]
    httpx_mock.add_response(url=lever_url(skip=0), json=full)
    for _ in range(5):
        httpx_mock.add_response(url=lever_url(skip=100), status_code=503)
    rec, _ = do(LV, tmp_path, clock, rng)
    assert rec.status == "partial"
    assert rec.pages_fetched == 1
    assert "page 2 failed" in rec.error


def test_lever_falls_back_to_the_eu_host_on_404(httpx_mock, tmp_path, clock, rng):
    httpx_mock.add_response(url=lever_url(), status_code=404)
    httpx_mock.add_response(
        url=lever_url(host="https://api.eu.lever.co"), json=fixture("lever_cred.json")
    )
    rec, _ = do(LV, tmp_path, clock, rng)
    assert rec.status == "success"
    assert "api.eu.lever.co" in rec.error if rec.error else True
    assert rec.n_postings == 3


def test_lever_does_not_try_the_eu_host_on_a_5xx(httpx_mock, tmp_path, clock, rng):
    """A 500 means 'this host is broken', not 'wrong datacentre'. Retrying
    elsewhere would be guessing, and would double the load during an outage."""
    for _ in range(5):
        httpx_mock.add_response(url=lever_url(), status_code=500)
    rec, _ = do(LV, tmp_path, clock, rng)
    assert rec.status == "failed"
    assert all("eu.lever.co" not in str(r.url) for r in httpx_mock.get_requests())


# -- Ashby -------------------------------------------------------------------


def test_ashby_happy_path(httpx_mock, tmp_path, clock, rng):
    httpx_mock.add_response(url=AB_URL, json=fixture("ashby_spotdraft.json"))
    rec, _ = do(AB, tmp_path, clock, rng)
    assert rec.status == "success"
    assert rec.n_postings == 3


def test_ashby_wrong_envelope_is_partial(httpx_mock, tmp_path, clock, rng):
    httpx_mock.add_response(url=AB_URL, json=[{"id": "x"}])  # a list, not an object
    rec, _ = do(AB, tmp_path, clock, rng)
    assert rec.status == "partial"
    assert "jobs" in rec.error


# -- status classification ---------------------------------------------------


def test_empty_api_board_with_a_200_is_a_genuine_success():
    """A company with no open roles is real data, not a failure."""
    r = ExtractResult(http_status=200, pages=["p"], n_postings=0, complete=True)
    assert classify(GH, r) == ("success", None)


def test_empty_careers_page_scrape_is_failed():
    """Zero postings from a scraped page means the selectors broke. The brief is
    explicit, and it matters: calling it success would close the company's entire
    board."""
    r = ExtractResult(http_status=200, pages=["p"], n_postings=0, complete=True)
    status, reason = classify(PAGE, r)
    assert status == "failed"
    assert "0 postings" in reason


def test_incomplete_is_never_success():
    r = ExtractResult(http_status=200, pages=["p"], n_postings=5, complete=False)
    assert classify(GH, r)[0] == "partial"


# -- crash containment and the fetch log ------------------------------------


def test_an_extractor_crash_still_produces_a_failed_record(tmp_path, clock, rng):
    """One company blowing up must not abandon the other 39, and must not vanish:
    a fetch with no record cannot be treated as 'unknown'."""

    def boom(*a, **k):
        raise RuntimeError("selector exploded")

    store = LocalRawStore(tmp_path / "raw")
    with client(clock, rng) as c:
        rec = run_extraction(
            client=c,
            store=store,
            company=GH,
            dt="2026-12-04",
            run_id="RID",
            extractor=boom,
            parser_version="greenhouse/1",
        )
    assert rec.status == "failed"
    assert "RuntimeError: selector exploded" in rec.error
    assert (store.run_dir("greenhouse", "groww", "2026-12-04", "RID") / "_manifest.json").exists()


def test_fetch_log_lands_in_the_raw_zone(httpx_mock, tmp_path, clock, rng):
    """D-022: the fetch log is raw data, not warehouse-only state, because the
    warehouse is disposable and close detection depends on this record."""
    body = fixture("greenhouse_groww.json")
    body["meta"]["total"] = len(body["jobs"])
    httpx_mock.add_response(url=GH_URL, json=body)
    rec, store = do(GH, tmp_path, clock, rng)
    write_fetch_log(store, rec)

    path = store.run_dir("greenhouse", "groww", "2026-12-04", "RID") / FETCH_LOG_NAME
    logged = json.loads(path.read_text(encoding="utf-8").strip())
    assert logged["status"] == "success"
    assert logged["run_id"] == "RID"
    assert logged["company_id"] == "groww"
    assert logged["duration_ms"] >= 0


def test_a_failed_fetch_is_distinguishable_from_an_empty_board(httpx_mock, tmp_path, clock, rng):
    """The distinction D-013 hinges on. Both land zero postings; only one of them
    is allowed to close anything."""
    body = {"jobs": [], "meta": {"total": 0}}
    httpx_mock.add_response(url=GH_URL, json=body)
    empty, store_a = do(GH, tmp_path / "a", clock, rng)

    for _ in range(5):
        httpx_mock.add_response(url=GH_URL, status_code=503)
    broken, store_b = do(GH, tmp_path / "b", clock, rng)

    assert empty.n_postings == broken.n_postings == 0
    assert empty.status == "success"
    assert broken.status == "failed"


# -- the seed ----------------------------------------------------------------


def test_every_seed_row_has_an_extractor_or_is_a_careers_page():
    for c in load_companies():
        assert c.ats in REGISTRY or c.ats == "careers_page", c


def test_api_companies_all_have_a_board_token():
    for c in load_companies():
        if c.ats in REGISTRY:
            assert c.board_token, c
        else:
            assert not c.board_token, c


def test_company_ids_are_unique_and_path_safe():
    ids = [c.company_id for c in load_companies()]
    assert len(ids) == len(set(ids))
    assert all(i and i.replace("-", "").replace("_", "").isalnum() for i in ids)
