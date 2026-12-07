"""Gate every file before it reaches the public `data` branch.

The `data` branch lives in a public repository (D-018), so anything committed to
it is published to the world and stays in git history forever. Two things must
never get there:

1. **Raw payload bytes.** `docs/sources/pii_scan.md` measured 3,179 email
   occurrences across the landed corpus. They are overwhelmingly company role
   addresses in accommodation boilerplate, but two occurrences have a
   `firstname.lastname` shape, and republishing even a role address in bulk is
   how a mailbox ends up on a spam list. See D-032.
2. **The maintainer's own contact address.** It belongs in the request header
   and nowhere else (D-030).

So publication is an allowlist, not a filter: a file is published only if its
path matches a known-safe shape AND its contents survive the scan. Anything
unrecognised aborts the publish rather than being skipped, because a silent skip
is how a corpus quietly becomes incomplete.

Reads a staging directory; touches nothing else. No network.

Usage:
    uv run python scripts/check_publishable.py <staging-dir>
    uv run python scripts/check_publishable.py <staging-dir> --commit-message --dt 2026-12-07
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from fnmatch import fnmatch
from pathlib import Path

from dotenv import load_dotenv

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from jobpipe.config import REPO_ROOT  # noqa: E402
from jobpipe.text import EMAIL_RE  # noqa: E402

# Exactly what may be published, by path shape. Provenance and the run report:
# facts ABOUT a fetch, not the bytes the board returned.
ALLOWED = (
    "raw/source=*/company=*/dt=*/run_id=*/_manifest.json",
    "raw/source=*/company=*/dt=*/run_id=*/_fetch_runs.jsonl",
    "reports/run_*.md",
    "README.md",
    ".gitattributes",
)

# Named separately so the error message can say WHY, not just "not allowed".
# These are the payload, and the payload is what carries other people's text.
PAYLOAD = ("*.gz", "*page-*", "*.duckdb", "*.parquet", "*.csv")

# One day of provenance, measured over the three Phase 1 runs: 74-76 files,
# ~43.5 KB, plus a ~3 KB report. A single raw page file is usually larger than
# that on its own, so this ceiling trips the moment payload leaks in.
DEFAULT_MAX_BYTES = 2 * 1024 * 1024

TEXT_SUFFIXES = {".json", ".jsonl", ".md"}


def _is_text(path: Path) -> bool:
    return path.suffix in TEXT_SUFFIXES or path.name == ".gitattributes"


def staged_files(stage: Path) -> list[Path]:
    return sorted(p for p in stage.rglob("*") if p.is_file())


def check(stage: Path, max_bytes: int, contact: str | None) -> list[str]:
    """Return a list of reasons the staging tree must not be published."""
    problems: list[str] = []
    files = staged_files(stage)
    if not files:
        return ["staging directory is empty: there is nothing to publish"]

    # The address is compared in two forms. The full address is the obvious leak;
    # the bare local part is the one that slips through, because a line reading
    # "contact: <local part>" exposes the mailbox without containing the address.
    needles: list[tuple[str, str]] = []
    if contact:
        needles.append(("the configured contact address", contact.lower()))
        local = contact.partition("@")[0].lower()
        if len(local) >= 4:
            needles.append(("the local part of the contact address", local))

    total = 0
    for path in files:
        rel = path.relative_to(stage).as_posix()
        total += path.stat().st_size

        if any(fnmatch(rel, pat) or fnmatch(path.name, pat) for pat in PAYLOAD):
            problems.append(
                f"{rel}: raw payload must not be published -- the data branch "
                f"carries provenance only (D-032)"
            )
            continue
        if not any(fnmatch(rel, pat) for pat in ALLOWED):
            problems.append(f"{rel}: not in the publication allowlist")
            continue
        if not _is_text(path):
            problems.append(f"{rel}: unexpected non-text file in a provenance tree")
            continue

        try:
            body = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError) as exc:
            problems.append(f"{rel}: could not be read as UTF-8 text ({exc.__class__.__name__})")
            continue

        # Count only. The whole point is not to write the address anywhere, and
        # a CI log for a public repository is somewhere.
        hits = len(EMAIL_RE.findall(body))
        if hits:
            problems.append(f"{rel}: contains {hits} email address(es)")
        low = body.lower()
        for label, needle in needles:
            if needle in low:
                problems.append(f"{rel}: contains {label}")

    if total > max_bytes:
        problems.append(
            f"staged {total:,} bytes, over the {max_bytes:,}-byte ceiling: "
            f"this is provenance, so something larger than provenance got in"
        )
    return problems


def read_fetch_runs(stage: Path) -> list[dict]:
    records: list[dict] = []
    for path in sorted(stage.rglob("_fetch_runs.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    records.append(json.loads(line))
                except ValueError:
                    continue
    return records


def commit_message(stage: Path, dt: str) -> str:
    """The commit message, built from the records being committed.

    Derived rather than passed in, so the subject line cannot disagree with the
    files underneath it -- the same reason the run report is generated from the
    fetch log instead of from whatever the CLI printed.
    """
    records = read_fetch_runs(stage)
    status = Counter(r.get("status", "?") for r in records)
    postings = sum(int(r.get("n_postings") or 0) for r in records)
    run_ids = sorted({str(r.get("run_id")) for r in records if r.get("run_id")})

    subject = (
        f"data({dt}): {len(records)} boards, {status['success']} success, {postings:,} postings"
    )
    body = [
        "",
        f"run_id: {', '.join(run_ids) if run_ids else 'unknown'}",
        f"success={status['success']} partial={status['partial']} failed={status['failed']}"
        f"  postings={postings:,}",
        "",
        "Manifests, fetch logs and the run report. The raw payload is deliberately",
        "not in this branch: the repository is public and the landed pages carry",
        "text other companies published (D-032).",
    ]
    run_url = os.environ.get("JOBPIPE_RUN_URL", "").strip()
    if run_url:
        body += ["", f"workflow run: {run_url}"]
    return "\n".join([subject, *body])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", type=Path, help="directory holding exactly what would be committed")
    ap.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument(
        "--commit-message",
        action="store_true",
        help="print the commit message for this staging tree and nothing else",
    )
    ap.add_argument("--dt", default="", help="observation date, required with --commit-message")
    args = ap.parse_args()

    stage = args.stage.resolve()
    if not stage.is_dir():
        print(f"not a directory: {stage}", file=sys.stderr)
        return 2

    if args.commit_message:
        if not args.dt:
            print("--commit-message requires --dt", file=sys.stderr)
            return 2
        print(commit_message(stage, args.dt))
        return 0

    # Read from the environment rather than taking it as an argument: a command
    # line is visible in `ps` and in CI logs.
    #
    # .env is loaded first so a publish run from a laptop gets the same check as
    # one from CI. Without this the local run reported "not set in this
    # environment, so not checked for" and skipped the most important check it
    # has -- quietly, and only in the place where a human is watching least.
    load_dotenv(REPO_ROOT / ".env", override=False)
    contact = os.environ.get("JOBPIPE_CONTACT_EMAIL", "").strip() or None
    problems = check(stage, args.max_bytes, contact)

    if not args.quiet:
        files = staged_files(stage)
        total = sum(p.stat().st_size for p in files)
        kinds: dict[str, list[int]] = {}
        for p in files:
            key = "run report" if p.parent.name == "reports" else p.name
            kinds.setdefault(key, []).append(p.stat().st_size)
        print(f"staged {len(files)} files, {total:,} bytes")
        for key in sorted(kinds):
            sizes = kinds[key]
            print(f"  {len(sizes):>4} x {key:<20} {sum(sizes):>9,} bytes")
        if contact:
            print("contact address: configured, and checked for (never printed)")
        else:
            print("contact address: not set in this environment, so not checked for")

    if problems:
        print("\nREFUSING TO PUBLISH:", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    if not args.quiet:
        print("gate: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
