"""Decide which careers pages actually need a browser, before writing a scraper.

Playwright is the expensive tool: a browser download in CI, ~10x the runtime of an
HTTP request, and a parser that breaks when the site redesigns. So the question
"does this page need a browser at all?" is worth asking first. If the postings are
already in the static HTML, selectolax over httpx is the better answer and the
scraper stays trivial.

Reports, per candidate: response size, whether an SPA shell is present, whether
embedded JSON state is present (Next.js/Nuxt pages often ship the whole posting
list in `__NEXT_DATA__`, which is far more stable to parse than rendered DOM), and
whether any posting-like text made it into the static HTML.

Usage:
    uv run python scripts/probe_careers_pages.py --out docs/sources/_careers_probe.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jobpipe.config import Politeness, load_settings  # noqa: E402
from jobpipe.http import PoliteClient  # noqa: E402

# Only companies that ATS discovery confirmed are NOT on Greenhouse, Lever or
# Ashby, and whose robots.txt allowed the path (scripts/check_robots.py).
CANDIDATES: list[tuple[str, str]] = [
    ("phonepe", "https://www.phonepe.com/careers/job-openings/"),
    ("swiggy", "https://careers.swiggy.com/"),
    ("zerodha", "https://careers.zerodha.com/"),
    ("zepto", "https://www.zeptonow.com/careers"),
    ("browserstack", "https://www.browserstack.com/careers"),
    ("postman", "https://www.postman.com/company/careers/"),
    ("juspay", "https://juspay.io/careers"),
]

SPA_MARKERS = [
    ('next_data', re.compile(r'id="__NEXT_DATA__"')),
    ("nuxt", re.compile(r"window\.__NUXT__")),
    ("react_root", re.compile(r'id="(root|__next|app)"')),
    ("apollo_state", re.compile(r"__APOLLO_STATE__")),
    ("json_ld_jobposting", re.compile(r'"@type"\s*:\s*"JobPosting"')),
]

# Words that would appear in a static list of engineering roles. Crude on
# purpose: this only decides "browser or not", it never touches pipeline data.
ROLE_HINT = re.compile(
    r"\b(software engineer|data engineer|backend|sdeb?\s*[123]|senior engineer|"
    r"engineering manager|product manager|data scientist|analyst)\b",
    re.IGNORECASE,
)


@dataclass
class CareersProbe:
    company_id: str
    url: str
    http_status: int | None
    bytes: int
    markers_found: list[str]
    role_hits_in_static_html: int
    sample_role_matches: list[str]
    verdict: str
    error: str | None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="docs/sources/_careers_probe.json")
    parser.add_argument(
        "--save-html",
        default=None,
        help="directory to dump each fetched page, for eyeballing selectors later",
    )
    args = parser.parse_args()

    os.environ.setdefault("JOBPIPE_CONTACT_EMAIL", "https://github.com/Faiz-1606")
    settings = load_settings()

    rows: list[CareersProbe] = []
    with PoliteClient(settings.user_agent, Politeness()) as client:
        for company_id, url in CANDIDATES:
            r = client.get(url)
            html = r.content.decode("utf-8", "replace")
            markers = [name for name, pat in SPA_MARKERS if pat.search(html)]
            matches = ROLE_HINT.findall(html)

            if not r.ok:
                verdict = "unreachable"
            elif len(matches) >= 5:
                verdict = "static html already lists roles -> httpx + selectolax may be enough"
            elif "json_ld_jobposting" in markers:
                verdict = "JobPosting JSON-LD in static html -> parse the structured data"
            elif markers:
                verdict = f"SPA shell ({', '.join(markers)}) -> needs Playwright"
            else:
                verdict = "no roles and no known SPA marker -> inspect by hand"

            rows.append(
                CareersProbe(
                    company_id=company_id,
                    url=url,
                    http_status=r.status,
                    bytes=len(r.content),
                    markers_found=markers,
                    role_hits_in_static_html=len(matches),
                    sample_role_matches=sorted({m.lower() for m in matches})[:6],
                    verdict=verdict,
                    error=r.error,
                )
            )
            print(
                f"{company_id:<14}{r.status} {len(r.content):>8,}B  "
                f"roles={len(matches):<4} markers={','.join(markers) or '-':<28} {verdict}",
                flush=True,
            )

            if args.save_html and r.ok:
                d = Path(args.save_html)
                d.mkdir(parents=True, exist_ok=True)
                (d / f"{company_id}.html").write_text(html, encoding="utf-8")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "probed_at": datetime.now(UTC).isoformat(),
                "note": "Static-HTML probe only. Decides whether a browser is needed; "
                "no pipeline data comes from this script.",
                "probes": [asdict(p) for p in rows],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\n-> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
