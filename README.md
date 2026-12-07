# blr-jobs-pipeline

A daily data pipeline that collects job postings from the careers boards of 40
tech companies with a Bangalore presence, lands the raw responses unchanged, loads
them into DuckDB and models them with dbt.

It answers questions like: who is hiring data engineers in Bangalore right now,
what opened or closed this week, how long postings stay open by role family, and
which skills appear most in data-engineering postings.

**Status: in progress.** Collection works against 37 ATS boards and has been run
by hand four times; the daily GitHub Actions workflow is written and tested
locally but has not been pushed yet. The three careers-page scrapers, the DuckDB
load and the dbt models are not built.

| phase | state |
|---|---|
| 0 — setup, source discovery, verified company list | done |
| 1 — API extraction, immutable raw landing, ops log | done |
| 2 — daily collection on GitHub Actions | built, not yet enabled |
| 3 — careers-page scrapers (Swiggy, Zerodha, PhonePe) | not started |
| 4 — DuckDB load | not started |
| 5 — dbt staging / intermediate / marts | not started |
| 6 — skill-extractor evaluation against hand-labelled postings | not started |
| 7 — README, interview notes, application answer | not started |

Three days have landed so far (2026-12-04 to 2026-12-06): **17,710 raw postings
across 112 page files, 25,235,165 bytes gzipped**, with the most recent run
37/37 boards successful and 0 postings rejected. Those are daily snapshots, so
the posting count includes the same posting once per day it stayed open — the
distinct count is a question for the models, not for a file listing. Nothing is
modelled yet, so there are no analysis results to report —
this README is a placeholder, and the full version with the architecture diagram,
data model and measured results lands in Phase 7. Every number in it will link to
the query in `analyses/` that produced it.

## Where the data lives

The raw landing zone is **not published**. The repository is public, and the
landed pages contain text other companies wrote — including several thousand
occurrences of corporate contact addresses (measured in
[`docs/sources/pii_scan.md`](docs/sources/pii_scan.md)). Republishing those in
bulk is the kind of thing this project argues against elsewhere, so it does not
do it.

What is published instead, on an orphan `data` branch, is the **collection
record**: for every company and every day, the URLs called, the HTTP status, the
byte counts, the sha256 of the exact bytes the board returned, and whether the
fetch succeeded, partially succeeded or failed. Those hashes are what make an
immutability claim checkable by someone other than its author.

```powershell
git fetch origin data
git worktree add ../blr-data data
```

The practical consequence, stated plainly because it is the project's biggest
outstanding risk: the postings themselves exist on one machine, with no
off-machine copy. See D-032.

## Where to look now

| path | what it is |
|---|---|
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | Every non-trivial decision, with options, reasons and tradeoffs. |
| [`docs/LEARNING.md`](docs/LEARNING.md) | Plain-language explainer per phase, with interview questions. |
| [`docs/BUILD_LOG.md`](docs/BUILD_LOG.md) | What was run, what broke, how it was fixed. |
| [`docs/sources/company_selection.md`](docs/sources/company_selection.md) | How the 40 companies were chosen, and what was rejected. |
| [`jobpipe/http.py`](jobpipe/http.py) | The one HTTP client: rate limits, retries, identification. |
| [`.github/workflows/collect.yml`](.github/workflows/collect.yml) | The daily run, and what it does and does not commit. |
| [`scripts/check_publishable.py`](scripts/check_publishable.py) | The allowlist that stands between a run and the public branch. |
| [`dbt/seeds/companies.csv`](dbt/seeds/companies.csv) | The verified company list. |

## Sources

| source | API | companies |
|---|---|---|
| Greenhouse | `boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true` | 24 |
| Lever | `api.lever.co/v0/postings/{site}?mode=json` | 4 |
| Ashby | `api.ashbyhq.com/posting-api/job-board/{name}` | 9 |
| Careers pages | Playwright (Swiggy, Zerodha, PhonePe) | 3 |

All three APIs are public and unauthenticated — the same JSON that powers each
company's own careers page. No aggregators, nothing behind a login, no CAPTCHA
circumvention, and `robots.txt` is checked before any page is scraped.

## Local setup

```powershell
uv sync --all-extras --group dev
Copy-Item .env.example .env   # then fill in JOBPIPE_CONTACT_EMAIL
```

The pipeline refuses to start without a contact address in the User-Agent, by
design (see D-016).
