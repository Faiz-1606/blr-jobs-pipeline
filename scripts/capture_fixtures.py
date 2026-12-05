"""Capture real API responses into tests/fixtures/, once.

Tests must never hit the network: a test suite that depends on Greenhouse being
up is not a test suite, and it would also mean running `pytest` sends traffic to
other people's servers.

Trimmed to a handful of postings each, but the postings themselves are kept
VERBATIM -- full descriptions, original field names, original escaping. The whole
value of a real fixture is that it contains the things we would not have thought
to invent: entity-escaped HTML, epoch-millisecond timestamps, a title stored
under `text`.

Where possible we keep a posting whose location mentions Bangalore, since that is
the case every downstream model cares about.

Usage:
    uv run python scripts/capture_fixtures.py
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from jobpipe.config import Politeness, load_settings  # noqa: E402
from jobpipe.extractors import ashby, greenhouse, lever  # noqa: E402
from jobpipe.http import PoliteClient  # noqa: E402

FIXTURES = REPO / "tests" / "fixtures"
BLR = re.compile(r"bangal|bengal", re.IGNORECASE)
KEEP = 3

# Small boards on purpose: a 858-posting board would make a 9 MB fixture, and we
# only need shape, not volume.
TARGETS = [
    ("greenhouse", "groww", greenhouse.board_url("groww")),
    # Yugabyte sends `"metadata": null`, which rejected every posting on eight
    # boards until _coerce.py existed. Kept as a regression fixture: the shape
    # that broke us must stay in the test suite, from a real response.
    ("greenhouse", "yugabyte", greenhouse.board_url("yugabyte")),
    ("lever", "cred", lever.board_url("https://api.lever.co", "cred", limit=100, skip=0)),
    ("ashby", "spotdraft", ashby.board_url("spotdraft")),
]


def pick(items: list[dict]) -> list[dict]:
    """Keep a Bangalore posting first if there is one, then fill to KEEP."""
    blr = [i for i in items if BLR.search(json.dumps(i, default=str))]
    # Keep ONE Bangalore posting first, then fill from everything else -- including
    # the other Bangalore ones. (Excluding all of them is how an earlier version of
    # this ended up writing a 2-posting fixture from a 9-posting board.)
    first = blr[:1]
    others = [i for i in items if i is not first[0]] if first else items
    chosen = (first + others)[:KEEP]
    return chosen or items[:KEEP]


def main() -> int:
    os.environ.setdefault("JOBPIPE_CONTACT_EMAIL", "https://github.com/Faiz-1606")
    settings = load_settings()
    FIXTURES.mkdir(parents=True, exist_ok=True)

    with PoliteClient(settings.user_agent, Politeness()) as client:
        for source, token, url in TARGETS:
            r = client.get(url)
            if not r.ok:
                print(f"FAIL {source}/{token}: {r.error}")
                return 1
            payload = json.loads(r.content)

            if source == "lever":
                trimmed = pick(payload)
            else:
                trimmed = dict(payload)
                trimmed["jobs"] = pick(payload["jobs"])

            out = FIXTURES / f"{source}_{token}.json"
            out.write_text(json.dumps(trimmed, indent=2, ensure_ascii=False), encoding="utf-8")
            n = len(trimmed) if isinstance(trimmed, list) else len(trimmed["jobs"])
            print(f"{source:<11}{token:<12}{n} postings  {out.stat().st_size:>7,}B  -> {out.name}")

    # Hand-built, NOT from the network: the broken cases we need to test for cannot
    # be found in the wild on demand, and we must not wait for a real outage to
    # find out what our validation does.
    (FIXTURES / "greenhouse_malformed.json").write_text(
        json.dumps(
            {
                "jobs": [
                    {"id": 1, "title": "Valid Posting", "absolute_url": "https://x.test/1"},
                    # missing absolute_url -> must be counted invalid, not crash
                    {"id": 2, "title": "No URL"},
                    # missing title
                    {"id": 3, "absolute_url": "https://x.test/3"},
                    # id as a string: Greenhouse sends int, pydantic coerces
                    {"id": "4", "title": "Coercible Id", "absolute_url": "https://x.test/4"},
                    # an unknown field -> allowed, but must be reported as drift
                    {
                        "id": 5,
                        "title": "Future Field",
                        "absolute_url": "https://x.test/5",
                        "brand_new_field_2027": "surprise",
                    },
                ],
                # declared total disagrees with what we sent: must be `partial`
                "meta": {"total": 99},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print("hand-built  malformed   5 postings  -> greenhouse_malformed.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
