"""Measure what a day of raw data actually costs, per source.

Needed to answer a real question at Checkpoint 1: does the raw landing zone go to
S3 or to an orphan `data` branch in git? That depends on bytes per day, and
guessing at bytes per day is exactly the kind of invented number this project is
not allowed to produce.

Measures a small sample of boards with full content, then reports
bytes-per-posting (raw and gzipped) per source so the total can be extrapolated
from the posting counts discovery already gave us.

Usage:
    uv run python scripts/measure_payloads.py --out docs/sources/_payload_sizes.json
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jobpipe.config import Politeness, load_settings  # noqa: E402
from jobpipe.http import PoliteClient  # noqa: E402

# A big board and a small one per source, so bytes-per-posting is not read off a
# single outlier. These are the real URLs the extractor will use, content and all.
SAMPLES: list[tuple[str, str, str]] = [
    (
        "greenhouse",
        "databricks",
        "https://boards-api.greenhouse.io/v1/boards/databricks/jobs?content=true",
    ),
    (
        "greenhouse",
        "groww",
        "https://boards-api.greenhouse.io/v1/boards/groww/jobs?content=true",
    ),
    ("lever", "meesho", "https://api.lever.co/v0/postings/meesho?mode=json"),
    ("lever", "cred", "https://api.lever.co/v0/postings/cred?mode=json"),
    (
        "ashby",
        "snowflake",
        "https://api.ashbyhq.com/posting-api/job-board/snowflake?includeCompensation=true",
    ),
    (
        "ashby",
        "sarvam",
        "https://api.ashbyhq.com/posting-api/job-board/sarvam?includeCompensation=true",
    ),
]


@dataclass
class Measurement:
    source: str
    board_token: str
    url: str
    http_status: int | None
    n_postings: int
    raw_bytes: int
    gzip_bytes: int
    raw_bytes_per_posting: float
    gzip_bytes_per_posting: float
    compression_ratio: float


def count_postings(source: str, payload) -> int:
    if source == "lever":
        return len(payload) if isinstance(payload, list) else 0
    return len(payload.get("jobs", [])) if isinstance(payload, dict) else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="docs/sources/_payload_sizes.json")
    args = parser.parse_args()

    os.environ.setdefault("JOBPIPE_CONTACT_EMAIL", "https://github.com/Faiz-1606")
    settings = load_settings()

    rows: list[Measurement] = []
    with PoliteClient(settings.user_agent, Politeness()) as client:
        for source, token, url in SAMPLES:
            r = client.get(url)
            if not r.ok:
                print(f"FAIL {source}/{token}: {r.error}")
                continue
            # gzip level 6 is what the landing zone will use: near-best ratio for
            # text at a fraction of level 9's CPU.
            packed = gzip.compress(r.content, compresslevel=6)
            n = count_postings(source, json.loads(r.content))
            m = Measurement(
                source=source,
                board_token=token,
                url=url,
                http_status=r.status,
                n_postings=n,
                raw_bytes=len(r.content),
                gzip_bytes=len(packed),
                raw_bytes_per_posting=round(len(r.content) / n, 1) if n else 0.0,
                gzip_bytes_per_posting=round(len(packed) / n, 1) if n else 0.0,
                compression_ratio=round(len(r.content) / len(packed), 2) if packed else 0.0,
            )
            rows.append(m)
            print(
                f"{source:<11}{token:<12}{n:>5} jobs  "
                f"raw={m.raw_bytes:>9,}  gz={m.gzip_bytes:>8,}  "
                f"gz/posting={m.gzip_bytes_per_posting:>7,.0f}B  x{m.compression_ratio}",
                flush=True,
            )

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "measured_at": datetime.now(UTC).isoformat(),
                "gzip_level": 6,
                "measurements": [asdict(m) for m in rows],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\n-> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
