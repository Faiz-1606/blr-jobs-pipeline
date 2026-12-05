"""Turn discovery results into dbt/seeds/companies.csv.

The company list is a curated artifact, but the *facts* in it (does this board
exist, how many postings, when was that true) come from
docs/sources/_discovery.json -- a real run, not memory. This script joins the two
so every row in the seed is traceable to a probe, and writes an audit of the
candidates that were rejected and why.

Run after scripts/discover_ats.py:
    uv run python scripts/build_companies_seed.py
"""

from __future__ import annotations

import csv
import json
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

DISCOVERY = REPO / "docs" / "sources" / "_discovery.json"
PAYLOADS = REPO / "docs" / "sources" / "_payload_sizes.json"
SEED_OUT = REPO / "dbt" / "seeds" / "companies.csv"
AUDIT_OUT = REPO / "docs" / "sources" / "company_selection.md"


@dataclass
class Pick:
    company_id: str
    name: str
    ats: str
    board_token: str
    careers_url: str
    notes: str


# ---------------------------------------------------------------------------
# INCLUDED. Every (ats, board_token) here must appear as a live 200 in
# _discovery.json or the script fails -- that check is the point.
# ---------------------------------------------------------------------------
INCLUDE: list[Pick] = [
    # -- Greenhouse -----------------------------------------------------------
    Pick(
        "razorpay",
        "Razorpay",
        "greenhouse",
        "razorpaysoftwareprivatelimited",
        "https://razorpay.com/jobs/",
        "Bangalore HQ fintech. Board token is the legal entity name.",
    ),
    Pick(
        "groww", "Groww", "greenhouse", "groww", "https://groww.in/careers", "Bangalore HQ fintech."
    ),
    Pick(
        "hackerrank",
        "HackerRank",
        "greenhouse",
        "hackerrank",
        "https://www.hackerrank.com/careers",
        "Bangalore engineering centre.",
    ),
    Pick(
        "inmobi",
        "InMobi",
        "greenhouse",
        "inmobi",
        "https://www.inmobi.com/company/careers",
        "Bangalore HQ adtech.",
    ),
    Pick(
        "observeai",
        "Observe.AI",
        "greenhouse",
        "observeai",
        "https://www.observe.ai/careers",
        "Bangalore engineering, conversational AI.",
    ),
    Pick(
        "netradyne",
        "Netradyne",
        "greenhouse",
        "netradyne",
        "https://www.netradyne.com/careers",
        "Bangalore engineering, edge CV/ML.",
    ),
    Pick(
        "turing",
        "Turing",
        "greenhouse",
        "turing",
        "https://www.turing.com/careers",
        "Remote-first with large India presence.",
    ),
    Pick(
        "databricks",
        "Databricks",
        "greenhouse",
        "databricks",
        "https://www.databricks.com/company/careers",
        "Bangalore engineering site. Largest board in the set.",
    ),
    Pick(
        "stripe",
        "Stripe",
        "greenhouse",
        "stripe",
        "https://stripe.com/jobs",
        "Bangalore engineering hub.",
    ),
    Pick(
        "cloudflare",
        "Cloudflare",
        "greenhouse",
        "cloudflare",
        "https://www.cloudflare.com/careers/",
        "Bangalore office.",
    ),
    Pick(
        "mongodb",
        "MongoDB",
        "greenhouse",
        "mongodb",
        "https://www.mongodb.com/company/careers",
        "Gurgaon + Bangalore.",
    ),
    Pick(
        "elastic",
        "Elastic",
        "greenhouse",
        "elastic",
        "https://www.elastic.co/careers",
        "Distributed; India roles posted regularly.",
    ),
    Pick(
        "twilio",
        "Twilio",
        "greenhouse",
        "twilio",
        "https://www.twilio.com/en-us/company/jobs",
        "Bangalore office.",
    ),
    Pick(
        "gitlab",
        "GitLab",
        "greenhouse",
        "gitlab",
        "https://about.gitlab.com/jobs/",
        "All-remote; India-eligible roles.",
    ),
    Pick(
        "datadog",
        "Datadog",
        "greenhouse",
        "datadog",
        "https://careers.datadoghq.com/",
        "India presence; few BLR roles at verification.",
    ),
    Pick(
        "starburst",
        "Starburst",
        "greenhouse",
        "starburst",
        "https://www.starburst.io/careers/",
        "Trino/data platform. India roles posted.",
    ),
    Pick(
        "fivetran",
        "Fivetran",
        "greenhouse",
        "fivetran",
        "https://www.fivetran.com/careers",
        "Bangalore engineering. Directly relevant to data engineering.",
    ),
    Pick(
        "grafana",
        "Grafana Labs",
        "greenhouse",
        "grafanalabs",
        "https://grafana.com/about/careers/",
        "Remote-first, India roles.",
    ),
    Pick(
        "figma",
        "Figma",
        "greenhouse",
        "figma",
        "https://www.figma.com/careers/",
        "India presence growing.",
    ),
    Pick(
        "yugabyte",
        "Yugabyte",
        "greenhouse",
        "yugabyte",
        "https://www.yugabyte.com/careers/",
        "Bangalore engineering. Kept as control: 0 BLR roles at verification.",
    ),
    Pick(
        "harness",
        "Harness",
        "greenhouse",
        "harnessinc",
        "https://www.harness.io/company/careers",
        "Bangalore engineering centre. Token is 'harnessinc', not 'harness'.",
    ),
    Pick(
        "sigmoid",
        "Sigmoid",
        "greenhouse",
        "sigmoid",
        "https://www.sigmoid.com/careers/",
        "Bangalore data-engineering services firm. Highest BLR share in the set.",
    ),
    Pick(
        "rubrik",
        "Rubrik",
        "greenhouse",
        "rubrik",
        "https://www.rubrik.com/company/careers",
        "Large Bangalore engineering centre.",
    ),
    Pick(
        "alphasense",
        "AlphaSense",
        "greenhouse",
        "alphasense",
        "https://www.alpha-sense.com/careers/",
        "India engineering; BLR roles present at verification.",
    ),
    # -- Lever ----------------------------------------------------------------
    Pick("cred", "CRED", "lever", "cred", "https://careers.cred.club/", "Bangalore HQ fintech."),
    Pick(
        "meesho",
        "Meesho",
        "lever",
        "meesho",
        "https://www.meesho.io/jobs",
        "Bangalore HQ e-commerce. 57/60 postings BLR at verification.",
    ),
    Pick(
        "mindtickle",
        "Mindtickle",
        "lever",
        "mindtickle",
        "https://www.mindtickle.com/careers/",
        "Pune + Bangalore.",
    ),
    Pick(
        "hevodata",
        "Hevo Data",
        "lever",
        "hevodata",
        "https://hevodata.com/careers/",
        "Bangalore HQ data-pipeline product. Token 'hevo' is a DIFFERENT company.",
    ),
    # -- Ashby ----------------------------------------------------------------
    Pick(
        "atlan",
        "Atlan",
        "ashby",
        "atlan",
        "https://atlan.com/careers/",
        "India-founded data catalog. Kept as control: 0 BLR roles at verification.",
    ),
    Pick(
        "sarvam",
        "Sarvam AI",
        "ashby",
        "sarvam",
        "https://www.sarvam.ai/careers",
        "Bangalore HQ Indic LLM lab. Token is 'sarvam', not 'sarvamai'.",
    ),
    Pick(
        "tekion",
        "Tekion",
        "ashby",
        "tekion",
        "https://tekion.com/careers",
        "Large Bangalore engineering centre.",
    ),
    Pick(
        "spotdraft",
        "SpotDraft",
        "ashby",
        "spotdraft",
        "https://www.spotdraft.com/careers",
        "Bangalore HQ legal tech.",
    ),
    Pick(
        "snowflake",
        "Snowflake",
        "ashby",
        "snowflake",
        "https://careers.snowflake.com/",
        "Pune + Bangalore. Large board.",
    ),
    Pick(
        "clickhouse",
        "ClickHouse",
        "ashby",
        "clickhouse",
        "https://clickhouse.com/company/careers",
        "India engineering; analytics database.",
    ),
    Pick(
        "temporal",
        "Temporal",
        "ashby",
        "temporal",
        "https://temporal.io/careers",
        "India roles posted; workflow orchestration.",
    ),
    Pick(
        "redis",
        "Redis",
        "ashby",
        "redis",
        "https://redis.io/careers/",
        "Bangalore office. Kept as control: 0 BLR roles at verification.",
    ),
    Pick(
        "airbyte",
        "Airbyte",
        "ashby",
        "airbyte",
        "https://airbyte.com/careers",
        "Remote-first data integration. Kept as control: 0 BLR roles at verification.",
    ),
]

# ---------------------------------------------------------------------------
# CAREERS PAGES (Playwright). Confirmed NOT on any of the three ATSs, and
# robots.txt-allowed (docs/sources/_robots.json). Board token is empty.
# ---------------------------------------------------------------------------
CAREERS_PAGES: list[Pick] = [
    Pick(
        "swiggy",
        "Swiggy",
        "careers_page",
        "",
        "https://careers.swiggy.com/",
        "Bangalore HQ. 865-byte SPA shell, React root: nothing to parse without a browser.",
    ),
    Pick(
        "zerodha",
        "Zerodha",
        "careers_page",
        "",
        "https://careers.zerodha.com/",
        "Bangalore HQ. 974-byte SPA shell, React root. No robots.txt at all (404).",
    ),
    Pick(
        "phonepe",
        "PhonePe",
        "careers_page",
        "",
        "https://www.phonepe.com/careers/job-openings/",
        "Bangalore HQ. 227 KB static shell but zero roles in HTML: postings arrive by XHR.",
    ),
]

# ---------------------------------------------------------------------------
# REJECTED, with the reason. Kept in the repo because "we checked and said no"
# is information, and because a future re-run should not re-litigate these.
# ---------------------------------------------------------------------------
REJECTED: list[tuple[str, str, str, str]] = [
    (
        "slice",
        "greenhouse",
        "slice",
        "WRONG COMPANY. 18 postings, all 'Customer Experience Representative', no India "
        "locations. This is a US company, not the Bangalore fintech slice.",
    ),
    (
        "eternal-zomato",
        "lever",
        "eternal",
        "WRONG COMPANY. 4 postings: 'Performance Team - Open Interest - NYC/SF', "
        "'Performance Technician'. An American motorsport/performance shop, not Eternal (Zomato).",
    ),
    (
        "porter-gh",
        "greenhouse",
        "porter",
        "WRONG COMPANY. 5 postings: 'Event Coordinator', 'Experience Design Manager'. "
        "Not the Bangalore logistics company Porter.",
    ),
    (
        "porter-lever",
        "lever",
        "porter",
        "WRONG COMPANY. 11 postings: 'Certified Medical Coder - Risk Adjustment', "
        "'Healthcare Coordinator'. A US healthcare company.",
    ),
    (
        "hevo-short",
        "lever",
        "hevo",
        "WRONG COMPANY. 1 posting: 'VP of Power Electronics Role'. Not Hevo Data; "
        "the correct token is 'hevodata'.",
    ),
    (
        "coinbase",
        "greenhouse",
        "coinbase",
        "No Bangalore signal: 264 postings, 0 matching Bangalore at verification, and no "
        "Bangalore engineering site. A 264-posting board fetched daily for nothing.",
    ),
    (
        "notion",
        "ashby",
        "notion",
        "No Bangalore signal: 176 postings, 0 matching Bangalore. India presence is not Bangalore.",
    ),
    ("plaid", "ashby", "plaid", "No Bangalore signal: 145 postings, 0 matching Bangalore."),
    (
        "chainguard",
        "greenhouse",
        "chainguard",
        "No Bangalore signal: 105 postings, 0 matching Bangalore.",
    ),
    ("vercel", "greenhouse", "vercel", "No Bangalore signal: 82 postings, 0 matching Bangalore."),
    ("gong", "greenhouse", "gongio", "No Bangalore signal: 76 postings, 0 matching Bangalore."),
    (
        "sentry",
        "ashby",
        "sentry",
        "No Bangalore signal: 39 postings, 0 matching Bangalore, no India office.",
    ),
    (
        "singlestore",
        "greenhouse",
        "singlestore",
        "No Bangalore signal: 39 postings, 0 matching Bangalore. India engineering is Pune.",
    ),
    (
        "druva",
        "greenhouse",
        "druva",
        "No Bangalore signal: 15 postings, 0 matching Bangalore. India engineering is Pune.",
    ),
    (
        "zepto",
        "careers_page",
        "",
        "Careers page returned HTTP 202 with a zero-byte body -- a bot-challenge or queue "
        "response. We do not work around bot protection, so Zepto is out.",
    ),
]


def load_hits() -> dict[tuple[str, str], dict]:
    data = json.loads(DISCOVERY.read_text(encoding="utf-8"))
    hits: dict[tuple[str, str], dict] = {}
    for p in data["probes"]:
        if p["http_status"] == 200 and (p["n_postings"] or 0) > 0:
            hits[(p["ats"], p["token"])] = p
    return hits, data["probed_at"][:10]


def main() -> int:
    hits, verified_on = load_hits()

    missing = [(p.ats, p.board_token) for p in INCLUDE if (p.ats, p.board_token) not in hits]
    if missing:
        print("REFUSING to write the seed: these picks are not live 200s in discovery:")
        for ats, token in missing:
            print(f"  {ats}/{token}")
        return 1

    SEED_OUT.parent.mkdir(parents=True, exist_ok=True)
    with SEED_OUT.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(
            ["company_id", "name", "ats", "board_token", "careers_url", "verified_on", "notes"]
        )
        for p in INCLUDE:
            hit = hits[(p.ats, p.board_token)]
            note = f"{p.notes} Verified: {hit['n_postings']} postings, {hit['n_blr_hint']} BLR-matching."
            w.writerow(
                [p.company_id, p.name, p.ats, p.board_token, p.careers_url, verified_on, note]
            )
        for p in CAREERS_PAGES:
            w.writerow(
                [p.company_id, p.name, p.ats, p.board_token, p.careers_url, verified_on, p.notes]
            )

    total = len(INCLUDE) + len(CAREERS_PAGES)
    postings = sum(hits[(p.ats, p.board_token)]["n_postings"] for p in INCLUDE)
    blr = sum(hits[(p.ats, p.board_token)]["n_blr_hint"] for p in INCLUDE)

    # Volume estimate from the measured bytes-per-posting, not from a guess.
    per_source: dict[str, float] = {}
    if PAYLOADS.exists():
        pay = json.loads(PAYLOADS.read_text(encoding="utf-8"))
        for m in pay["measurements"]:
            per_source.setdefault(m["source"], []).append(m["gzip_bytes_per_posting"])
        per_source = {k: sum(v) / len(v) for k, v in per_source.items()}

    est_bytes = 0.0
    by_source: dict[str, int] = {}
    for p in INCLUDE:
        n = hits[(p.ats, p.board_token)]["n_postings"]
        by_source[p.ats] = by_source.get(p.ats, 0) + n
        est_bytes += n * per_source.get(p.ats, 1400.0)

    lines = [
        "# Company selection",
        "",
        f"Generated by `scripts/build_companies_seed.py` from `_discovery.json` "
        f"(probed {verified_on}). Do not hand-edit `dbt/seeds/companies.csv`; "
        f"edit the tables in that script and re-run.",
        "",
        "## Included",
        "",
        f"- **{total} companies**: {len(INCLUDE)} on public ATS APIs + "
        f"{len(CAREERS_PAGES)} careers pages scraped with Playwright.",
        f"- **{postings:,} postings** on those boards at verification, of which "
        f"**{blr:,}** matched a Bangalore string.",
        "",
        "| source | companies | postings at verification |",
        "|---|---|---|",
    ]
    for ats in ("greenhouse", "lever", "ashby"):
        c = sum(1 for p in INCLUDE if p.ats == ats)
        lines.append(f"| {ats} | {c} | {by_source.get(ats, 0):,} |")
    lines += [
        f"| careers_page | {len(CAREERS_PAGES)} | unknown until Phase 3 |",
        "",
        "## Measured daily volume",
        "",
        "Using the gzipped bytes-per-posting measured in `_payload_sizes.json`"
        + (
            " (" + ", ".join(f"{k}: {v:,.0f} B" for k, v in sorted(per_source.items())) + ")"
            if per_source
            else ""
        )
        + ":",
        "",
        f"- **~{est_bytes / 1e6:.1f} MB per day** gzipped, across the {len(INCLUDE)} API boards.",
        f"- **~{est_bytes * 30 / 1e6:.0f} MB per 30 days**, **~{est_bytes * 365 / 1e9:.2f} GB per year**.",
        "",
        "This is the number the storage decision (D-017) turns on.",
        "",
        "## Rejected candidates",
        "",
        "| candidate | ats | token | reason |",
        "|---|---|---|---|",
    ]
    for name, ats, token, reason in REJECTED:
        lines.append(f"| {name} | {ats} | `{token or '-'}` | {reason} |")
    lines += [
        "",
        "## Probed and not found on any of the three ATSs",
        "",
        "These were probed with one or more slug guesses and returned 404 everywhere. "
        "A 404 proves the *guessed token* is wrong, not that the company is absent from "
        "that ATS, so this list is a starting point for careers-page scraping rather "
        "than a conclusion:",
        "",
    ]
    tried = {p["company"] for p in json.loads(DISCOVERY.read_text(encoding="utf-8"))["probes"]}
    found = {p.name for p in INCLUDE}
    not_found = sorted(tried - found - {"Slice", "Eternal (Zomato)", "Porter", "Hevo Data"})
    lines.append(", ".join(not_found) + ".")
    lines.append("")

    AUDIT_OUT.write_text("\n".join(lines), encoding="utf-8")

    print(f"wrote {SEED_OUT.relative_to(REPO)}  ({total} companies)")
    print(f"wrote {AUDIT_OUT.relative_to(REPO)}")
    print(f"\n{postings:,} postings/day across API boards; {blr:,} BLR-matching")
    print(
        f"estimated raw volume: {est_bytes / 1e6:.1f} MB/day gzipped, {est_bytes * 365 / 1e9:.2f} GB/year"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
