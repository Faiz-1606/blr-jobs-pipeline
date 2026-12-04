# blr-jobs-pipeline

A daily data pipeline that collects job postings from the careers boards of 40
tech companies with a Bangalore presence, lands the raw responses unchanged, loads
them into DuckDB and models them with dbt.

It answers questions like: who is hiring data engineers in Bangalore right now,
what opened or closed this week, how long postings stay open by role family, and
which skills appear most in data-engineering postings.

**Status: in progress.** Phase 0 (setup, source discovery, company list) is
complete. This README is a placeholder — the full version, with the architecture
diagram, data model, run instructions and measured results, lands in Phase 7.
Every number in it will link to the query in `analyses/` that produced it.

## Where to look now

| path | what it is |
|---|---|
| [`docs/DECISIONS.md`](docs/DECISIONS.md) | Every non-trivial decision, with options, reasons and tradeoffs. |
| [`docs/LEARNING.md`](docs/LEARNING.md) | Plain-language explainer per phase, with interview questions. |
| [`docs/BUILD_LOG.md`](docs/BUILD_LOG.md) | What was run, what broke, how it was fixed. |
| [`docs/sources/company_selection.md`](docs/sources/company_selection.md) | How the 40 companies were chosen, and what was rejected. |
| [`jobpipe/http.py`](jobpipe/http.py) | The one HTTP client: rate limits, retries, identification. |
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
