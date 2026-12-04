# Learning notes

One section per phase, written when the phase ends. Plain language first, then
what to read, then the concepts, then questions you should be able to answer.

---

# Phase 0 — Setup and discovery

## What was built, in plain language

Nothing that collects data yet. Phase 0 answered three questions that everything
else depends on, and built the tooling to answer them again later.

**1. Can this machine talk to the three job-board APIs?** Yes. Greenhouse, Lever
and Ashby all answered 200 with no authentication at all. These are public
endpoints that power companies' own careers pages — we are reading the same JSON
the company's own website reads.

**2. Which of these 86 candidate companies is on which job board?** This is the
part that looks trivial and isn't. A Greenhouse board lives at a URL containing a
"board token" — `boards-api.greenhouse.io/v1/boards/<token>/jobs`. The token is
usually the company's name, except when it isn't: Razorpay's is
`razorpaysoftwareprivatelimited` (their legal entity), Harness's is `harnessinc`,
and Sarvam AI's is `sarvam`, not `sarvamai`. So rather than write the list from
memory, `scripts/discover_ats.py` guessed ~120 slugs and asked all three APIs
about each one — 603 probes in total — and kept only the combinations that
answered 200 with a non-empty board. 51 live boards came back.

**3. Which careers pages can be scraped, and do they even need a browser?**
`scripts/check_robots.py` checked robots.txt for 15 candidates (all 15 allowed the
path), and `scripts/probe_careers_pages.py` then fetched each page's raw HTML to
see whether the job listings were already there. Swiggy's careers page is **865
bytes** — an empty React shell. There is literally nothing to parse without a
browser. PhonePe's is 227 KB and contains zero job titles, which means the page is
real but the jobs arrive in a separate request afterwards.

The interesting part of Phase 0 was what the probing caught that memory would have
got wrong. Five "hits" were **entirely different companies that happen to share a
name**:

- `greenhouse/slice` — 18 postings, every one "Customer Experience Representative",
  no India. Not the Bangalore fintech.
- `lever/eternal` — "Performance Technician — Open Interest — NYC". An American
  motorsport shop, not Eternal (Zomato).
- `lever/porter` — "Certified Medical Coder — Risk Adjustment". A US healthcare
  company, not Bangalore logistics.
- `lever/hevo` — a single posting, "VP of Power Electronics Role". The real Hevo
  Data is `hevodata`, with 42 postings of which 40 are Bangalore.

Every one of those would have quietly polluted the dataset with a company that
isn't the company. None of them is detectable from the HTTP status — the board
exists and returns 200. They were only caught by looking at the sample titles.
That is the Phase 0 lesson: **a 200 means the board exists, not that it is the
right board.**

Finally, Phase 0 produced the one number the next decision needs:
`scripts/measure_payloads.py` fetched six real boards with full job descriptions
and measured them. Job-posting JSON compresses about **7–10×**, and costs roughly
**1,000–1,900 gzipped bytes per posting**. Across the 37 API boards that is
**~7.1 MB per day, ~2.6 GB per year**.

## Files to read first, in order

1. **`pyproject.toml`** — the dependency list, and why it is split into
   `scrape` / `transform` extras (D-007).
2. **`jobpipe/config.py`** — every setting, read once from the environment. Note
   that `load_settings()` *raises* if there is no contact email (D-016).
3. **`jobpipe/http.py`** — the only place in the project that makes an HTTP
   request. Read `PoliteClient.get()` top to bottom; it is the most important 60
   lines in the repo so far.
4. **`tests/test_http.py`** — read this second, as the specification for the above.
   The test names say what the policy is.
5. **`scripts/discover_ats.py`** → **`scripts/build_companies_seed.py`** — how the
   company list was derived and how it is regenerated.
6. **`dbt/seeds/companies.csv`** and **`docs/sources/company_selection.md`** — the
   output, and the audit trail of what was rejected and why.
7. **`docs/DECISIONS.md`** — D-001 to D-020.

## Concepts involved

- **Politeness as a single enforcement point.** Rate limiting, timeouts, retries and
  identification are promises to someone else's server. They live in one class so
  they are auditable; four extractors each doing their own version is how you get
  blocked (D-009).
- **Exponential backoff with full jitter.** Retry after `base * 2**attempt`, but
  pick the actual delay uniformly from `[0, that]`. Without jitter, every client
  retrying a downed service lands at the same instants and keeps it down. Our
  implementation also honours `Retry-After` and caps it, so a server asking us back
  in 10 hours cannot hang the daily run.
- **Idempotent, cheap negatives.** A wrong board token returns a 404 in 250 ms, and
  404 is deliberately *not* in `RETRY_STATUSES`. That one design choice is what
  makes probing 603 guesses a reasonable thing to do rather than an abuse.
- **Hive-style partitioning** (`source=.../company=.../dt=...`). A path convention
  that DuckDB, Spark and Athena all read as *columns*, so the loader never parses
  filenames (D-003).
- **Landing zone / ELT.** Store the bytes exactly as received, parse later. The
  reason is recoverability: a parser bug is a re-run, not a permanent hole (D-002).
- **Sampling bias, and why there is a control group.** If you only track companies
  that were hiring in Bangalore when you built the list, every trend you measure is
  conditioned on that choice. Four companies with zero Bangalore postings are on the
  list on purpose (D-019).
- **robots.txt is necessary, not sufficient.** Zepto's robots.txt allowed the path;
  the server then answered HTTP 202 with an empty body — a bot challenge. Permission
  in a text file is not consent from the server (D-020).

## Three questions you should be able to answer

**Q1. Your retry policy retries on 429 and 503 but not on 404. Walk me through
why, and what would break if you retried everything.**

Because 404 is a *final answer* and 503 is not. A 404 from
`boards-api.greenhouse.io/v1/boards/<token>/jobs` means that board does not exist;
asking again in one second, two seconds and four seconds cannot change that — it
just sends four more requests to a server that already answered. A 503 or 429
means "not now", which is a different claim, and backing off is the correct
response.

Two concrete consequences in this repo. First, it is what made discovery
affordable: 603 probes, most of them deliberate wrong guesses, each costing
exactly one 250 ms request. With blanket retries that would have been ~3,000
requests to punish servers for our guessing. Second — and this is the one that
matters for data quality — the distinction propagates into the ops log. A 404 and
an exhausted-retry 503 are both failures, but only one of them means "this board
is gone". Close detection (D-013) treats a failed fetch as *unknown* rather than
as "no postings", so conflating the two would mean an outage reads as every
posting at that company closing on the same day.

See `RETRY_STATUSES` in `jobpipe/http.py:28` and
`tests/test_http.py::test_404_is_answered_once_and_not_retried`.

**Q2. Why is this HTTP client synchronous? Isn't scraping the canonical use case
for async?**

It is, at a different scale. The binding constraint here is not concurrency, it is
the self-imposed rate limit: one request per second per host (D-010). With ~37
boards at roughly one request each, the entire daily extract is one to two
minutes, and it runs unattended at 06:17 with nobody waiting on it. Async would
reduce that by maybe a minute, in exchange for `async`/`await` through the
extractors, loader and CLI, an event loop in the test suite, and per-host
throttling implemented with semaphores and timestamps instead of a dictionary and
`time.sleep`.

The honest version: I would choose differently at 500 companies, and the migration
is written down in D-011 — `httpx.AsyncClient` plus an `asyncio.Semaphore(1)` per
host, which is the same logic in async form. The threshold is also written down
(run exceeding ~15 minutes, or ~150 companies) so it is a measurement rather than
a preference. The cost I did accept: one hanging host delays everything queued
behind it, bounded at about 100 seconds by the 20 s timeout across five attempts.

**Q3. You probed 603 URLs and 51 returned 200. Why isn't your company list 51
companies long?**

Because a 200 only proves a board exists at that token — not that it belongs to
the company I was looking for. Five of the 51 were different companies sharing a
name, and the clearest was `lever/porter`: 11 live postings, all of them
"Certified Medical Coder — Risk Adjustment" and "Healthcare Coordinator". A US
healthcare company, not Bangalore logistics. HTTP status cannot tell you that;
only reading the sample titles can, which is why `discover_ats.py` records three
titles per hit instead of just a count.

The remaining cuts were on evidence of Bangalore hiring. Nine boards returned
hundreds of postings with zero Bangalore matches and no Bangalore engineering site
— Coinbase alone is 264 postings, about 275 KB a day, for no rows we care about.
Four companies with zero Bangalore postings were nevertheless *kept*, as a control
group, so that "company starts hiring in Bangalore" is observable rather than
structurally impossible (D-019).

Worth being precise about one thing: the Bangalore signal used for *selection* was
a crude regex over the raw JSON, `bangal|bengal|\bblr\b`. That is deliberately not
the pipeline's location logic — the models resolve locations against the
`location_aliases` seed. The regex was fit for choosing companies and would not be
fit for producing a metric, and conflating the two would be exactly the kind of
shortcut that makes a number untrustworthy.
