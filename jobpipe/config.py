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
        """The real identification string. Goes in the HTTP header, nowhere else.

        Site owners who see our traffic get a working address. That is the whole
        point of D-016, and it is why this carries the maintainer's own email.
        """
        return f"blr-jobs-pipeline/{VERSION} (+{PROJECT_URL}; contact: {self.contact_email})"

    @property
    def user_agent_redacted(self) -> str:
        """The same string with the address removed, for anything we publish.

        Used by the run report and by the CLI's own stdout. Both end up
        somewhere public: `reports/run_<date>.md` is committed, and a public
        repository's Actions logs are world-readable.

        Sending an address to 37 boards in a request header is the deal we made
        with those boards. Committing it to a git repository and printing it
        into public CI logs is a different and much larger exposure -- it is how
        a mailbox ends up on spam lists, which is the argument this project
        already makes in docs/sources/pii_scan.md for redacting the addresses it
        finds in postings. Applying that reasoning to other people's addresses
        but not to its own would be incoherent. See D-030.

        Anyone who needs the exact value reads .env or the repository secret.

        The published form deliberately contains no address at all -- not even a
        domain. It used to read `f...@example.com`, keeping the domain on the
        argument that it showed what kind of channel was used and let a reader
        spot a contact change between runs. Phase 2's publication gate
        (`scripts/check_publishable.py`) refused this project's own run report on
        its first run, because `f...@example.com` matches an email regex exactly
        as a real address does. That forced the question of what the surviving
        character and domain actually bought a reader, and the answer was
        nothing: it identified the mail provider, revealed the first letter, and
        was indistinguishable from a leak to every scanner that will ever read
        this repository. A redaction that cannot be told apart from the thing it
        redacts is not a redaction. See D-033, which reverses that part of D-030.
        """
        if not self.contact_email:
            return f"blr-jobs-pipeline/{VERSION} (+{PROJECT_URL}; contact: unset)"
        return (
            f"blr-jobs-pipeline/{VERSION} (+{PROJECT_URL}; "
            f"contact: withheld, reachable via the project URL)"
        )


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

    # One instance of the recorded defaults, read rather than re-typed.
    _defaults = Politeness()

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
        # Defaults come from the Politeness dataclass, never from literals
        # repeated here. They diverged once: D-024 raised the read timeout to
        # 30 s and the dataclass was updated, but this call still passed an
        # explicit 20.0, which silently won whenever the env var was unset --
        # so the 2026-12-04 and 2026-12-05 runs both used 20 s while the code
        # and the decision log said 30 s. `_defaults` makes that impossible.
        politeness=Politeness(
            requests_per_second=_env_float(
                "JOBPIPE_REQUESTS_PER_SECOND", _defaults.requests_per_second
            ),
            max_concurrency_per_host=_env_int(
                "JOBPIPE_MAX_CONCURRENCY_PER_HOST", _defaults.max_concurrency_per_host
            ),
            timeout_seconds=_env_float("JOBPIPE_TIMEOUT_SECONDS", _defaults.timeout_seconds),
            connect_timeout_seconds=_env_float(
                "JOBPIPE_CONNECT_TIMEOUT_SECONDS", _defaults.connect_timeout_seconds
            ),
            max_retries=_env_int("JOBPIPE_MAX_RETRIES", _defaults.max_retries),
        ),
    )
