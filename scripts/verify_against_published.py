"""Check the local landing zone against the hashes published on the `data` branch.

D-032 publishes the sha256 of every raw page, daily, in commits that are never
rewritten, and claims that this "makes a private corpus checkable by someone who
cannot see it". This script is that claim made executable. Without it the claim
is rhetoric: nobody had ever compared the two.

It answers three questions, which are deliberately kept apart:

- **verified** -- a local file exists and its bytes hash to the published value.
  The raw zone is immutable (D-002) and this is the only evidence of it that
  does not come from the same machine that wrote the files.
- **mismatched** -- a local file exists and does NOT hash to the published
  value. This is the serious one: either the local copy was altered after
  landing, or the manifest is wrong. Either way the immutability claim is false
  for that file.
- **absent** -- the published record describes bytes that are not here. Not
  necessarily an error: a fresh clone has no payload at all. But it is exactly
  the shape of the 2026-12-07 hole, where a CI run landed 8.44 MB on a runner,
  published 37 manifests describing it, and was destroyed (D-040).

The hash is taken over the DECOMPRESSED bytes, because that is what the manifest
records -- gzip output varies with level and implementation, so hashing the
stored file would make the digest a property of our compression settings rather
than of what the server sent.

Usage:
    uv run python scripts/verify_against_published.py
    uv run python scripts/verify_against_published.py --dt 2026-12-07 --require-complete

Exit codes: 0 all good, 1 a hash mismatch, 2 absent payload with
--require-complete, 3 the published branch could not be read.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True)


def published_manifests(ref: str) -> list[tuple[str, dict]]:
    """Every manifest on `ref`, as (path, parsed). Reads git, not the filesystem."""
    listing = git("ls-tree", "-r", "--name-only", ref)
    if listing.returncode != 0:
        raise RuntimeError(listing.stderr.decode("utf-8", "replace").strip())
    out = []
    for path in listing.stdout.decode("utf-8").splitlines():
        if not path.endswith("_manifest.json"):
            continue
        blob = git("show", f"{ref}:{path}")
        if blob.returncode != 0:
            continue
        try:
            out.append((path, json.loads(blob.stdout)))
        except ValueError:
            continue
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", default="origin/data", help="git ref holding the published record")
    ap.add_argument("--raw", default="data/raw", help="local landing zone")
    ap.add_argument("--dt", default="", help="only this observation date")
    ap.add_argument(
        "--require-complete",
        action="store_true",
        help="exit non-zero if any published page has no local payload",
    )
    args = ap.parse_args()

    try:
        manifests = published_manifests(args.ref)
    except RuntimeError as exc:
        print(f"cannot read {args.ref}: {exc}", file=sys.stderr)
        print("try: git fetch origin data", file=sys.stderr)
        return 3

    root = REPO / args.raw
    counts: Counter[str] = Counter()
    mismatches: list[str] = []
    absent_by_run: Counter[str] = Counter()
    bytes_verified = 0

    for _path, m in manifests:
        if args.dt and m.get("dt") != args.dt:
            continue
        run_dir = (
            root
            / f"source={m['source']}"
            / f"company={m['company_id']}"
            / f"dt={m['dt']}"
            / f"run_id={m['run_id']}"
        )
        for page in m.get("pages", []):
            local = run_dir / page["file"]
            if not local.exists():
                counts["absent"] += 1
                absent_by_run[f"{m['dt']}  {m['run_id']}"] += 1
                continue
            try:
                raw = gzip.decompress(local.read_bytes())
            except OSError:
                counts["unreadable"] += 1
                mismatches.append(f"{local.relative_to(REPO)}: not readable as gzip")
                continue
            if hashlib.sha256(raw).hexdigest() == page["sha256"]:
                counts["verified"] += 1
                bytes_verified += len(raw)
            else:
                counts["mismatched"] += 1
                mismatches.append(
                    f"{local.relative_to(REPO)}: local bytes do not match the published sha256"
                )

    scope = f" for dt={args.dt}" if args.dt else ""
    print(f"published record: {args.ref}{scope}")
    print(f"  verified   {counts['verified']:>5}  ({bytes_verified:,} bytes of raw re-hashed)")
    print(f"  mismatched {counts['mismatched'] + counts['unreadable']:>5}")
    print(f"  absent     {counts['absent']:>5}")
    if absent_by_run:
        print("\npublished pages with no local payload, by run:")
        for run, n in sorted(absent_by_run.items()):
            print(f"  {run}  {n} pages")
    if mismatches:
        print("\nMISMATCHES -- the immutability claim is false for these files:")
        for line in mismatches:
            print(f"  {line}")
        return 1
    if counts["absent"] and args.require_complete:
        print("\n--require-complete was set and some published pages have no payload here.")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
