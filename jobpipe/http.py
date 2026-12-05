"""The one HTTP client every extractor uses.

Why one client and not httpx calls scattered through the extractors: the
politeness rules (rate limit, retry policy, timeout, User-Agent) are promises we
make to other people's servers. A promise enforced in one place is a promise;
one re-implemented per extractor is a bug waiting for the day someone forgets.

Deliberately synchronous. At our volume (~40 companies, a handful of requests
each) a daily run takes a couple of minutes either way, and sync code is far
easier to test and to reason about. See docs/DECISIONS.md D-011.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from jobpipe.config import Politeness

# Statuses worth trying again. Everything else (401/403/404/410...) is a real
# answer from the server and retrying it is just rudeness.
RETRY_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})


@dataclass
class Attempt:
    """One physical request. Kept so the ops log can show what actually happened."""

    status: int | None
    error: str | None
    elapsed_ms: int
    slept_before_ms: int = 0


@dataclass
class FetchResult:
    url: str
    status: int | None
    content: bytes
    headers: dict[str, str]
    attempts: list[Attempt] = field(default_factory=list)
    fetched_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 300

    @property
    def total_elapsed_ms(self) -> int:
        return sum(a.elapsed_ms + a.slept_before_ms for a in self.attempts)

    @property
    def error(self) -> str | None:
        if self.ok:
            return None
        last = self.attempts[-1] if self.attempts else None
        if last is None:
            return "no attempt made"
        if last.error:
            return last.error
        return f"HTTP {last.status}"


def _host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _retry_after_seconds(headers: httpx.Headers) -> float | None:
    """Parse Retry-After, which is legally either seconds or an HTTP date."""
    raw = headers.get("retry-after")
    if not raw:
        return None
    raw = raw.strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


class PoliteClient:
    """A rate-limited, retrying HTTP client with a throttle per host.

    The throttle is per host, not global: slowing our requests to Greenhouse
    because Lever was slow would be pointless, and hammering two hosts at once
    is still only one request per host per second from each server's point of
    view.
    """

    def __init__(
        self,
        user_agent: str,
        politeness: Politeness | None = None,
        *,
        client: httpx.Client | None = None,
        sleep=time.sleep,
        monotonic=time.monotonic,
        rng: random.Random | None = None,
    ) -> None:
        self.politeness = politeness or Politeness()
        self.user_agent = user_agent
        # sleep/monotonic/rng are injected so tests can run instantly and
        # deterministically instead of actually waiting out a backoff.
        self._sleep = sleep
        self._monotonic = monotonic
        self._rng = rng or random.Random()
        self._last_request_at: dict[str, float] = {}
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(
                self.politeness.timeout_seconds,
                connect=self.politeness.connect_timeout_seconds,
            ),
            follow_redirects=True,
            headers={
                "User-Agent": user_agent,
                "Accept-Encoding": "gzip, deflate",
            },
        )

    def __enter__(self) -> PoliteClient:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    # -- throttle -----------------------------------------------------------
    def _wait_for_turn(self, host: str) -> int:
        """Sleep until this host's next slot. Returns ms slept."""
        interval = self.politeness.min_interval_seconds
        if interval <= 0:
            return 0
        last = self._last_request_at.get(host)
        if last is None:
            return 0
        due = last + interval
        now = self._monotonic()
        if now >= due:
            return 0
        wait = due - now
        self._sleep(wait)
        return int(wait * 1000)

    def _backoff_seconds(self, attempt_index: int, retry_after: float | None) -> float:
        """Exponential backoff with full jitter; Retry-After wins if longer.

        Full jitter (uniform in [0, window]) rather than a fixed delay so that a
        board recovering from an outage does not get every client in the world
        knocking at the same instant.
        """
        window = min(
            self.politeness.backoff_base_seconds * (2**attempt_index),
            self.politeness.backoff_cap_seconds,
        )
        jittered = self._rng.uniform(0.0, window)
        if retry_after is not None:
            # Honour the server's instruction, but never sleep longer than our cap
            # plus the server's ask -- a hostile Retry-After of 10 hours must not
            # hang the daily run.
            return min(max(retry_after, jittered), self.politeness.backoff_cap_seconds)
        return jittered

    # -- public -------------------------------------------------------------
    def get(
        self, url: str, *, params: dict | None = None, headers: dict | None = None
    ) -> FetchResult:
        host = _host_of(url)
        attempts: list[Attempt] = []
        last_response: httpx.Response | None = None

        for attempt_index in range(self.politeness.max_retries + 1):
            slept = self._wait_for_turn(host)
            started = self._monotonic()
            self._last_request_at[host] = started
            try:
                response = self._client.get(url, params=params, headers=headers)
            except httpx.HTTPError as exc:
                elapsed = int((self._monotonic() - started) * 1000)
                attempts.append(
                    Attempt(
                        status=None,
                        error=f"{type(exc).__name__}: {exc}",
                        elapsed_ms=elapsed,
                        slept_before_ms=slept,
                    )
                )
                if attempt_index == self.politeness.max_retries:
                    break
                self._sleep(self._backoff_seconds(attempt_index, None))
                continue

            elapsed = int((self._monotonic() - started) * 1000)
            attempts.append(
                Attempt(
                    status=response.status_code,
                    error=None,
                    elapsed_ms=elapsed,
                    slept_before_ms=slept,
                )
            )
            last_response = response

            if (
                response.status_code in RETRY_STATUSES
                and attempt_index < self.politeness.max_retries
            ):
                self._sleep(
                    self._backoff_seconds(attempt_index, _retry_after_seconds(response.headers))
                )
                continue
            break

        # If the *last* attempt reached the server we report what it said, even if
        # that was a 503 we ran out of retries on. If the last attempt died at the
        # socket, the most recent truth is "no response", so status stays None.
        if last_response is not None and attempts[-1].status is not None:
            return FetchResult(
                url=str(last_response.request.url),
                status=last_response.status_code,
                content=last_response.content,
                headers=dict(last_response.headers),
                attempts=attempts,
            )

        return FetchResult(url=url, status=None, content=b"", headers={}, attempts=attempts)
