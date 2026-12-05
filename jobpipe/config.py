"""Runtime configuration, read once from the environment.

Everything that differs between a laptop and GitHub Actions lives here so the
rest of the code never reads os.environ directly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent

# The project URL is baked in rather than configurable: it is an identification
# string, not a setting, and a wrong value makes us anonymous to site owners.
PROJECT_URL = "https://github.com/Faiz-1606/blr-jobs-pipeline"
VERSION = "0.1"


@dataclass(frozen=True)
class Politeness:
    """Per-host request budget. See docs/DECISIONS.md D-010."""

    requests_per_second: float = 1.0
    max_concurrency_per_host: int = 1
    # Read timeout. Measured: Lever response times vary by up to ~20s from one
    # request to the next, independent of payload size -- Hevo 20.7s and Meesho
    # 20.0s on day one, then 1.4s and 0.8s on day two, while a 12 KB board took
    # 11.2s. Greenhouse served 9.4 MB in 2.4s. The brief's 20s sat exactly on
    # Lever's observed worst case, so a normal morning was one hiccup away from
    # being recorded as a failure.
    #
    # Note the reasoning here was wrong at first: from a single run I concluded
    # Lever was slow on *large* boards. A second day falsified it. The value is
    # unchanged, the risk is not -- any Lever board can spike, not just the big
    # ones. See D-024 and D-026.
    timeout_seconds: float = 30.0
    # Connect is deliberately much shorter: a host that will not complete a TCP
    # handshake in 10s is down, and waiting 30s to learn that just delays the
    # other 36 companies.
    connect_timeout_seconds: float = 10.0
    max_retries: int = 4
    # Backoff is base * 2**attempt, then full jitter, capped.
    backoff_base_seconds: float = 1.0
    backoff_cap_seconds: float = 60.0

    @property
    def min_interval_seconds(self) -> float:
        return 1.0 / self.requests_per_second if self.requests_per_second > 0 else 0.0


@dataclass(frozen=True)
class Settings:
    contact_email: str
    storage_backend: str
    local_raw_root: Path
    s3_bucket: str | None
    aws_region: str
    duckdb_path: Path
    politeness: Politeness

    @property
    def user_agent(self) -> str:
        return f"blr-jobs-pipeline/{VERSION} (+{PROJECT_URL}; contact: {self.contact_email})"


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    return float(raw) if raw else default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


def load_settings(*, require_contact: bool = True) -> Settings:
    """Load settings from .env + environment.

    ``require_contact`` exists so unit tests can build Settings without a real
    email, but any code path that actually opens a socket passes True: sending
    unidentified traffic to someone else's server is the one thing we refuse to
    make easy.
    """
    load_dotenv(REPO_ROOT / ".env", override=False)

    contact = os.environ.get("JOBPIPE_CONTACT_EMAIL", "").strip()
    if require_contact and not contact:
        raise RuntimeError(
            "JOBPIPE_CONTACT_EMAIL is not set. The User-Agent must carry a real "
            "contact address so a site owner can reach a human. Copy .env.example "
            "to .env and fill it in."
        )

    backend = os.environ.get("JOBPIPE_STORAGE_BACKEND", "local").strip().lower()
    if backend not in {"local", "s3"}:
        raise RuntimeError(f"JOBPIPE_STORAGE_BACKEND must be 'local' or 's3', got {backend!r}")

    def _path(name: str, default: str) -> Path:
        raw = os.environ.get(name, "").strip() or default
        p = Path(raw)
        return p if p.is_absolute() else REPO_ROOT / p

    return Settings(
        contact_email=contact or "unset@example.invalid",
        storage_backend=backend,
        local_raw_root=_path("JOBPIPE_LOCAL_RAW_ROOT", "data/raw"),
        s3_bucket=(os.environ.get("JOBPIPE_S3_BUCKET", "").strip() or None),
        aws_region=os.environ.get("AWS_REGION", "ap-south-1").strip(),
        duckdb_path=_path("JOBPIPE_DUCKDB_PATH", "data/warehouse.duckdb"),
        politeness=Politeness(
            requests_per_second=_env_float("JOBPIPE_REQUESTS_PER_SECOND", 1.0),
            max_concurrency_per_host=_env_int("JOBPIPE_MAX_CONCURRENCY_PER_HOST", 1),
            timeout_seconds=_env_float("JOBPIPE_TIMEOUT_SECONDS", 20.0),
            max_retries=_env_int("JOBPIPE_MAX_RETRIES", 4),
        ),
    )
