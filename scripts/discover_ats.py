"""Phase 0 discovery: work out which ATS each candidate company uses.

This is a one-shot research tool, not part of the daily pipeline. It probes the
three public job-board APIs for each candidate slug and reports which
combination answers 200 with a non-empty board. The durable output is
dbt/seeds/companies.csv; this script is kept in the repo so the company list can
be re-derived and re-verified later instead of being folk knowledge.

Deliberately light on the servers we are about to ask a favour of:
  * Greenhouse is probed WITHOUT content=true -- we only need to know the board
    exists and how big it is, so there is no reason to make them serialise every
    job description.
  * Probes are grouped by host so PoliteClient's per-host throttle does the work
    and we never have two requests in flight to the same place.

Usage:
    uv run python scripts/discover_ats.py --out docs/sources/_discovery.json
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

# Candidate companies: every one is here because it plausibly has a Bangalore
# engineering presence. The ATS column is UNKNOWN for all of them on purpose --
# the whole point of this script is that we do not trust memory about which
# company uses which board. Second slug is an alternative spelling to try.
CANDIDATES: list[tuple[str, list[str]]] = [
    # --- Indian product companies / startups --------------------------------
    ("Razorpay", ["razorpay", "razorpaysoftwareprivatelimited"]),
    ("CRED", ["cred", "dreamplug"]),
    ("Groww", ["groww", "nextbillion"]),
    ("Meesho", ["meesho", "meeshotechnology"]),
    ("PhonePe", ["phonepe"]),
    ("Swiggy", ["swiggy", "bundl"]),
    ("Zepto", ["zepto", "kiranakart"]),
    ("Postman", ["postman", "getpostman"]),
    ("Freshworks", ["freshworks", "freshdesk"]),
    ("Atlan", ["atlan", "atlanhq"]),
    ("Hasura", ["hasura", "hasuraio"]),
    ("Juspay", ["juspay", "juspaytechnologies"]),
    ("Sarvam AI", ["sarvamai", "sarvam"]),
    ("Zerodha", ["zerodha"]),
    ("Flipkart", ["flipkart"]),
    ("Myntra", ["myntra"]),
    ("BrowserStack", ["browserstack"]),
    ("Whatfix", ["whatfix"]),
    ("MoEngage", ["moengage"]),
    ("CleverTap", ["clevertap"]),
    ("Chargebee", ["chargebee"]),
    ("HackerRank", ["hackerrank"]),
    ("InMobi", ["inmobi"]),
    ("Yellow.ai", ["yellowai", "yellowmessenger"]),
    ("Observe.AI", ["observeai", "observe"]),
    ("Mindtickle", ["mindtickle"]),
    ("LeadSquared", ["leadsquared"]),
    ("Innovaccer", ["innovaccer"]),
    ("Netradyne", ["netradyne"]),
    ("Tekion", ["tekion", "tekioncorp"]),
    ("Cashfree Payments", ["cashfree", "cashfreepayments"]),
    ("Pine Labs", ["pinelabs"]),
    ("Setu", ["setu", "setuin"]),
    ("M2P Fintech", ["m2pfintech", "m2p"]),
    ("Slice", ["slice", "sliceit"]),
    ("Jupiter", ["jupiter", "jupitermoney"]),
    ("SpotDraft", ["spotdraft"]),
    ("Zluri", ["zluri"]),
    ("Signzy", ["signzy"]),
    ("Locus", ["locus", "locussh"]),
    ("Vymo", ["vymo"]),
    ("Bizongo", ["bizongo"]),
    ("Udaan", ["udaan", "udaancom"]),
    ("Ather Energy", ["atherenergy", "ather"]),
    ("Ola", ["ola", "olacabs"]),
    ("Turing", ["turing", "turingcom"]),
    ("Sprinklr", ["sprinklr"]),
    ("Darwinbox", ["darwinbox"]),
    ("Eternal (Zomato)", ["zomato", "eternal"]),
    # --- global companies with large Bangalore engineering sites -------------
    ("Databricks", ["databricks"]),
    ("Stripe", ["stripe"]),
    ("Cloudflare", ["cloudflare"]),
    ("Notion", ["notion", "notionhq"]),
    ("Rippling", ["rippling"]),
    ("Atlassian", ["atlassian"]),
    ("Uber", ["uber"]),
    ("Confluent", ["confluent"]),
    ("MongoDB", ["mongodb"]),
    ("Elastic", ["elastic"]),
    ("Snowflake", ["snowflake", "snowflakecomputing"]),
    ("Twilio", ["twilio"]),
    ("GitLab", ["gitlab"]),
    ("Datadog", ["datadog"]),
    ("Nutanix", ["nutanix"]),
    ("Harness", ["harness", "harnessio"]),
    ("ClickHouse", ["clickhouse"]),
    ("Starburst", ["starburst", "starburstdata"]),
    ("Fivetran", ["fivetran"]),
    ("dbt Labs", ["dbtlabs", "dbt"]),
    ("Temporal", ["temporal", "temporaltechnologies"]),
    ("Grafana Labs", ["grafanalabs", "grafana"]),
    ("Redis", ["redis", "redislabs"]),
    ("Yugabyte", ["yugabyte", "yugabytedb"]),
    ("Airbyte", ["airbyte"]),
    ("Zendesk", ["zendesk"]),
    ("Intuit", ["intuit"]),
    ("Salesforce", ["salesforce"]),
    ("Coinbase", ["coinbase"]),
    ("Plaid", ["plaid"]),
    ("Figma", ["figma"]),
    ("Gong", ["gong", "gongio"]),
    ("Highspot", ["highspot"]),
    ("Chainguard", ["chainguard"]),
    ("Vercel", ["vercel"]),
    ("Sentry", ["sentry", "getsentry"]),
    # --- round 2 -------------------------------------------------------------
    # Added after round 1 missed a lot of obviously-Bangalore companies. Two
    # kinds of candidate here: alternative slugs for round-1 misses (the token
    # often carries the legal entity name, e.g. Razorpay is
    # "razorpaysoftwareprivatelimited"), and data-platform companies with
    # Bangalore engineering that round 1 simply didn't list.
    ("Postman", ["postmanlabs", "postmaninc"]),
    ("Hasura", ["hasurahq", "hasurainc"]),
    ("Juspay", ["juspaytech", "juspayindia"]),
    ("Zepto", ["zeptonow", "kiranakarttechnologies"]),
    ("PhonePe", ["phonepeprivatelimited", "phonepeinternet"]),
    ("Swiggy", ["bundltechnologies", "swiggyin"]),
    ("Freshworks", ["freshworksinc"]),
    ("Zerodha", ["zerodhabroking", "zerodhatech"]),
    ("BrowserStack", ["browserstackin", "browserstacksoftware"]),
    ("MoEngage", ["moengageinc"]),
    ("CleverTap", ["clevertapinc", "wizrocket"]),
    ("Chargebee", ["chargebeeinc"]),
    ("Whatfix", ["whatfixinc"]),
    ("Yellow.ai", ["yellowaiinc", "yellowdotai"]),
    ("Cashfree Payments", ["cashfreepaymentsindia"]),
    ("Rippling", ["ripplinginc", "ripplingpeoplecenter"]),
    ("Confluent", ["confluentinc"]),
    ("dbt Labs", ["dbtlabsinc", "fishtownanalytics"]),
    ("Harness", ["harnessinc", "harnesscorp"]),
    ("Sprinklr", ["sprinklrinc"]),
    ("Innovaccer", ["innovacceranalytics", "innovaccerinc"]),
    ("Jupiter", ["amicafinancialtechnologies", "jupitermoneyin"]),
    ("Zluri", ["zlurihq", "zluriinc"]),
    ("Signzy", ["signzytechnologies"]),
    ("Udaan", ["udaantechnologies", "hiveloop"]),
    ("Nutanix", ["nutanixinc"]),
    # data / analytics platforms with real Bangalore engineering
    ("ThoughtSpot", ["thoughtspot", "thoughtspotinc"]),
    ("Hevo Data", ["hevodata", "hevo"]),
    ("Sigmoid", ["sigmoid", "sigmoidanalytics"]),
    ("Tiger Analytics", ["tigeranalytics"]),
    ("Arcesium", ["arcesium"]),
    ("SingleStore", ["singlestore", "memsql"]),
    ("Couchbase", ["couchbase"]),
    ("Rubrik", ["rubrik"]),
    ("Druva", ["druva"]),
    ("Sprinto", ["sprinto", "sprintohq"]),
    ("Rapido", ["rapido", "rapidobike"]),
    ("Porter", ["porter", "portergroup"]),
    ("Smallcase", ["smallcase", "smallcasetechnologies"]),
    ("Hiver", ["hiver", "hiverhq"]),
    ("Eightfold AI", ["eightfold", "eightfoldai"]),
    ("Uniphore", ["uniphore"]),
    ("Gupshup", ["gupshup"]),
    ("Zetwerk", ["zetwerk"]),
    ("Lenskart", ["lenskart"]),
    ("Urban Company", ["urbancompany", "urbanclap"]),
    ("Khatabook", ["khatabook"]),
    ("Games24x7", ["games24x7"]),
    ("AlphaSense", ["alphasense"]),
    ("Fractal Analytics", ["fractalanalytics", "fractal"]),
]

# Only ever used to decide whether a company is worth collecting. The pipeline
# itself never greps raw JSON for a city -- that is the models' job, against the
# location_aliases seed.
BLR_HINT = re.compile(r"bangal|bengal|\bblr\b", re.IGNORECASE)


@dataclass
class Probe:
    company: str
    ats: str
    token: str
    url: str
    http_status: int | None
    n_postings: int | None
    n_blr_hint: int | None
    error: str | None
    sample_titles: list[str]


def _greenhouse_url(token: str) -> str:
    return f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs"


def _lever_url(token: str) -> str:
    return f"https://api.lever.co/v0/postings/{token}?mode=json"


def _ashby_url(token: str) -> str:
    return f"https://api.ashbyhq.com/posting-api/job-board/{token}"


SOURCES = [
    ("greenhouse", _greenhouse_url, lambda d: d.get("jobs", []) if isinstance(d, dict) else []),
    ("lever", _lever_url, lambda d: d if isinstance(d, list) else []),
    ("ashby", _ashby_url, lambda d: d.get("jobs", []) if isinstance(d, dict) else []),
]


def probe(client: PoliteClient, company: str, ats: str, token: str, url: str, extract) -> Probe:
    result = client.get(url)
    n_postings = n_blr = None
    titles: list[str] = []
    error = result.error

    if result.ok:
        try:
            payload = json.loads(result.content)
        except (ValueError, UnicodeDecodeError) as exc:
            error = f"not JSON: {exc}"
        else:
            postings = extract(payload)
            n_postings = len(postings)
            n_blr = sum(1 for p in postings if BLR_HINT.search(json.dumps(p, default=str)))
            titles = [str(p.get("title") or p.get("text") or "")[:70] for p in postings[:3]]

    return Probe(
        company=company,
        ats=ats,
        token=token,
        url=url,
        http_status=result.status,
        n_postings=n_postings,
        n_blr_hint=n_blr,
        error=error,
        sample_titles=titles,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="docs/sources/_discovery.json")
    parser.add_argument("--only", default=None, help="comma-separated ATS subset")
    parser.add_argument(
        "--skip-probed",
        default=None,
        help="path to an earlier --out file; (ats, token) pairs that already got a "
        "definitive answer there are not probed again. Makes re-runs cheap and "
        "keeps us off servers we have no new question for.",
    )
    args = parser.parse_args()

    already: set[tuple[str, str]] = set()
    previous: list[dict] = []
    if args.skip_probed and Path(args.skip_probed).exists():
        prior = json.loads(Path(args.skip_probed).read_text(encoding="utf-8"))
        previous = prior.get("probes", [])
        # A 200 or a 404 is the server's final answer. A timeout or 5xx is not,
        # so those are worth asking again.
        already = {(p["ats"], p["token"]) for p in previous if p["http_status"] in (200, 404)}
        print(f"skipping {len(already)} (ats, token) pairs already answered\n")

    # Phase 0 runs before Faiz has given us a contact email (Checkpoint 1), so
    # fall back to the GitHub profile, which is still a real way to reach a human.
    os.environ.setdefault("JOBPIPE_CONTACT_EMAIL", "https://github.com/Faiz-1606")
    settings = load_settings()

    wanted = set((args.only or "greenhouse,lever,ashby").split(","))
    probes: list[Probe] = []

    with PoliteClient(settings.user_agent, Politeness()) as client:
        # Grouped by host: all Greenhouse, then all Lever, then all Ashby.
        for ats, url_for, extract in SOURCES:
            if ats not in wanted:
                continue
            for company, tokens in CANDIDATES:
                for token in tokens:
                    if (ats, token) in already:
                        continue
                    p = probe(client, company, ats, token, url_for(token), extract)
                    probes.append(p)
                    if p.http_status == 200 and (p.n_postings or 0) > 0:
                        print(
                            f"HIT  {ats:<11} {token:<28} "
                            f"{p.n_postings:>4} jobs, {p.n_blr_hint:>3} blr-hint  ({company})",
                            flush=True,
                        )
                    else:
                        print(
                            f"  .  {ats:<11} {token:<28} {p.http_status} {p.error or ''}",
                            flush=True,
                        )

    # Carry forward earlier answers so the output file is always the full picture,
    # not just the latest round.
    all_probes = previous + [asdict(p) for p in probes]

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "probed_at": datetime.now(UTC).isoformat(),
                "user_agent": settings.user_agent,
                "probes": all_probes,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    hits = [p for p in all_probes if p["http_status"] == 200 and (p["n_postings"] or 0) > 0]
    print(f"\n{len(hits)} live boards out of {len(all_probes)} probes -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
