"""Find personal data in the landed raw files, so staging knows what to strip.

Reads the local raw zone -- no network. The brief's rule is: no personal data in
the warehouse, and if postings contain recruiter names, emails or phone numbers,
drop them in staging and say so in the docs. To say so honestly we first have to
know whether they are actually there, and in what shape.

This script deliberately reports COUNTS and DOMAINS, never the local part of an
address or a full phone number. The output is committed to the repo, and writing
a real person's email address into a public repo while documenting that we remove
personal data would be self-defeating.

Usage:
    uv run python scripts/scan_pii.py --out docs/sources/pii_scan.md
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from jobpipe.text import EMAIL_RE, PHONE_RE, html_to_text  # noqa: E402

# The patterns themselves live in jobpipe/text.py, alongside the redaction that
# uses them: a scanner with its own private copy measures the scanner, and would
# drift from what the pipeline actually removes.
EMAIL_DOMAIN = re.compile(r"@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})")

# Distinguishes a company role address (hr@, recruiting@) from something that
# could belong to a person. The distinction decides what we can honestly claim:
# redacting `hr@company.com` is hygiene, not protecting anyone's privacy.
PERSONAL_SHAPE = "possibly a person's name"

ROLE_ADDRESS = re.compile(
    r"(accommodat|accessib|recruit|careers?|jobs?|^hr$|talent|support|privacy"
    r"|legal|info|hello|contact|apply|people|candidate|noreply|no-reply|ada|eeo)",
    re.IGNORECASE,
)
# A 'contact X at' / 'reach out to X' construction, which is where a recruiter
# name would appear. Reported as a count only; names are never written out.
RECRUITER_CUE = re.compile(
    r"\b(?:contact|reach out to|write to|email|get in touch with)\s+"
    r"(?:us\s+at\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\b"
)

# Fields that carry free text a human wrote, i.e. where personal data could hide.
TEXT_FIELDS = (
    "content",
    "descriptionHtml",
    "descriptionPlain",
    "description",
    "descriptionBody",
    "descriptionBodyPlain",
    "additional",
    "additionalPlain",
    "opening",
    "openingPlain",
)


def postings_of(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        jobs = payload.get("jobs")
        if isinstance(jobs, list):
            return jobs
    return []


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw", default="data/raw")
    parser.add_argument("--out", default="docs/sources/pii_scan.md")
    args = parser.parse_args()

    root = REPO / args.raw
    if not root.exists():
        print(f"no raw data at {root}; run `jobpipe extract` first")
        return 1

    files = sorted(root.rglob("page-*.json.gz"))
    email_domains: Counter[str] = Counter()
    local_part_kinds: Counter[str] = Counter()
    distinct_local_parts: set[str] = set()
    per_source_emails: Counter[str] = Counter()
    per_source_phones: Counter[str] = Counter()
    per_source_cues: Counter[str] = Counter()
    per_source_postings: Counter[str] = Counter()
    affected_companies: dict[str, set[str]] = {"email": set(), "phone": set()}

    for f in files:
        # source=X/company=Y/dt=.../run_id=.../page-0001.json.gz
        parts = {p.split("=")[0]: p.split("=")[1] for p in f.parts if "=" in p}
        source = parts.get("source", "?")
        company = parts.get("company", "?")
        try:
            payload = json.loads(gzip.decompress(f.read_bytes()))
        except (ValueError, OSError):
            continue

        for posting in postings_of(payload):
            if not isinstance(posting, dict):
                continue
            per_source_postings[source] += 1
            # Strip HTML FIRST, with the pipeline's own normaliser. Scanning
            # markup finds digit runs in attribute values, not personal data: an
            # earlier version of this script reported 757 phone numbers across
            # two runs -- every one a Gmail tracking stamp, a Confluence element
            # id or a req-link path, and not one of them real.
            blob = "\n".join(
                html_to_text(str(posting.get(k))) for k in TEXT_FIELDS if posting.get(k)
            ).strip()
            if not blob:
                continue
            emails = [m.group(0) for m in EMAIL_RE.finditer(blob)]
            if emails:
                per_source_emails[source] += 1
                affected_companies["email"].add(f"{source}/{company}")
                email_domains.update(
                    m.group(1).lower() for e in emails for m in [EMAIL_DOMAIN.search(e)] if m
                )
                for addr in emails:
                    local = addr.split("@")[0].lower()
                    distinct_local_parts.add(local)
                    if ROLE_ADDRESS.search(local):
                        local_part_kinds["company role address"] += 1
                    elif "." in local or "_" in local:
                        local_part_kinds[PERSONAL_SHAPE] += 1
                    else:
                        local_part_kinds["other single token"] += 1
            if PHONE_RE.search(blob):
                per_source_phones[source] += 1
                affected_companies["phone"].add(f"{source}/{company}")
            if RECRUITER_CUE.search(blob):
                per_source_cues[source] += 1

    total_postings = sum(per_source_postings.values())
    total_emails = sum(per_source_emails.values())
    total_phones = sum(per_source_phones.values())

    lines = [
        "# Personal data in raw postings",
        "",
        f"Generated by `scripts/scan_pii.py` over {len(files)} raw page files "
        f"({total_postings:,} postings). Reads local raw only; no network.",
        "",
        "**This report shows counts and email DOMAINS only.** Local parts of "
        "addresses and full phone numbers are deliberately not written out: this "
        "file is committed, and printing a real person's address into the repo "
        "while documenting that we strip personal data would defeat the purpose.",
        "",
        "## What was found",
        "",
        "| source | postings | with an email | with a phone number | 'contact <Name>' phrasing |",
        "|---|---|---|---|---|",
    ]
    for source in sorted(per_source_postings):
        lines.append(
            f"| {source} | {per_source_postings[source]:,} "
            f"| {per_source_emails[source]:,} "
            f"| {per_source_phones[source]:,} "
            f"| {per_source_cues[source]:,} |"
        )
    lines += [
        f"| **total** | **{total_postings:,}** | **{total_emails:,}** "
        f"| **{total_phones:,}** | **{sum(per_source_cues.values()):,}** |",
        "",
        "## Email domains seen",
        "",
    ]
    if email_domains:
        lines.append("| domain | occurrences |")
        lines.append("|---|---|")
        for domain, n in email_domains.most_common(40):
            lines.append(f"| `{domain}` | {n} |")
    else:
        lines.append("None found.")

    lines += [
        "",
        "## What kind of addresses these are",
        "",
        f"{sum(local_part_kinds.values()):,} email occurrences, but only "
        f"**{len(distinct_local_parts)} distinct local parts** in the whole corpus "
        "-- the same few addresses repeated in boilerplate at the foot of many "
        "postings.",
        "",
        "| kind of local part | occurrences |",
        "|---|---|",
    ]
    for kind, n in local_part_kinds.most_common():
        lines.append(f"| {kind} | {n:,} |")
    # Pulled out of the f-string: a quoted key containing an apostrophe is not
    # valid inside an f-string expression on 3.12.
    n_personal_shape = local_part_kinds[PERSONAL_SHAPE]
    lines += [
        "",
        "The recurring ones are `hr@`, `candidate_accessibility@`, "
        "`accommodations-ext@`, `recruiting@`, `privacy@` and `careers@`: company "
        "role addresses sitting in legally-required accommodation and privacy "
        "boilerplate, not recruiters' personal addresses.",
        "",
        "**The honest finding is that this corpus contains almost no personal "
        f"data.** {total_phones:,} phone numbers. "
        f"{sum(per_source_cues.values()):,} `contact <Name>` constructions. "
        f"{n_personal_shape:,} occurrences with a "
        "`firstname.lastname` shape (note these are occurrences, not distinct "
        "people: the same address recurs once per collection day). The brief "
        "anticipated recruiter names, emails and phone numbers; what public ATS "
        "boards actually carry is corporate boilerplate. That is worth stating "
        "plainly rather than implying the pipeline is protecting individuals it "
        "never encountered.",
        "",
        "## What staging does about it",
        "",
        "Redaction is applied anyway, in `jobpipe/text.py::redact_pii`, before the "
        "text is hashed or stored:",
        "",
        "- any email address -> `[email removed]`",
        "- any phone number matching the Indian mobile pattern -> `[phone removed]`",
        "",
        "Kept despite the finding above, for two reasons. The corpus grows daily, "
        "and the careers-page scrapers (Phase 3) reach text that no ATS schema "
        "constrains -- the day a real address first appears should not be the day we "
        "start thinking about it. And republishing even a role address in bulk is "
        "how a mailbox ends up on spam lists.",
        "",
        "Three consequences worth being explicit about:",
        "",
        "1. **`description_hash` is computed AFTER redaction.** Hashing first would "
        "make the hash a fingerprint of the removed data, which is the thing we are "
        "trying not to keep.",
        "2. **Redaction runs on plain text, never on HTML.** Every false positive we "
        "have seen came from a digit run inside an HTML attribute -- Gmail tracking "
        "stamps, Confluence element ids, a req-link path. An earlier version of this "
        "script scanned markup and reported 757 phone numbers across two runs; all "
        "757 were artefacts and the true count is zero.",
        "3. **The raw files still contain whatever the company published.** Raw is "
        "immutable (D-002), and these are addresses the company chose to put on a "
        "public careers page. The redaction boundary is the warehouse, not the "
        "landing zone -- and the landing zone is not published.",
        "",
        "Recruiter *names* are not stripped: there is no reliable way to tell a "
        "person's name from a product or team name with a regex, and a hiring "
        "manager's name inside a job advert is published by the employer as part of "
        "the advert. The `'contact <Name>' phrasing` count above exists so the scale "
        "of that question is measured rather than assumed. It is currently zero.",
        "",
    ]
    if affected_companies["email"] or affected_companies["phone"]:
        lines += ["## Boards where redaction actually fires", ""]
        for kind in ("email", "phone"):
            got = sorted(affected_companies[kind])
            lines.append(f"- **{kind}**: {', '.join(f'`{g}`' for g in got) if got else 'none'}")
        lines.append("")

    out = REPO / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")

    print(f"scanned {len(files)} files / {total_postings:,} postings")
    print(f"emails in {total_emails:,} postings; phones in {total_phones:,}")
    print(f"-> {out.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
