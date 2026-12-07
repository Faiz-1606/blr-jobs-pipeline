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

# Phase 2 — Daily collection on GitHub Actions

Built, tested locally, and stopped at Checkpoint 2: nothing is pushed, no remote
exists, no secret has been added.

## What was built, in plain language

Until now the pipeline ran because I typed a command. Phase 2 makes it run at
06:17 IST whether or not anyone is awake, and makes the record of each run
survive somewhere other than this laptop.

Two workflow files, which are deliberately separate:

- **`collect.yml`** runs on a schedule. It holds the one secret (the contact
  address for the User-Agent) and a token that can write to the repository.
- **`ci.yml`** runs the tests and the linter on every push and on pull requests
  from anywhere. It holds no secret and cannot write anything.

That split is the whole security posture in one sentence: *the workflow that runs
on input from strangers is not the workflow that holds the keys.* Putting tests
and collection in one file would have been shorter and would have handed a write
token to anything a pull request could make the runner do.

The daily job does nine things, and only two of them are interesting. It resolves
the observation date **once** and passes it to everything downstream. It runs the
collector, and — this is the part worth arguing about — it **records the exit
code instead of acting on it**, publishes the run's record, and only then decides
whether the job failed.

That ordering comes straight out of D-013. A posting is only treated as closed
after consecutive complete, successful misses; a fetch that left no record cannot
be treated as "unknown", because close detection never learns it happened. So the
run most likely to produce a wrong answer later is a *failed* run whose log got
thrown away. If the step simply failed, the job would stop and the day would look
like no run at all rather than a failed one. So: record the verdict, publish the
evidence, then deliver the verdict.

### What actually gets published, and why it is not the data

D-021 said the raw files would live on an orphan `data` branch. Checkpoint 2 is
where that met a decision made two days later — the repository is **public** —
and the two turned out to be incompatible.

The Phase 1 PII scan had already measured the corpus: 3,179 email occurrences,
almost all of them `hr@` and `recruiting@` addresses in accommodation
boilerplate, two of them shaped like a person's name. The same document says the
landing zone is not published, and gives bulk republication as the reason
redaction exists at all. Publishing it would have contradicted our own stated
reasoning and done something that cannot be undone: a public git history is
forked, cached and archived, and deleting the branch later recalls none of those
copies.

So the branch carries the **provenance** instead — for each company, each day:

```
raw/source=greenhouse/company=groww/dt=2026-12-07/run_id=…/_manifest.json
raw/source=greenhouse/company=groww/dt=2026-12-07/run_id=…/_fetch_runs.jsonl
reports/run_2026-12-07.md
```

The manifest says which URLs were called, what came back, how many bytes, and
the **sha256 of the exact bytes the server sent**. The fetch log says whether the
fetch succeeded, partially succeeded or failed.

The useful consequence is one I did not plan and would have missed if the
constraint had not forced it. Publishing those hashes daily, in commits that are
never rewritten, makes a private corpus **verifiable by someone who cannot see
it**: hash a raw file, compare it to the manifest committed that morning, and you
can tell whether it is what the board actually served. The project claims
throughout that raw is immutable. That claim was previously something only I
could check.

It also made the engineering simpler. D-021's version has CI fetching a branch
that grows 8.40 MB a day, with a 1 GB ceiling about four months out, and a plan
to work around it with content-addressed compaction. Measured, the provenance
branch grows **27.9 KB a day, about 10.2 MB a year** — roughly 300× smaller. The
ceiling is gone rather than deferred, and a problem removed is better than a
problem solved.

The honest cost: the corpus now exists in exactly one place. The runway that used
to be a limit on GitHub's repository size is now a limit on one laptop's
survival, and the published hashes would become a precise inventory of data
nobody has. That is the outstanding risk in this project today, and it is named
in D-032 with the cheapest fixes rather than left to be discovered.

### The gate

Everything bound for the public branch goes through
`scripts/check_publishable.py` first, and it is an **allowlist, not a filter**. A
file whose path it does not recognise aborts the entire publish rather than being
quietly dropped.

That distinction is the point. The failure I was afraid of is not "a stray file
got published" — it is "a file nobody recognised was silently skipped, and the
published record has a hole in it that no error message mentions". A filter
produces that. A refusal cannot.

## What went wrong, because that is the useful part

**The gate refused this project's own run report on its first run.** The redacted
User-Agent read `f...@example.com`, and `.` is a legal character in an email local
part, so an email regex matches that exactly as it matches a real address. The
gate was right.

The tempting fix is an exemption for that one string. The actual fix was to ask
what the surviving character and domain bought a reader, and the answer was
nothing: it named the mail provider, revealed the first letter, and looked like a
leak to every scanner that will ever read the repository. **A redaction you
cannot distinguish from the thing it redacts is not a redaction.** The published
form now contains no address at all, so the gate needs no exemption — and a gate
with one exemption is a gate with a list.

Worth noting as a pattern: this is the *second* time that false positive appeared
here. It caught my own leak check during the Checkpoint 1 audit two days earlier
and I wrote it down as a curiosity. Noticing a surprise is not the same as
drawing its conclusion.

**`dt` was the local date while the help text said UTC.** `date.today()` returns
the machine's local date. On a runner that is UTC; here it is IST, so between
18:30 and 00:00 UTC the two disagree, and the same command would have landed a
run under a different partition key depending on where it ran. No data is
affected, because every run so far started in hours where IST and UTC agree on
the date. The defect was in a comment-shaped promise rather than in anything that
failed — the third one of those this project has found, after a normalisation
comment that described a transformation that never happened and a timeout the
code silently overrode.

**`git add` resolved its pathspec against the wrong directory.** The publish
script builds its commit against a temporary index so the working tree is never
touched. Run from the repository root, `git add --work-tree=/stage .` resolves
`.` against the *current directory*, not against the work tree — so it meant the
repository, which at that moment contained 26 MB of raw data. The dry-run path
never reaches that line, which is exactly why it survived the first round of
testing.

**The retry loop needed proof it terminates.** Pointed at an unreachable remote,
the publish script makes three attempts, takes 24 seconds and exits 1, leaving
the working tree clean. A retry loop that has never been made to fail is a
guess.

## Files to read first, in order

1. `.github/workflows/collect.yml` — the daily run. Read the comments on the
   `concurrency` block and on the collect step; they carry the reasoning.
2. `scripts/check_publishable.py` — the gate. Short, and the allowlist is the
   whole design.
3. `scripts/publish_run.sh` — how a commit gets built without a checkout.
4. `tests/test_publish_gate.py` — what the gate is asserted to refuse, including
   that its refusal messages never contain what they found.
5. `docs/DECISIONS.md`, D-032 through D-037.
6. `.github/workflows/ci.yml` — by contrast: no secret, no write token.

## Concepts involved

**Orphan branch.** A branch with no shared history with any other. Used here so
the collection record can live in the same repository as the code without ever
appearing in its history: `git clone` of the project does not download it.

**Git plumbing vs porcelain.** `git commit` needs a working tree. `read-tree`,
`write-tree` and `commit-tree` operate on an index and the object database
directly, so a commit can be assembled for a branch that is never checked out.
That is what lets the daily job add to the `data` branch while its working tree
holds the code and 8 MB of freshly landed raw files.

**Content addressing, met from the other side.** Git stores objects by the hash
of their content, which is why re-publishing an unchanged day adds nothing and
the script can say "nothing new" by comparing two tree hashes. It is also the
reason the manifests' own sha256 values are worth publishing.

**Supply chain, concretely.** `uses: actions/checkout@v5` runs whatever that tag
points at today. Tags are mutable and live in someone else's repository, and this
job holds a token that can write to ours. Pinned to the commit SHA, with the
version in a comment beside it.

**Script injection in CI.** `${{ inputs.date }}` inside a `run:` block is
substituted *before* the shell sees it, so an input containing `$(…)` becomes a
command. Inputs reach the shell through `env:` instead. Only I can dispatch this
workflow, which makes the habit cheap to keep rather than unnecessary.

**Author vs committer.** Git records both. The daily commits are authored under
my identity and committed by `github-actions[bot]`, because that is what
happened.

**Fail-closed.** The gate refuses when it cannot read a file, cannot recognise a
path, or cannot import the pipeline's own regex. Every failure mode points at
"do not publish".

## Three questions you should be able to answer

**1. Your CI job collects data and then publishes it. In what order do you fail
the job, and why?**

Last. The collector's exit code is captured as a step output, the record is
published with `if: always()`, and a final step fails the job on that recorded
code. The reason is specific to this pipeline: close detection treats a missing
record as unknown only if it knows a fetch happened, so the fetch log of a failed
run is the single most valuable thing that run produces. If the collect step
simply failed, the job would stop before publishing and the day would be
indistinguishable from no run at all. The step timeout is on the step rather than
the job for the same reason — a job-level timeout cancels everything after it.
The visible cost is that the collect step always shows green and the red comes
from a later step.

**2. You have a public repository and a dataset containing other people's
contact details. What do you publish?**

Not the dataset. I publish the provenance: for every fetch, the URL, the status,
the byte counts and the sha256 of the exact bytes returned. The reasoning is that
the landing zone exists to be re-parsed, which happens where the data already is,
while a reader needs to know what was collected and whether to trust it — and
those are different artifacts. Publication is irreversible in a way almost
nothing else in a pipeline is, so it gets the conservative default.

The part I would volunteer: this trades a storage ceiling for a single point of
failure, and the honest answer to "where is your backup" is currently "there
isn't one, and here is the entry that says so".

**3. Your decision log has thirty entries and two of them turn out to
contradict each other. How did that happen, and what do you change?**

Entry 21 put the raw data on a public-by-default branch. Entry 18 — whether the
repository is public — was still an open placeholder when 21 was written, and was
answered two days later. Both entries are individually defensible and neither
mentions the other.

What it taught me is that a decision log records *entries*, not *interactions*,
and nothing in the format prompts you to check a new decision against the open
ones. The deferred placeholders were the hazard: D-017 and D-018 were written as
"decide later", and D-021 resolved one of them without revisiting what still
depended on the other. The practical change is that a deferred entry should list
what is waiting on it, so answering it comes with its own checklist — and that
the point where code first executes a decision is where its interactions surface,
which is what checkpoints are for.
