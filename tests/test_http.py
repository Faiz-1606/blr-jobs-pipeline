"""Tests for the one place politeness is enforced (D-009).

These are the most load-bearing unit tests in the repo: if the retry policy is
wrong we either hammer someone's server or silently record an outage as "no jobs
today", and the second one quietly corrupts every days-open statistic (D-013).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from jobpipe.config import Politeness
from jobpipe.http import PoliteClient

UA = "blr-jobs-pipeline/0.1 (+https://example.test; contact: test@example.test)"
URL = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
OTHER_HOST = "https://api.lever.co/v0/postings/acme?mode=json"


def make_client(clock, rng, **overrides) -> PoliteClient:
    politeness = Politeness(**overrides)
    return PoliteClient(UA, politeness, sleep=clock.sleep, monotonic=clock.monotonic, rng=rng)


# -- what must NOT be retried ------------------------------------------------


def test_404_is_answered_once_and_not_retried(httpx_mock, clock, rng):
    """A wrong board token must cost exactly one request -- this is what makes
    slug probing in discover_ats.py defensible (D-015)."""
    httpx_mock.add_response(url=URL, status_code=404, json={"error": "Job not found"})
    with make_client(clock, rng) as c:
        r = c.get(URL)
    assert r.status == 404
    assert not r.ok
    assert len(r.attempts) == 1
    assert clock.sleeps == []
    assert r.error == "HTTP 404"


@pytest.mark.parametrize("status", [400, 401, 403, 410, 422])
def test_other_client_errors_are_not_retried(httpx_mock, clock, rng, status):
    httpx_mock.add_response(url=URL, status_code=status)
    with make_client(clock, rng) as c:
        r = c.get(URL)
    assert len(r.attempts) == 1


# -- what must be retried ----------------------------------------------------


def test_503_then_200_succeeds_on_retry(httpx_mock, clock, rng):
    httpx_mock.add_response(url=URL, status_code=503)
    httpx_mock.add_response(url=URL, status_code=200, json={"jobs": []})
    with make_client(clock, rng) as c:
        r = c.get(URL)
    assert r.ok
    assert r.status == 200
    assert len(r.attempts) == 2
    assert len(clock.sleeps) >= 1


def test_gives_up_after_max_retries_and_reports_last_status(httpx_mock, clock, rng):
    for _ in range(5):  # max_retries=4 -> 5 total attempts
        httpx_mock.add_response(url=URL, status_code=503)
    with make_client(clock, rng, max_retries=4) as c:
        r = c.get(URL)
    assert not r.ok
    assert r.status == 503
    assert len(r.attempts) == 5
    assert r.error == "HTTP 503"


def test_network_error_is_retried_then_reported_as_no_response(httpx_mock, clock, rng):
    for _ in range(3):
        httpx_mock.add_exception(httpx.ConnectError("name resolution failed"), url=URL)
    with make_client(clock, rng, max_retries=2) as c:
        r = c.get(URL)
    assert r.status is None
    assert not r.ok
    assert len(r.attempts) == 3
    assert "ConnectError" in r.error


def test_status_reflects_the_last_attempt_not_the_best_one(httpx_mock, clock, rng):
    """503 then a dead socket must report "no response", not the stale 503.

    The ops log drives close detection, so "we got a 503" and "we never reached
    them" must not be conflated into whichever one happened to be nicer.
    """
    httpx_mock.add_response(url=URL, status_code=503)
    httpx_mock.add_exception(httpx.ConnectError("socket closed"), url=URL)
    with make_client(clock, rng, max_retries=1) as c:
        r = c.get(URL)
    assert r.status is None
    assert "ConnectError" in r.error


# -- Retry-After -------------------------------------------------------------


def test_retry_after_in_seconds_is_honoured(httpx_mock, clock, rng):
    httpx_mock.add_response(url=URL, status_code=429, headers={"Retry-After": "7"})
    httpx_mock.add_response(url=URL, status_code=200, json={})
    with make_client(clock, rng) as c:
        r = c.get(URL)
    assert r.ok
    # Backoff window at attempt 0 is [0, 1s], so 7s can only come from the header.
    assert clock.sleeps[0] == pytest.approx(7.0)


def test_retry_after_as_http_date_is_honoured(httpx_mock, clock, rng):
    when = format_datetime(datetime.now(UTC) + timedelta(seconds=12))
    httpx_mock.add_response(url=URL, status_code=503, headers={"Retry-After": when})
    httpx_mock.add_response(url=URL, status_code=200, json={})
    with make_client(clock, rng) as c:
        r = c.get(URL)
    assert r.ok
    assert clock.sleeps[0] == pytest.approx(12.0, abs=2.0)


def test_hostile_retry_after_is_capped(httpx_mock, clock, rng):
    """A server asking us back in 10 hours must not hang the daily run."""
    httpx_mock.add_response(url=URL, status_code=429, headers={"Retry-After": "36000"})
    httpx_mock.add_response(url=URL, status_code=200, json={})
    with make_client(clock, rng, backoff_cap_seconds=60.0) as c:
        c.get(URL)
    assert clock.sleeps[0] == 60.0


def test_garbage_retry_after_falls_back_to_jittered_backoff(httpx_mock, clock, rng):
    httpx_mock.add_response(url=URL, status_code=429, headers={"Retry-After": "soon"})
    httpx_mock.add_response(url=URL, status_code=200, json={})
    with make_client(clock, rng) as c:
        r = c.get(URL)
    assert r.ok
    assert 0.0 <= clock.sleeps[0] <= 1.0


# -- backoff shape -----------------------------------------------------------


def test_backoff_is_jittered_within_an_exponential_window_and_capped(clock, rng):
    c = make_client(clock, rng, backoff_base_seconds=1.0, backoff_cap_seconds=60.0)
    for attempt in range(10):
        window = min(1.0 * 2**attempt, 60.0)
        samples = [c._backoff_seconds(attempt, None) for _ in range(50)]
        assert all(0.0 <= s <= window for s in samples), attempt
        assert max(samples) <= 60.0
    # Full jitter means successive sleeps are not identical -- that is the point.
    assert len({round(c._backoff_seconds(5, None), 6) for _ in range(20)}) > 1


# -- per-host throttle -------------------------------------------------------


def test_second_request_to_same_host_waits_for_its_slot(httpx_mock, clock, rng):
    httpx_mock.add_response(url=URL, status_code=200, json={})
    httpx_mock.add_response(url=URL, status_code=200, json={})
    with make_client(clock, rng, requests_per_second=1.0) as c:
        c.get(URL)
        c.get(URL)
    assert clock.sleeps == [pytest.approx(1.0)]


def test_different_hosts_do_not_throttle_each_other(httpx_mock, clock, rng):
    httpx_mock.add_response(url=URL, status_code=200, json={})
    httpx_mock.add_response(url=OTHER_HOST, status_code=200, json=[])
    with make_client(clock, rng, requests_per_second=1.0) as c:
        c.get(URL)
        c.get(OTHER_HOST)
    assert clock.sleeps == []


def test_no_wait_if_the_slot_already_passed(httpx_mock, clock, rng):
    httpx_mock.add_response(url=URL, status_code=200, json={})
    httpx_mock.add_response(url=URL, status_code=200, json={})
    with make_client(clock, rng, requests_per_second=1.0) as c:
        c.get(URL)
        clock.advance(5.0)  # five seconds of other work happened
        c.get(URL)
    assert clock.sleeps == []


# -- identification ----------------------------------------------------------


def test_user_agent_is_sent_on_every_request(httpx_mock, clock, rng):
    httpx_mock.add_response(url=URL, status_code=200, json={})
    with make_client(clock, rng) as c:
        c.get(URL)
    sent = httpx_mock.get_requests()[0]
    assert sent.headers["user-agent"] == UA
    assert "contact:" in sent.headers["user-agent"]
