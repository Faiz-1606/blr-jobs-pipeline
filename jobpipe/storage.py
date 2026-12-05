"""The raw landing zone: immutable, gzipped, partitioned by source/company/date/run.

Nothing in here ever modifies or deletes a file. The only operation is "write a
new run", which is what makes the warehouse disposable (D-002) and makes re-running
a date non-destructive (D-003): a second run of the same date lands in a sibling
`run_id=` directory rather than overwriting the first.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import secrets
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

# Bumped whenever the shape of what we WRITE changes, so a reader can tell which
# layout a file on disk follows. Not the parser version -- that is per source.
LAYOUT_VERSION = 1

# gzip level 6: measured 6-10x on job-posting JSON, at a fraction of level 9's CPU.
GZIP_LEVEL = 6


def new_run_id(now: datetime | None = None) -> str:
    """A sortable, unique, filesystem-safe run id, e.g. 20261204T143022Z-9f3ab1.

    Timestamp first so `ls` sorts chronologically; a short random suffix so two
    runs started in the same second cannot collide. Kept deliberately short --
    it appears in every raw path, and Windows still has a 260-character limit.
    """
    now = now or datetime.now(UTC)
    return f"{now.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"


@dataclass
class PageRecord:
    """One stored response. Part of the run manifest."""

    file: str
    url: str
    fetched_at: str
    http_status: int | None
    bytes_raw: int
    bytes_stored: int
    # sha256 of the RAW bytes, not the gzip. gzip output varies with level and
    # implementation, so hashing it would make the digest a property of our
    # compression settings rather than of what the server actually sent.
    sha256: str
    n_postings: int | None = None


@dataclass
class RunManifest:
    run_id: str
    source: str
    company_id: str
    board_token: str
    dt: str
    parser_version: str
    layout_version: int = LAYOUT_VERSION
    written_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    pages: list[PageRecord] = field(default_factory=list)

    def to_json(self) -> str:
        d = asdict(self)
        return json.dumps(d, indent=2, sort_keys=False)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class LocalRawStore:
    """Writes the landing zone to a local directory tree.

    The only backend v1 has. S3 was ruled out at Checkpoint 1 (no credentials --
    D-021), and writing an S3 backend we could never test would be speculative
    code. The seam is here: anything that wants to be a store needs `run_dir`,
    `write_page` and `write_manifest`.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def run_dir(self, source: str, company_id: str, dt: date | str, run_id: str) -> Path:
        dt_str = dt.isoformat() if isinstance(dt, date) else str(dt)
        return (
            self.root
            / f"source={source}"
            / f"company={company_id}"
            / f"dt={dt_str}"
            / f"run_id={run_id}"
        )

    def write_page(
        self,
        *,
        source: str,
        company_id: str,
        dt: date | str,
        run_id: str,
        page_index: int,
        content: bytes,
        url: str,
        fetched_at: datetime,
        http_status: int | None,
        extension: str = "json",
        n_postings: int | None = None,
    ) -> PageRecord:
        """Store one response, gzipped, and return its manifest entry."""
        d = self.run_dir(source, company_id, dt, run_id)
        d.mkdir(parents=True, exist_ok=True)
        name = f"page-{page_index:04d}.{extension}.gz"
        packed = gzip.compress(content, compresslevel=GZIP_LEVEL, mtime=0)
        self._write_atomic(d / name, packed)
        return PageRecord(
            file=name,
            url=url,
            fetched_at=fetched_at.isoformat(),
            http_status=http_status,
            bytes_raw=len(content),
            bytes_stored=len(packed),
            sha256=sha256_hex(content),
            n_postings=n_postings,
        )

    def write_manifest(self, manifest: RunManifest) -> Path:
        d = self.run_dir(manifest.source, manifest.company_id, manifest.dt, manifest.run_id)
        d.mkdir(parents=True, exist_ok=True)
        path = d / "_manifest.json"
        self._write_atomic(path, manifest.to_json().encode("utf-8"))
        return path

    def write_bytes(
        self, *, source: str, company_id: str, dt: date | str, run_id: str, name: str, data: bytes
    ) -> Path:
        """Escape hatch for run-level sidecar files, e.g. the fetch log (D-022)."""
        d = self.run_dir(source, company_id, dt, run_id)
        d.mkdir(parents=True, exist_ok=True)
        path = d / name
        self._write_atomic(path, data)
        return path

    @staticmethod
    def _write_atomic(path: Path, data: bytes) -> None:
        """Write via a temp file + rename so a crash mid-write cannot leave a
        truncated file that looks like a valid raw page. os.replace is atomic on
        both Windows and POSIX."""
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
