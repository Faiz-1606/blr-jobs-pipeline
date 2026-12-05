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

---

# Phase 1 — API extraction and raw landing

## What was built, in plain language

The pipeline now collects. One command asks 37 job boards what they are
advertising, writes down exactly what each one said, and writes down separately
what happened when it asked. Nothing is interpreted, filtered or cleaned on the
way in.

It is run by hand so far — two runs, 2026-12-04 and 2026-12-05. Putting it on a
daily schedule is Phase 2, and the Bangalore filtering and modelling it feeds is
Phase 5. What exists today is collection and landing, nothing downstream.

The shape of it:

```
companies.csv  ->  extractor  ->  gzipped JSON on disk  ->  fetch-run record
 (which boards)     (per ATS)      (exactly what came back)  (what happened)
```

Four ideas carry the whole phase.

**1. Write down what the server said before trying to understand it.** Each
extractor saves the response to disk *first*, then parses it. If parsing fails,
the bytes are still there. This sounds pedantic until it saves you: on day one a
schema bug rejected 1,324 postings across eight boards, and because the bytes
were already landed, fixing the bug recovered every one of them without sending a
single new request.

**2. Separate "what happened" from "what it meant".** Two different kinds of fact
come out of a fetch. *Fetch facts* — this URL, at this time, returned 200, these
bytes, this checksum — are history and never change. *Parse facts* — 137 valid
postings, 0 rejected — are an opinion formed by the code that was running that
morning, and a better version of the code forms a better opinion. So fetch facts
are written once and never touched, and parse facts get recomputed every time the
warehouse is rebuilt (D-025).

**3. A failed fetch and an empty board are not the same thing, and confusing
them is the expensive bug.** If a board genuinely has no postings today, every
posting we knew about has closed. If the request failed, we know nothing. Both
look like "zero postings returned" to careless code. So every fetch is classified
`success`, `partial` or `failed`, and only `success` is allowed to let a posting
close (D-013). `partial` and `failed` mean *unknown*, which is a real answer and
a safe one.

**4. Land everything; filter later.** The boards return Tokyo jobs, New York jobs,
and 112 postings written in Japanese. All of it is stored. Filtering to Bangalore
will happen in the models (Phase 5), where it can be changed and re-run against
everything already collected. A posting dropped at collection time is gone for
good, and the question you want to ask in March is never the question you
designed for in December.

## What went wrong, because that is the useful part

Five failures worth remembering, in rough order of how much they taught:

**`"metadata": null`.** Greenhouse sends `null` rather than `[]` for a collection
that is empty, on boards that define no custom fields. The schema was written
against one board that happens to populate the field. Result: every posting on
eight boards rejected, including all 756 on Stripe's. The general lesson is that
for any JSON API an absent collection may arrive as `null`, `[]`, or not at all,
and the one board you developed against shows you exactly one of the three.

**A crash that no test could see.** A typo — `n_invalid` where the field is
`n_invalid_postings` — crashed a real run after all the fetching was finished,
with every unit test passing, because nothing exercised the command-line entry
point. Unit tests covered the parts; nothing covered the wiring.

**A test that was right when I thought it was wrong.** A test asserting that a
board whose second page failed should be `partial` kept failing. The test was
correct: the code was reading the *last* page's HTTP status as the board's
status, so a 503 on page two erased the hundred postings page one had delivered.

**757 phone numbers that did not exist.** The PII scanner reported hundreds of
Indian mobile numbers. All of them were digit runs inside HTML attributes —
tracking timestamps, element ids, a URL path — matched because the regex used
`\b`, which does not break between digits, and because it was scanning markup
instead of prose. The true count is zero. A measurement that produces a
plausible, alarming number is not self-validating.

**A comment that described work that was not happening.** The text normaliser
called `unicodedata.normalize("NFKC", ...)` and the comment above it said this
folded curly quotes and dashes into ASCII. It does not — those characters have no
compatibility decomposition. Measuring the corpus showed NFKC leaves 21 of the 30
frequent punctuation characters untouched, including the two most common
characters in the entire dataset. A comment asserting a transformation that does
not happen is worse than no comment, because it gets built on.

And a sixth, smaller but sharp: the script written to measure that problem
initially measured the text *after* the fix was applied, so it reported 38
characters instead of 64 and would have reported fewer every time the fix got
better. A measurement taken through the thing it is measuring is not a
measurement.

## Files to read first, in order

1. **`jobpipe/extractors/base.py`** — start with `classify()`. Twenty lines, and
   the comment above them explains why the order of the checks matters.
2. **`jobpipe/extractors/greenhouse.py`** — the simplest extractor. Note that
   `write_page` is called before any parsing happens.
3. **`jobpipe/extractors/lever.py`** — the same job with pagination and a second
   host to fall back to, and the rule that the fallback happens only on 404.
4. **`jobpipe/ops.py`** — the `FetchStatus` comments are the close-detection
   policy in prose.
5. **`jobpipe/storage.py`** — the partition layout and the manifest. Note the
   checksum is of the *raw* bytes, not the gzip.
6. **`jobpipe/schemas/_coerce.py`** — short, and it is the `metadata: null` story.
7. **`jobpipe/text.py`** — `_FOLD` and the comment above it; then `PHONE_RE` and
   the comment above that. Both comments exist because both were wrong once.
8. **`tests/test_extractors.py`** and **`tests/test_cli.py`** — the specification.
   `test_a_failed_fetch_is_distinguishable_from_an_empty_board` is the one that matters.
9. **`docs/DECISIONS.md`** — D-021 to D-029.

## Concepts involved

- **Immutable raw / disposable warehouse.** The landing zone is the source of
  truth; the database is a projection that can be deleted and rebuilt. This is
  what made the `metadata: null` recovery possible without refetching.
- **Idempotency keyed on a run id.** Two runs on the same date land side by side
  under different `run_id=` directories rather than overwriting. Re-running the
  same run writes byte-identical files.
- **Content-addressed integrity.** Every page's sha256 is recorded in a manifest,
  computed over the uncompressed bytes so that a change in gzip level or library
  cannot change the checksum.
- **Deterministic compression.** `gzip` with `mtime=0`, so the same input gives
  the same output bytes and a re-run is detectable as a no-op.
- **Schema drift as data, not as failure.** Pydantic models allow extra fields and
  record their names. Seven new Greenhouse fields appeared and were logged; none
  stopped a run.
- **Per-row validation.** One malformed posting costs one posting and a `partial`
  status, not the whole board.
- **Full jitter backoff.** Retry delays are uniform in `[0, window]` rather than
  fixed, so a recovering server does not get every client in the world knocking
  at the same instant.
- **Exit codes as a contract.** 0 success, 1 degraded, 2 systemic, with the
  threshold at an 80% success rate — so a scheduler can tell "one board is down"
  from "we are broken".
- **Left-censoring.** A posting first seen on day one may have been open for
  months. Marked with a flag rather than guessed at.
- **Measurement hygiene.** Measure the input, not your own output; and a number
  that looks plausible is not thereby verified.

## Three questions you should be able to answer

**Q1. A board returns 200 with an empty list of postings. What does your pipeline
do, and why is that the hard case?**

It records `success` with zero postings — and that is the correct, dangerous
answer, because `success` is the only status that permits a posting to close. If
the board truly emptied, every posting we were tracking should close. If instead
the board is broken in a way that returns 200 and an empty envelope, we would
close them all wrongly.

What exists today, in Phase 1, is the asymmetry in `classify()`: for an API board
an empty list is a legitimate answer, but for a scraped careers page it is almost
certainly a selector that stopped matching, so zero postings from a careers page
is recorded `failed`, not `success`. That is tested
(`test_empty_careers_page_scrape_is_failed`).

Two further defences are **designed and recorded but not yet built**, because
both live in the models: closing requires a posting to be missing from two
consecutive successful, complete fetches, so one anomalous morning changes
nothing (D-013, implemented in Phase 5); and a custom test on a volume drop
greater than 50% against the trailing seven-run median, so a mass disappearance
is flagged rather than absorbed (Phase 5). Until those land, nothing closes
anything at all — there is no lifecycle model yet, which is a safe place to be
incomplete.

The honest limit is that a board returning 200 with a well-formed empty list,
twice running, would close everything — and nothing in the data distinguishes
that from a company that paused hiring. That is what the volume-anomaly test is
for, and it is a flag for a human, not an automatic correction.

**Q2. You store the same posting again every single day it stays open. Defend
that.**

It is genuinely wasteful: a posting open for 30 days is stored 30 times, and
measurement says the landing zone grows 8.40 MB/day, 3.07 GB/year (D-029).

The defence is that daily snapshots of what the board actually said are the only
record that can answer questions I have not thought of yet, and they are
reconstructible by nothing else. If I stored only changes, then every derived
answer would depend on my change-detection logic having been correct on every
previous day — and that logic is exactly the part I have already had to fix once.
Snapshots make history independent of the code that reads it. That is also why
history comes from the raw snapshots rather than from dbt snapshots (D-005): a
dbt snapshot's correctness depends on the model that wrote it.

What makes the waste acceptable is that the fix is identified and costed rather
than hoped for: store each unique posting body once under its sha256 with a small
daily manifest of which hashes were present. That would cut volume by roughly the
mean days-open — likely about 10x, though that multiple is an estimate and not yet
measured, since it depends on a mean days-open the pipeline has not collected
enough days to know. The `description_hash` planned for the staging models (Phase
5) is half the work. The trigger is written down: 1 GB on the branch or five
minutes on the CI fetch step, whichever comes first, which measurement now puts
at about 119 days rather than the 140 I first estimated (D-029).

**Q3. Walk me through a bug you shipped and how you found it.**

Greenhouse returns `"metadata": null` rather than `[]` on boards with no custom
fields. I wrote the schema against Groww's board, which populates `metadata`, so
I declared it `list[dict]`. On the first full run, every posting on eight boards
failed validation — 756 of Stripe's 757, all 163 of AlphaSense's, 1,324 in total.

I found it from the run report, not from an exception, because the design does not
let one bad posting take down a board: validation is per-posting, the failures
were counted, and the boards were recorded `partial` with the rejection count. The
report named all eight.

Two things about the recovery matter more than the fix. First, nothing closed. A
posting can only close after missing from two consecutive *successful* fetches,
and `partial` is not `success`, so 1,324 postings vanishing from the parsed output
produced no closure signal at all — the policy absorbed a real fault on its first
encounter with one. Second, I fixed it and verified the fix by re-parsing the
bytes already on disk, with no new requests to anyone's server. That is the entire
argument for an immutable landing zone, and I would rather have demonstrated it on
day one than claimed it in a README.

The fix itself then broke something smaller: my first attempt annotated the field
as a bare `list`, which accepted the null but turned the typed sub-models back
into plain dictionaries. An existing test asserting `offices[0].location` is a
string caught it immediately — which is the argument for tests that assert on
real captured responses rather than on hand-written ones.
