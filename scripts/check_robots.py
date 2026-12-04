"""Check robots.txt before we even consider scraping a careers page.

This runs BEFORE a scraper is written, not after. If a site disallows the path we
pick a different company and record that in docs/DECISIONS.md -- we do not
negotiate with robots.txt.

Kept in the repo (rather than done by hand once) for two reasons: the result is
evidence we were allowed, dated and reproducible; and robots.txt changes, so this
is worth re-running.

Usage:
    uv run python scripts/check_robots.py --out docs/sources/_robots.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jobpipe.config import Politeness, load_settings  # noqa: E402
from jobpipe.http import PoliteClient  # noqa: E402

# Companies that round-1/round-2 ATS discovery showed are NOT on Greenhouse,
# Lever or Ashby, and so are only reachable by rendering their careers page.
CANDIDATE_CAREERS_PAGES: list[tuple[str, str]] = [
    ("zerodha", "https://careers.zerodha.com/"),
    ("phonepe", "https://www.phonepe.com/careers/job-openings/"),
    ("swiggy", "https://careers.swiggy.com/"),
    ("flipkart", "https://www.flipkartcareers.com/"),
    ("myntra", "https://careers.myntra.com/"),
    ("freshworks", "https://www.freshworks.com/company/careers/"),
    ("juspay", "https://juspay.io/careers"),
    ("browserstack", "https://www.browserstack.com/careers"),
    ("hasura", "https://hasura.io/careers"),
    ("zepto", "https://www.zeptonow.com/careers"),
    ("postman", "https://www.postman.com/company/careers/"),
    ("zoho", "https://www.zoho.com/careers/"),
    ("razorpay-site", "https://razorpay.com/jobs/"),
    ("chargebee", "https://www.chargebee.com/careers/"),
    ("moengage", "https://www.moengage.com/careers/"),
]


@dataclass
class RobotsVerdict:
    company_id: str
    careers_url: str
    robots_url: str
    http_status: int | None
    allowed: bool | None
    crawl_delay: float | None
    request_rate: str | None
    sitemaps: list[str]
    matched_rules: list[str]
    note: str


def relevant_lines(robots_text: str, path: str) -> list[str]:
    """Pull out the lines a human would want to read when auditing this verdict."""
    out: list[str] = []
    for raw in robots_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        low = line.lower()
        if low.startswith(("user-agent:", "crawl-delay:", "request-rate:")):
            out.append(line)
        elif low.startswith(("disallow:", "allow:")):
            value = line.split(":", 1)[1].strip()
            # Keep rules that could plausibly bear on our path.
            bears_on_path = (
                value in ("", "/")
                or path.startswith(value.rstrip("*"))
                or value.startswith(("/career", "/job"))
            )
            if bears_on_path:
                out.append(line)
    return out[:60]


def check(
    client: PoliteClient, company_id: str, careers_url: str, user_agent: str
) -> RobotsVerdict:
    parts = urlsplit(careers_url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    path = parts.path or "/"

    result = client.get(robots_url)
    parser = RobotFileParser()
    parser.set_url(robots_url)

    if result.status == 200:
        text = result.content.decode("utf-8", "replace")
        parser.parse(text.splitlines())
        note = "robots.txt fetched"
    elif result.status in (401, 403):
        # RFC 9309: 4xx auth/forbidden means treat the whole site as disallowed.
        return RobotsVerdict(
            company_id,
            careers_url,
            robots_url,
            result.status,
            False,
            None,
            None,
            [],
            [],
            f"HTTP {result.status} on robots.txt -> treat entire site as disallowed",
        )
    elif result.status is not None and 400 <= result.status < 500:
        # No robots.txt (404 etc.) means no restrictions.
        return RobotsVerdict(
            company_id,
            careers_url,
            robots_url,
            result.status,
            True,
            None,
            None,
            [],
            [],
            f"HTTP {result.status} -> no robots.txt, nothing disallowed",
        )
    else:
        return RobotsVerdict(
            company_id,
            careers_url,
            robots_url,
            result.status,
            None,
            None,
            None,
            [],
            [],
            f"could not fetch robots.txt ({result.error}) -> treat as UNKNOWN, do not scrape",
        )

    # robotparser matches the token before the first '/', so this is what the
    # site actually sees us as.
    ua_token = user_agent.split("/")[0]
    allowed_specific = parser.can_fetch(ua_token, careers_url)
    allowed_wildcard = parser.can_fetch("*", careers_url)
    rr = parser.request_rate(ua_token) or parser.request_rate("*")

    return RobotsVerdict(
        company_id=company_id,
        careers_url=careers_url,
        robots_url=robots_url,
        http_status=result.status,
        allowed=bool(allowed_specific and allowed_wildcard),
        crawl_delay=parser.crawl_delay(ua_token) or parser.crawl_delay("*"),
        request_rate=(f"{rr.requests}/{rr.seconds}s" if rr else None),
        sitemaps=list(parser.site_maps() or []),
        matched_rules=relevant_lines(text, path),
        note=note
        + (
            ""
            if allowed_specific == allowed_wildcard
            else f" (ua-specific={allowed_specific}, wildcard={allowed_wildcard})"
        ),
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="docs/sources/_robots.json")
    args = parser.parse_args()

    os.environ.setdefault("JOBPIPE_CONTACT_EMAIL", "https://github.com/Faiz-1606")
    settings = load_settings()

    verdicts: list[RobotsVerdict] = []
    with PoliteClient(settings.user_agent, Politeness()) as client:
        for company_id, url in CANDIDATE_CAREERS_PAGES:
            v = check(client, company_id, url, settings.user_agent)
            verdicts.append(v)
            flag = {True: "ALLOW", False: "DENY ", None: "?????"}[v.allowed]
            extra = f" crawl-delay={v.crawl_delay}" if v.crawl_delay else ""
            print(f"{flag} {company_id:<16} {v.http_status}{extra}  {v.note}", flush=True)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "checked_at": datetime.now(UTC).isoformat(),
                "user_agent": settings.user_agent,
                "verdicts": [asdict(v) for v in verdicts],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    allowed = sum(1 for v in verdicts if v.allowed)
    print(f"\n{allowed}/{len(verdicts)} careers paths allowed -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
