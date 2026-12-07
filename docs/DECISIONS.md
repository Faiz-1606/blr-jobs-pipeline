# Decision log

Append-only. Entries are never rewritten. If a decision changes, a new entry is
added that says which entry it supersedes.

Format per entry: context, options, decision, why, tradeoffs, revisit-if.

---

## D-001: DuckDB as the warehouse, not Postgres (2026-12-04, phase 0)

**Context:** The models need a SQL engine that dbt can target. The whole dataset
is "every posting on ~35 job boards, once a day" — order of tens of thousands of
rows per month, a few hundred MB of text at most in year one.

**Options considered:**
- **DuckDB** — single file, zero processes to run, reads Parquet/JSON directly, fast
  analytics. Con: one writer at a time, not a server, no concurrent readers.
- **Postgres (local Docker or a free cloud tier)** — real server, concurrent access,
  familiar to every interviewer. Con: a container or an account to keep alive, slower
  at column-scan analytics, and a network dependency in CI.
- **BigQuery / Snowflake free tier** — production-grade. Con: credentials, billing
  risk, vendor signup, and a hard dependency on being online to run tests.

**Decision:** DuckDB, via `dbt-duckdb`, with the database file at
`data/warehouse.duckdb` and excluded from git.

**Why:** The workload is one writer, one reader, batch, analytical — exactly
DuckDB's shape. It makes the whole project `git clone && uv sync && dbt build`
with no infrastructure, which matters because the thing has to run unattended in
GitHub Actions every morning and has to be reproducible on a reviewer's machine.
Paying the operational cost of a database server to hold 50 MB of job postings
would be cargo-culting production.

**Tradeoffs / costs:** No concurrent writers, so two overlapping pipeline runs
would corrupt or lock the file (the daily schedule means this does not arise, and
GitHub Actions `concurrency` will guard it). No BI tool can connect to it over a
network. Some Postgres-specific SQL idioms don't transfer, so a future migration
is a real, if small, piece of work.

**Revisit if:** we need concurrent readers (a hosted dashboard), the warehouse
passes ~50 GB, or multiple pipelines need to write at once. At that point the dbt
models mostly survive a move to Postgres or DuckLake; the loader is what changes.

---

## D-002: Raw is the immutable source of truth; the warehouse is disposable (2026-12-04, phase 0)

**Context:** Parsers are the part of a scraping pipeline most likely to be wrong.
If parsing happens in flight and only the parsed result is kept, every parser bug
is permanent data loss.

**Options considered:**
- **Land raw, parse later (ELT)** — keep the exact bytes the server sent, parse on
  the way into the warehouse. Con: storage, and two steps instead of one.
- **Parse on fetch, store rows (ETL)** — simpler, smaller. Con: a bug in field
  mapping is unrecoverable; you cannot re-derive what you never kept.

**Decision:** Every fetch is written to the landing zone exactly as received
(gzipped, unmodified bytes) with a manifest. Raw files are never edited or
deleted. The DuckDB warehouse can be dropped and fully rebuilt from raw at any
time.

**Why:** This is the one property that makes the project recoverable. When (not
if) a parser mishandles a field — a location format we hadn't seen, an Ashby
compensation shape, an HTML entity — the fix is to correct the parser and
re-parse history, which costs minutes. Without raw, the fix only applies going
forward and the historical record stays wrong forever.

**Tradeoffs / costs:** Storage grows monotonically, and we carry the same job
description every day it stays open (highly compressible, but still duplicated).
Two moving parts (extract, load) rather than one.

**Revisit if:** raw exceeds a few GB. The answer then is not to stop landing raw
but to compact it — keep daily manifests plus content-addressed bodies so an
unchanged posting is stored once (see D-005 for why dedupe-by-hash is already
half-built).

---

## D-003: Raw layout partitioned by source / company / date / run (2026-12-04, phase 0)

**Context:** Needed a path convention for the landing zone before writing a
single byte.

**Decision:**
`data/raw/source=<ats>/company=<company_id>/dt=YYYY-MM-DD/run_id=<id>/page-NNNN.json.gz`
plus `_manifest.json` per run directory.

**Why:** Hive-style `key=value` partitioning is what DuckDB, Spark, Athena and
Polars all understand natively, so `read_json_auto('data/raw/**/*.json.gz',
hive_partitioning=true)` gives us source, company and date as columns for free —
no filename parsing in the loader. `run_id` as the innermost level is what makes
re-running a date non-destructive: a second run of 2026-12-04 writes a sibling
directory rather than overwriting the first, so we can compare them.

**Tradeoffs / costs:** Deep directory trees, many small files — bad for S3 listing
costs at scale and bad for Windows path length limits (260 chars) if company ids
get long. Company ids are therefore kept short and slug-like.

**Revisit if:** the file count makes listing slow (roughly >100k objects), at
which point daily Parquet compaction per source is the move.

---

## D-004: v1 rebuilds the warehouse from all raw data on every run (2026-12-04, phase 0)

**Context:** The loader could append only new runs, or truncate and reload
everything from raw each time.

**Options considered:**
- **Full rebuild** — load every raw file every run. Con: runtime grows linearly with
  history.
- **Incremental** — load only `--since` the last watermark. Con: watermark state is
  one more thing to get wrong; a bug can silently skip a day.

**Decision:** Full rebuild in v1. The loader still takes `--since` and is keyed on
`run_id` so incremental loading is a flag flip, not a rewrite.

**Why:** A full rebuild is trivially correct and self-healing: whatever went wrong
yesterday, today's run fixes it. At current volume (~35 boards × ~1 file each ×
however many days) a rebuild is seconds. Correctness is worth more than runtime
until runtime actually hurts.

**Tradeoffs / costs:** Runtime is O(all history). On a GitHub Actions runner the
full rebuild becomes the dominant cost well before DuckDB struggles.

**Revisit if:** the load step exceeds ~5 minutes, or raw exceeds ~2 GB /
~20,000 raw files — whichever comes first. **Concretely: switch to incremental
when the load step crosses 5 minutes on the CI runner.** This threshold is
recorded here so the switch is a measurement, not a vibe.

---

## D-005: History comes from daily raw snapshots, not dbt snapshots (2026-12-04, phase 0)

**Context:** We need to know, for each posting, which days it was present on its
board. dbt has a built-in tool for exactly this — `dbt snapshot`, which maintains
SCD-type-2 tables with `dbt_valid_from` / `dbt_valid_to`.

**Options considered:**
- **dbt snapshots** — purpose-built, less code to write. Con: the snapshot table *is*
  the history. It is mutable state that accumulates inside the warehouse; it cannot
  be rebuilt from anything, so it must be backed up, and a bug in a snapshot run
  writes history that is then indistinguishable from truth.
- **Derive history from the daily raw files** — each day's raw snapshot is an
  observation; the lifecycle model computes open/closed segments from the sequence of
  observations. Con: we write the SCD logic ourselves.

**Decision:** Derive history in dbt models from the daily raw snapshots. No `dbt
snapshot` anywhere in the project.

**Why:** This keeps the warehouse disposable (D-002). If history lives in a
snapshot table, dropping the warehouse destroys data and the pipeline stops being
reproducible — the exact property the raw landing zone exists to provide. Writing
the lifecycle logic in a model also means the close-detection rule (D-013) is
plain, testable SQL that can be changed and re-applied to all of history, rather
than a policy frozen into rows that were written months ago.

**Tradeoffs / costs:** We hand-roll segment logic that dbt would have given us,
which is the single most intricate model in the project and the most likely place
for an off-by-one. It also means history is only as good as our raw coverage: a
day the pipeline did not run is a genuine gap, visible as such, where a dbt
snapshot would simply have carried the previous value forward (quietly inventing
continuity we did not observe — arguably worse).

**Revisit if:** the lifecycle model becomes a performance problem on full rebuild,
or we start needing SCD-2 on slowly-changing *attributes* (title, department) as
well as presence.

---

## D-006: Python 3.12 with uv and a committed lockfile (2026-12-04, phase 0)

**Context:** The brief allows 3.11 or 3.12 and asks for pinned versions. This
machine has 3.12.4 on PATH, a uv-managed 3.12.13, and an Anaconda 3.9.

**Decision:** `requires-python = ">=3.12,<3.13"`, managed by uv, with `uv.lock`
committed. CI installs from the lockfile.

**Why:** 3.12 is inside dbt's supported range and is what is already here, so no
extra install. Capping below 3.13 is deliberate: dbt's adapter ecosystem
historically lags new CPython releases by months, and a daily scheduled job is a
bad place to discover that. The lockfile — not loose `>=` pins in
`pyproject.toml` — is what actually makes CI reproducible: it records exact
versions *and* hashes for the whole transitive tree.

**Tradeoffs / costs:** uv is young; if it breaks, the fallback is `python -m venv`
plus `uv export > requirements.txt`. Pinning to a lockfile means dependency
updates are a deliberate act (`uv lock --upgrade`), which is the point, but it
does mean security patches don't arrive on their own.

**Resolved versions at Phase 0:** dbt-core 1.12.8, dbt-duckdb 1.11.1,
duckdb 1.5.6, httpx 0.28.1, pydantic 2.14.4, typer 0.16.1, selectolax 0.3.34,
playwright 1.65.3, pytest 8.4.2, ruff 0.14.14.

**Revisit if:** dbt drops 3.12, or uv's resolver blocks an upgrade we need.

---

## D-007: Optional dependencies split into `scrape` and `transform` extras (2026-12-04, phase 0)

**Context:** Playwright pulls ~100 MB of browser binaries; dbt pulls a large,
tightly-pinned dependency tree. The extractor needs neither to fetch an API.

**Options considered:** one flat dependency list / extras per concern /
separate requirements files.

**Decision:** Base install is the API extractor only. `[scrape]` adds Playwright,
`[transform]` adds dbt. `[dependency-groups] dev` holds pytest and ruff.

**Why:** Two practical payoffs. First, a resolver conflict in dbt's tree cannot
block the extractor from being installed or run — and the extractor is the part
that must run every single day, because missed days are unrecoverable data
(D-008). Second, the CI job that only fetches APIs skips the browser download
entirely, which is most of its runtime.

**Tradeoffs / costs:** More install incantations to document, and a contributor can
install the wrong subset and get a confusing ImportError.

**Revisit if:** the extras drift out of sync often enough to cause real confusion.

---

## D-008: Collection starts before the warehouse exists (2026-12-04, phase 0)

**Context:** The models, the dedupe key and the skill extractor can all be built,
fixed and rebuilt at any time, because they read from raw. The one thing that
cannot be backfilled is the daily observation itself: a board's contents on
2026-12-04 are unknowable on 2026-12-20.

**Decision:** Phase 2 ships the scheduled daily extract-and-land workflow before
dbt exists. Everything downstream is built against accumulating real data.

**Why:** Asymmetric cost of delay. A week spent on models costs nothing, because
they can be re-run over all of history. A week of not collecting costs a week of
history permanently, and "how long do postings stay open" needs history to mean
anything at all.

**Tradeoffs / costs:** We will be collecting raw data in a format we may later
wish we had structured differently, and early days will have whatever bugs the
extractor shipped with. Mitigated by D-002: the bytes are kept unmodified, so
later fixes apply retroactively.

**Revisit if:** never, for this project. The principle generalises: in any
time-series collection, start the clock first.

---

## D-009: One shared `PoliteClient`; politeness is enforced in exactly one place (2026-12-04, phase 1)

**Context:** Four extractors (three APIs plus careers pages) all make HTTP
requests and all must obey the same rate limit, timeout, retry and User-Agent
rules.

**Options considered:** httpx calls inside each extractor with shared config
constants / one client class the extractors are handed / an HTTP-level proxy.

**Decision:** `jobpipe/http.py::PoliteClient`. Extractors receive a client; they
cannot make a request any other way.

**Why:** The rate limit is a promise to someone else's server, and the cost of
breaking it is getting the project blocked — which would end the data collection
this whole repo depends on. A promise implemented once is auditable; the same
promise re-implemented in four extractors is a bug waiting for the day a fifth
extractor is added by someone who copy-pastes the wrong one. The throttle is keyed
per host rather than globally, because throttling Greenhouse on account of a slow
Lever response would be pointless.

**Tradeoffs / costs:** Every extractor now depends on a shared class, so a change
there touches everything — which is the intent, but it does mean the client needs
real tests of its own (backoff, `Retry-After`, give-up behaviour) rather than
being covered incidentally.

**Revisit if:** we need genuinely different policies per source beyond what the
`Politeness` dataclass expresses.

---

## D-010: Rate limits — 1 req/s per host, 1 concurrent per host, 20 s timeout, 4 retries, full jitter (2026-12-04, phase 1)

**Context:** These are public, unauthenticated, undocumented-SLA endpoints run by
companies that owe us nothing. We need numbers.

**Decision:** As in the brief: `requests_per_second = 1.0`,
`max_concurrency_per_host = 1`, `timeout = 20 s`, `max_retries = 4`, backoff
`1s * 2**attempt` capped at 60 s with **full jitter** (uniform in `[0, window]`),
honouring `Retry-After` when it is longer. Retries only on
`408/425/429/500/502/503/504`. Env vars can only make it slower, never faster.

**Why each number:**
- *1 req/s, 1 concurrent*: a human clicking through a job board generates more load
  than this. It makes us invisible in anyone's logs, and a full daily run still
  finishes in ~2 minutes.
- *20 s timeout*: Greenhouse with `content=true` returns ~750 KB for a large board
  (measured: Databricks, 738,876 bytes in 297 ms). 20 s is ~60× the observed
  worst case — generous enough that a slow morning is not a failure, short enough
  that one hanging host cannot stall the run.
- *4 retries*: covers a transient blip and a short deploy window
  (worst case ≈ 1+2+4+8 s of backoff) without turning an hour-long outage into an
  hour-long run. A board that is down for an hour should be recorded as `failed`
  and handled by the close-detection rule (D-013), not waited out.
- *Full jitter, not fixed backoff*: if a board goes down, every client in the world
  retries on the same exponential schedule and lands simultaneously, which is how a
  recovering service gets knocked over again. Uniform jitter spreads our retry
  across the window. Chosen over "equal jitter" purely because it is simpler to
  explain and the difference is marginal at four retries.
- *Cap `Retry-After` at 60 s*: a server asking us to come back in 10 hours must not
  hang the daily run; we give up and record `failed`.

**Tradeoffs / costs:** Slow. A careers page needing several requests is minutes.
And we deliberately give up on long outages rather than eventually succeeding,
which pushes complexity into close detection.

**Revisit if:** we add enough companies that the run exceeds ~15 minutes, or any
host returns 429 at this rate (in which case: slow down, don't speed up).

---

## D-011: Synchronous HTTP client, not async (2026-12-04, phase 1)

**Context:** `httpx` offers both. Scraping is the textbook async use case.

**Options considered:**
- **async** — all hosts in flight at once; a run is as slow as its slowest host. Con:
  async plumbing through extractors, loader and CLI; tests need an event loop;
  per-host throttling needs semaphores and locks.
- **sync, hosts processed in sequence** — trivial to read, trivially testable. Con:
  total runtime is the sum of per-host times, not the max.

**Decision:** Synchronous, with the per-host throttle in `PoliteClient`.

**Why:** The rate limit, not concurrency, sets the runtime. At 1 req/s per host
and ~35 boards of ~1 request each, the whole daily extract is ~1–2 minutes either
way — and this is a job that runs once a day at 06:17 with nobody waiting on it.
Async would buy maybe a minute and cost real complexity in every layer, plus
`asyncio` in the test suite. Simple and readable beats clever when the clever
version wins nothing. I'd choose differently at 500 companies.

**Tradeoffs / costs:** Does not scale to hundreds of hosts; a single hanging host
delays everything behind it (bounded by the 20 s timeout × 5 attempts ≈ 100 s
worst case per URL). If we ever add many careers-page scrapers, that bound starts
to bite.

**Revisit if:** the daily run exceeds ~15 minutes, or the company list passes
~150. The migration path is `httpx.AsyncClient` plus an `asyncio.Semaphore(1)` and
a last-request timestamp per host — the same logic, in async form.

---

## D-012: Nothing is filtered at extraction time (2026-12-04, phase 1)

**Context:** We only care about Bangalore roles. It is tempting to drop
everything else at fetch time and save 90% of the storage.

**Decision:** Land every posting a board returns. Bangalore filtering happens in
the dbt models, against the `location_aliases` seed.

**Why:** Data dropped at extraction can never be recovered, and the filter is the
single most likely thing to be wrong. "Bangalore" appears as Bengaluru, BLR,
"Bengaluru, Karnataka, India", "India - Remote", "Remote (India)", and as a
secondary office on a multi-location posting. Every one of those is a filter bug
we can fix retroactively *only* because we kept the rows. Keeping everything also
gives us a free control group: "is this company hiring data engineers anywhere, or
just not in Bangalore?" is answerable.

**Tradeoffs / costs:** Roughly 10× the storage and row count we strictly need, and
every downstream model carries a `is_bangalore` predicate.

**Revisit if:** storage becomes a real cost — and even then, filter at *compaction*
time with a wide net, never at fetch time.

---

## D-013: A posting closes only after two consecutive complete, successful misses (2026-12-04, phase 0)

**Context:** "Closed" has to be inferred from absence, and absence is ambiguous: a
posting missing from today's data might be filled, or our fetch might have failed.

**Options considered:**
- **1 miss closes** — most responsive. Con: a single API hiccup closes a company's
  entire board on the same day, producing a fake mass-closure event.
- **2 consecutive misses from *successful, complete* fetches close** — one bad day
  cannot close anything. Con: closures are detected a day late.
- **N > 2** — even safer, even more lagged, and needs more history before any stat
  is usable.

**Decision:** Two consecutive misses, counted only across fetches whose
`ops.fetch_runs.status = 'success'`. A `failed` or `partial` fetch is **unknown**:
it neither closes a posting nor counts toward the two, and it does not break the
run of misses either.

**Why:** The failure mode being designed against is correlated, not independent. A
Greenhouse outage doesn't lose one posting, it loses every posting from every
Greenhouse company at once — which, under a 1-miss rule, reads as "400 jobs closed
on Tuesday" and silently poisons every days-open statistic. Requiring two
observations makes closure evidence rather than inference, and treating failures as
`unknown` rather than as absence is the part that actually does the work: it means
our *own* reliability never shows up as a hiring signal. Two rather than three
because the daily grain already lags reality and we accept one day of delay, not
two.

**Tradeoffs / costs:** `is_open` lags truth by up to two days, `days_open` is
biased upward by about a day, and a company whose board fails for a week has
postings stuck open that whole time (correctly flagged `unknown`, but still
counted as open by a naive query). Reopened postings start a new segment rather
than extending the old one, which means a posting briefly missing for board-side
reasons can split into two segments.

**Revisit if:** we see real reopen churn that looks like board flapping rather than
genuine reposting, or if a source turns out to paginate unreliably (in which case
the fix is stricter completeness checks on the fetch, not a bigger threshold).

---

## D-014: GitHub Actions now, Airflow later (never, probably) (2026-12-04, phase 0)

**Context:** Something has to run the pipeline at 06:17 IST every day.

**Options considered:**
- **GitHub Actions cron** — free for public repos, zero infrastructure, logs and
  failure emails included, and the scheduler lives next to the code. Con: schedules
  are best-effort and can be delayed or skipped under load; cron on a fork is
  disabled after 60 days of repo inactivity.
- **Airflow** (local Docker or managed) — real scheduling, retries, backfills, a UI,
  and the thing data-engineering job ads actually name. Con: a scheduler, a
  webserver, a metadata database and a worker to babysit, for one DAG with four
  linear tasks.
- **Windows Task Scheduler / cron on this laptop** — simplest. Con: only runs when
  the laptop is on, which makes the dataset a record of my sleep schedule.

**Decision:** GitHub Actions cron for v1. Airflow is named in the README as future
work, not built.

**Why:** The actual requirement is "run four steps in order, once a day, and tell
me loudly if it breaks". GitHub Actions does that with a 30-line YAML file and no
operational surface. Airflow's value — dynamic DAGs, backfill orchestration,
cross-task dependencies, pools — addresses problems this pipeline does not have,
and standing it up to orchestrate one linear DAG would be resume-driven
architecture. The honest interview answer is better too: knowing *why* you didn't
reach for Airflow is a stronger signal than having installed it.

**Tradeoffs / costs:** Best-effort scheduling means some days may run late or not
at all — directly visible as gaps in the data, which is why the run report tracks
coverage. No backfill machinery (we don't need it: missed days are unrecoverable
by nature, not by tooling). And Actions cron stops on an inactive repo, so a
quiet month silently ends collection.

**Revisit if:** we need fan-out across many workers, real backfills, or
dependencies between more than a handful of tasks. Dagster or Prefect would be
the more honest next step at this size, not Airflow.

---

## D-015: Each company's ATS is discovered by probing, not from memory (2026-12-04, phase 0)

**Context:** The brief lists 20 candidate companies with ATS unknown and says to
verify. I have priors about which company uses which board, and those priors are
from training data that is at best months stale — companies migrate ATS, and board
tokens change.

**Options considered:** write `companies.csv` from memory and fix the failures /
search the web per company / probe all three APIs for each candidate slug and keep
what answers 200.

**Decision:** `scripts/discover_ats.py` probes all three APIs for every candidate
slug, records HTTP status and board size, and only a live 200 with a non-empty
board earns a row in `companies.csv` with `verified_on`.

**Why:** A board token either answers or it doesn't — this is a question with a
cheap, authoritative, machine-checkable answer, so there is no reason to guess at
it. Keeping the script in the repo means the company list can be re-verified in
one command when a board goes dead, and `verified_on` records exactly when each
row was last known true. The guessing is confined to *candidate slugs*, where
being wrong costs one 404.

**Tradeoffs / costs:** ~360 requests of someone else's bandwidth for a one-time
answer (at 1 req/s, and Greenhouse probed without `content=true` to keep responses
small). Slug guessing misses companies whose token doesn't resemble their name —
those need a look at the careers page, so absence from the hit list is not proof a
company isn't on that ATS.

**Revisit if:** a board 404s on a daily run, which should trigger re-running
discovery for that company rather than silently dropping it.

---

## D-016: The User-Agent must carry a real contact channel, and the pipeline refuses to run without one (2026-12-04, phase 0)

**Context:** The brief specifies a descriptive User-Agent with a contact address.
That is easy to specify and easy to let slip — an empty env var in CI would
silently send anonymous traffic.

**Decision:** `load_settings()` raises if `JOBPIPE_CONTACT_EMAIL` is empty. There
is no default and no silent fallback. Unit tests pass `require_contact=False`
explicitly; no code path that opens a socket does.

**Why:** We are sending automated traffic to servers run by people who never
agreed to it. The minimum courtesy is being reachable, so that the first response
to a problem can be an email to us rather than a block on our IP range — and a
block would end the data collection this entire repo is built on. Making it a hard
failure rather than a warning is the difference between a policy and a wish.

**Tradeoffs / costs:** One more required secret in CI, and a first-run error for
anyone who skips the `.env` step. The error message says exactly what to do.

**Phase 0 note:** discovery ran before Faiz supplied an email, using
`https://github.com/Faiz-1606` as the contact — a real, reachable channel. To be
replaced with the email at Checkpoint 1.

**Revisit if:** never.

---

## D-017: Deferred to Checkpoint 1 — raw storage backend (S3 vs orphan `data` branch)

**Status:** OPEN. Needs Faiz's answer on whether he has AWS credentials he is
happy to use. A `jobpipe.storage` interface with `local` and `s3` backends is
being written either way, so the decision is a config value, not a rewrite.
Entry to be completed as D-017 once answered.

---

## D-018: Deferred to Checkpoint 1 — repository visibility (public vs private)

**Status:** OPEN. This has a real consequence beyond preference: GitHub Actions
minutes are free and unlimited on **public** repos but metered on private ones, so
a private repo puts the daily schedule on a budget. It also decides whether the
orphan `data` branch (if chosen under D-017) is world-readable. Entry to be
completed once answered.

---

## D-019: A company earns a place on the list by evidence, not by reputation (2026-12-04, phase 0)

**Context:** Discovery found 51 live boards — more than the 25–40 the brief asks
for — so the list had to be cut. "Has a Bangalore office" turned out to be a
belief I held about companies, not a fact in the data, and I was wrong about
several (Druva and SingleStore: India engineering is Pune, not Bangalore).

**Options considered:**
- **Include every live board** — maximum coverage, no judgement needed. Con: we would
  fetch a 264-posting Coinbase board every morning forever for zero Bangalore rows,
  and the BLR signal would be buried in noise.
- **Include only companies with Bangalore postings today** — tightest. Con: a company
  with a Bangalore office and a currently-empty board gets excluded, and we lose the
  ability to see them *start* hiring, which is one of the more interesting signals.
- **Evidence plus a deliberate control group** — chosen.

**Decision:** A company is included if **(a)** at least one posting matched a
Bangalore string at verification, **or (b)** it is India-headquartered, **or (c)**
it has a Bangalore engineering site *and* a board under ~50 postings, so being
wrong is cheap. Four companies are kept explicitly as a **control group** with
zero Bangalore postings at verification (Yugabyte, Atlan, Redis, Airbyte — 68
postings combined), and their `notes` say so.

Result: 37 API companies + 3 careers pages = **40**, with 5,916 postings and 613
Bangalore-matching at verification.

**Why:** The control group is the part that earns its keep. Without it, every
answer to "is this company hiring data engineers in Bangalore?" is conditioned on a
list we built *because* they were hiring in Bangalore — a sampling bias that would
make any trend claim meaningless. Four companies that currently post nothing in
Bangalore give us a baseline for "started hiring here" as a real event. Companies
were otherwise cut on measured cost: a 264-posting board with zero Bangalore rows
is ~275 KB of someone else's bandwidth per day for nothing.

**Tradeoffs / costs:** The inclusion rule used a crude regex over raw JSON
(`bangal|bengal|\bblr\b`) as its Bangalore signal. That is good enough to *choose
companies* but it is not the pipeline's location logic — the models use the
`location_aliases` seed, and a company could have been excluded because its
location strings are shaped unusually. The list is also a snapshot: `verified_on`
is 2026-12-04 and it will rot. And the rule bakes in my judgement about which
cities companies have engineering in, which is exactly the kind of belief that was
already shown wrong twice here.

**Revisit if:** a control-group company starts posting in Bangalore (good — that
was the point), or the list has not been re-verified in six months. Re-running
`discover_ats.py` + `build_companies_seed.py` is the refresh.

---

## D-020: Swiggy, Zerodha and PhonePe are the Playwright targets; Zepto is dropped (2026-12-04, phase 0)

**Context:** The brief wants 2–3 careers pages that are *not* on Greenhouse, Lever
or Ashby, scraped properly with a browser. Seven candidates passed robots.txt.
Picking them by name would have been guessing about whether a browser is even
needed, so `scripts/probe_careers_pages.py` fetched each page's static HTML first.

**What the probe actually found:**

| candidate | static bytes | roles in HTML | marker |
|---|---|---|---|
| Swiggy | 865 | 0 | React root |
| Zerodha | 974 | 0 | React root |
| PhonePe | 226,778 | 0 | none |
| BrowserStack | 231,540 | 1 | none |
| Postman | 276,813 | 0 | none |
| Juspay | 207,914 | 0 | none |
| Zepto | 0 | 0 | **HTTP 202, empty body** |

**Decision:** Scrape **Swiggy**, **Zerodha** and **PhonePe**. Drop **Zepto**
outright. Keep BrowserStack, Postman and Juspay as documented reserves.

**Why these three:** They are three genuinely different scraping problems, which
is the point of doing this part properly rather than three times over.
- *Swiggy and Zerodha* are near-empty SPA shells — 865 and 974 bytes with a React
  root and nothing else. There is no HTML to parse, so a browser is not a
  preference here, it is the only option. Both are Bangalore-headquartered.
- *PhonePe* is the opposite shape and the more instructive one: 227 KB of static
  HTML that contains **zero** job titles. The page is fully server-rendered
  marketing with the postings arriving by a later XHR. That makes it the case where
  the right answer may be to call the underlying JSON endpoint directly rather than
  render the page — cheaper, far more stable than DOM selectors, and a decision
  worth having made deliberately in Phase 3.

**Why Zepto is dropped:** its careers page answered **HTTP 202 with a zero-byte
body**. That is a bot-challenge or queue response — the site declining to serve an
automated client without saying so in robots.txt. robots.txt permitting a path is
not the same as the site consenting to automated access, and working around a
challenge is exactly the line this project does not cross. Dropped, and recorded
here so nobody tries again.

**Tradeoffs / costs:** Three scrapers is three parsers to maintain, and they are
the most fragile code in the repo — a redesign breaks them silently, which is why
the brief's "0 postings means `failed`, not `success`" rule matters most here.
Playwright also adds a browser download to any CI job that runs these, which is
why D-007 keeps it in an optional extra.

**Revisit if:** one of the three redesigns and the parser cannot be fixed in
reasonable time — swap in BrowserStack, Postman or Juspay from the reserve list
(all three robots-checked on 2026-12-04). If Swiggy or Zerodha ever starts
returning a bot challenge like Zepto's, it comes off the list the same way.

---

## D-021: Raw lands on an orphan `data` branch, accumulating at the tip (2026-12-04, phase 1)

**Supersedes the open placeholder D-017.**

**Context:** D-017 was left open pending whether Faiz had AWS credentials he was
happy to use. He does not ("i do not have any credits"), so S3 is off the table
and the git-scraping pattern it is. The measured volume is **7.1 MB/day gzipped,
2.59 GB/year** (`scripts/measure_payloads.py`).

**Options considered, given no cloud storage:**
- **Orphan `data` branch, all raw files kept at the tip** — the tip is always the
  complete landing zone, so a full rebuild (D-004) is one shallow fetch. Con: that
  fetch grows every day.
- **Orphan `data` branch, tip holds only today, history holds the rest** — tiny daily
  fetch. Con: a full rebuild needs the entire branch history cloned, so the thing we
  do *every run* becomes the expensive one. Wrong way round.
- **Commit raw to `main`** — simplest. Con: poisons the code repo; anyone cloning to
  read the project downloads gigabytes of job postings.

**Decision:** An orphan branch named `data`, with no shared history with `main`,
holding the full `data/raw/...` tree at its tip. CI shallow-fetches it
(`--depth 1`), loads, appends the new run's files, and pushes.

**Why:** Keeping everything at the tip is what makes the full-rebuild loader
(D-004) cheap in the common case — one shallow fetch gets the whole landing zone,
with no history walking. An orphan branch keeps it out of `main`'s history
entirely, so `git clone` of the project stays small and a reviewer reading the code
never downloads the data.

**Tradeoffs / costs — and this one has a real runway, so here are the numbers.**
The daily shallow fetch costs whatever the landing zone currently weighs, growing
7.1 MB/day:

| elapsed | data branch tip | daily CI fetch |
|---|---|---|
| 30 days | ~210 MB | ~210 MB |
| 70 days | ~500 MB | ~500 MB |
| 140 days | ~1.0 GB | ~1.0 GB |
| 365 days | ~2.6 GB | ~2.6 GB |

GitHub's recommended repository ceiling is ~1 GB, so this design has roughly a
**five-month runway** before it needs the follow-up below. That is acceptable for
v1 — the project needs to be collecting *today* (D-008), and five months is far
beyond the point where we will know whether any of this is worth keeping.

**The named follow-up, so this is a plan and not a surprise:** compact to
**content-addressed storage**. The dominant waste is that an open posting is
re-stored in full every day it stays open — a posting open 30 days is stored 30
times. Storing each unique posting body once under its `sha256` plus a small daily
manifest of which hashes were present would cut volume by roughly the mean
days-open, likely 10×. The `description_hash` the staging models already compute
is half of that work. Raw stays immutable either way: compaction writes a new
representation, it does not edit what the server sent.

**Revisit if:** the data branch tip exceeds **1 GB**, or the CI fetch step exceeds
**5 minutes** — whichever comes first. The first response is content-addressed
compaction, not deleting history.

---

## D-022: The fetch log lands in raw, not only in the warehouse (2026-12-04, phase 1)

**Context:** The brief puts the fetch log in an `ops.fetch_runs` table. But D-002
says the warehouse is disposable and rebuilt from raw, and D-013 says close
detection reads `ops.fetch_runs` to decide whether a posting's absence is a closure
or an outage. Those two statements are in direct conflict: if the fetch log exists
only as a DuckDB table, then dropping the warehouse destroys the record of which
fetches succeeded — and the rebuilt warehouse cannot tell an outage from a mass
closure. Every `days_open` figure in the project would quietly depend on state we
had declared disposable.

**Options considered:**
- **`ops.fetch_runs` as a DuckDB table only** — as literally specified. Con: the
  warehouse stops being rebuildable in any meaningful sense; the most
  interpretation-critical data in the project becomes the one thing with no backup.
- **Write the fetch log to the raw landing zone as well, and load it like any other
  raw input** — the log becomes an observation, same as the postings themselves.
- **Reconstruct fetch status from the presence of raw files** — no extra writing.
  Con: cannot distinguish "fetched successfully, board was genuinely empty" from
  "fetch failed, nothing written", which is exactly the distinction that matters.

**Decision:** Every run writes `_fetch_runs.jsonl` into its raw run directory
alongside the page files. The loader reads those into `ops.fetch_runs` like any
other raw source. The DuckDB table is a projection of raw, never the original.

**Why:** It makes the warehouse genuinely disposable, which is the property the
whole landing-zone design exists to provide (D-002). It also keeps the failure
record *immutable*: a day we failed to fetch Meesho is a historical fact, and it
should not be possible for a later run to quietly change it. And it preserves the
distinction the third option loses — an empty-but-successful fetch and a failed
fetch produce completely different closure behaviour under D-013, so they must be
separately recorded, not inferred from a missing file.

This is a deliberate departure from the brief's wording, made because the brief's
own rules (raw is truth; the warehouse is disposable) require it.

**Tradeoffs / costs:** The fetch log is written twice — once as raw JSONL, once as
a loaded table — so the loader has one more input, and a failed *write* of the log
is now a failure mode of its own. The JSONL is tiny (a few KB per run) so volume is
not a concern.

**Revisit if:** never, unless the warehouse stops being rebuildable by design.

---

## D-023: Three exit codes, and a failure threshold rather than fail-on-any (2026-12-04, phase 1)

**Context:** The brief says "a failed run must fail the workflow, so GitHub emails
me". But with 37 boards fetched from four different companies' infrastructure,
*some* board will 503 on *some* morning. The question is what counts as a failed
run.

**Options considered:**
- **Exit non-zero if any company fails** — matches the brief's wording most literally.
  Con: the workflow would be red most weeks for reasons that are not our problem and
  need no action. A notification that fires on days nothing is wrong trains you to
  ignore it, and then it fails to fire on the day something is.
- **Always exit 0, report failures in the run report** — never cries wolf. Con: a
  total outage, an expired dependency or a broken parser would land silently, and
  silence is indistinguishable from success.
- **A threshold, with a separate code for systemic failure** — chosen.

**Decision:** Three exit codes:

| code | meaning | when |
|---|---|---|
| 0 | healthy | ≥ 80% of fetches succeeded |
| 1 | degraded | ran, but success rate below `--min-success-rate` (default 0.80) |
| 2 | systemic | **zero** companies succeeded |

Individual failures are always recorded in `ops.fetch_runs` and listed in
`reports/run_<date>.md` regardless of exit code.

**Why:** The two codes separate the two situations that need different responses.
Exit 2 means something is wrong *with us* — no network, bad credentials, an import
error, a dependency that vanished — and nothing downstream should be trusted.
Exit 1 means the pipeline worked but the data is thin today, which is worth a look
but is not an emergency. Exit 0 with three failures listed in the report is normal
operations, and under D-013 those three companies are simply `unknown` for the day,
which the models already handle correctly.

The threshold is 80% because a single bad board out of 37 is 2.7%, so 80% only
trips when something has gone wrong across a whole source — which is exactly when
a human should look. It is a flag rather than a constant so the workflow can be
stricter than a local run.

**Tradeoffs / costs:** A slow, partial degradation — one company failing every day
for a month — stays under the threshold and never alerts. That is a real gap, and
the thing that closes it is the volume-anomaly test in Phase 5 (a company's count
dropping against its trailing median), not the exit code. Worth being clear that
the exit code is a *coarse* signal and the data-quality tests are the fine one.

**Revisit if:** the 80% threshold either fires on days nothing is wrong, or fails
to fire on a day something is. Both are evidence; neither has been observed yet
because this is the first run.

---

## D-024: Read timeout raised to 30 s, connect timeout separated at 10 s (2026-12-05, phase 1)

**Supersedes the timeout value in D-010.** Everything else in D-010 stands.

**Context:** The brief specified a 20 s timeout. The first full run measured
response times across all 37 boards, and two Lever boards landed almost exactly
on it:

| board | bytes | duration | attempts |
|---|---|---|---|
| lever/meesho | ~1.0 MB | **20,005 ms** | 1 |
| lever/hevodata | ~0.9 MB | **20,703 ms** | 1 |
| lever/cred | 79 KB | 1,133 ms | 1 |
| greenhouse/databricks | 9.4 MB | 2,364 ms | 1 |

Both succeeded on the first attempt, so neither was a timeout. But Greenhouse
served 9.4 MB in 2.4 s while Lever took 20 s for 1 MB — roughly 50 KB/s against
4 MB/s. Lever is simply slow on its larger boards, and a 20 s limit put a normal
morning one hiccup away from being recorded as a failure.

(They succeeded *because* `httpx.Timeout(20)` is per-operation, not total: no
single read stalled 20 s even though the whole request took 20.7 s. Relying on
that distinction for correctness would be fragile.)

**Options considered:** keep 20 s and accept occasional false failures / raise the
single timeout / split connect from read.

**Decision:** read timeout **30 s**, connect timeout **10 s**, set separately via
`httpx.Timeout(30, connect=10)`.

**Why split them:** they answer different questions. A host that cannot complete a
TCP handshake in 10 s is down, and waiting 30 s to learn that delays the other 36
companies for nothing. A host that has accepted the connection and is slowly
streaming a megabyte of job descriptions is *working*, and deserves patience. One
number cannot express both, and the single-number version has to be set to the
looser of the two, making every dead host expensive.

This also stays on the right side of D-010's rule that configuration may only make
us gentler: 30 s is more patient than 20 s, not less.

**Tradeoffs / costs:** A genuinely hung host now costs up to 30 s per attempt and
~150 s across five attempts, up from ~100 s. With the synchronous client (D-011)
that time is serial, so one pathological host delays everything behind it. The
10 s connect timeout is what keeps the common dead-host case cheap.

**Revisit if:** a board is recorded as failed with a timeout error despite being
up, or the total run time becomes dominated by waiting.

---

## D-025: The raw fetch log stores fetch facts; parse facts are recomputed at load time (2026-12-05, phase 1)

**Refines D-022.**

**Context:** The first full run exposed a flaw in D-022 as written. The fetch log
landed in raw contains both:

- *fetch facts* — HTTP status, bytes, duration, pages, attempts. Immutable truths
  about an HTTP interaction that happened at a point in time.
- *parse facts* — `n_postings`, `n_invalid_postings`, `unknown_fields`, and the
  derived `status`. These are a property of **our parser**, not of the server.

That run recorded eight Greenhouse boards as `partial` with 100% invalid postings,
because the schema required `metadata` to be a list and Greenhouse sends
`"metadata": null` on boards with no custom fields. The parser was then fixed. But
the fetch log is in the immutable landing zone, so those eight records still say
`partial` with 756 invalid postings — a claim that is now false, about data that is
now perfectly parseable.

Left alone, this would quietly corrupt close detection: eight boards would be
`unknown` for 2026-12-04 forever, so nothing could close there that day, for a
reason that no longer exists.

**Options considered:**
- **Rewrite the landed fetch log after fixing a parser** — makes the numbers right.
  Con: raw stops being immutable, which is the one guarantee the whole design rests
  on (D-002). Unacceptable.
- **Re-fetch the day** — impossible in general: the board's contents on 2026-12-04
  no longer exist to be fetched.
- **Split the two kinds of fact** — the loader takes fetch facts from the raw log
  verbatim, and recomputes posting counts, invalid counts, drift and `status` by
  re-parsing the landed pages with the *current* parser.

**Decision:** The third. `ops.fetch_runs` in the warehouse is built as:
fetch-level columns copied from `_fetch_runs.jsonl`, and
`n_postings` / `n_invalid_postings` / `unknown_fields` / `status` recomputed from
the landed pages at load time. The raw log keeps its original values and is never
edited; the recomputed values carry a `parser_version` so the two can be compared.

**Why:** It is the only option that keeps both promises at once — raw is immutable
*and* fixing a parser repairs history. It also draws the line in the right place: a
503 from Greenhouse is a historical fact that no later code change can alter, while
"this response contained 756 unparseable postings" is a statement about a parser
version, and parser versions change. Recording a derived value as though it were an
observation is what created the problem.

Concretely this is what makes D-002's claim real rather than aspirational: the
2026-12-04 run's eight broken boards were fully recovered from the landed bytes
with no refetch, and
`tests/test_schemas.py::test_every_landed_board_validates_after_the_fix`
re-parses the actual raw files to prove it.

**Tradeoffs / costs:** The loader does more work — it must re-parse every page on
every full rebuild, not just read the log. At current volume that is seconds, and
D-004 already commits us to a full rebuild. `status` also becomes a value that can
*change* for a past date when the parser improves, which is initially
counter-intuitive; the `parser_version` column is there so the change is
explicable rather than mysterious.

**Revisit if:** re-parsing dominates load time, at which point the recomputed
values can be cached per `(run_id, parser_version)`.

---

## D-026: Correcting D-024's reasoning — Lever's latency is variable, not size-dependent (2026-12-05, phase 1)

**The decision in D-024 stands unchanged** (30 s read timeout, 10 s connect
timeout). This entry exists because the *reason* given for it was wrong, and the
log is append-only, so the correction is a new entry rather than an edit.

**What D-024 claimed:** that Lever is slow on larger boards — "roughly 50 KB/s
versus 4 MB/s" — inferred from the first run, where the two largest Lever boards
took ~20 s and the two smallest took ~1 s.

**What the second run showed.** Same four boards, 24 hours later, byte-identical
responses, all single-attempt 200s:

| board | stored bytes | 2026-12-04 | 2026-12-05 |
|---|---|---|---|
| cred | 11,965 | 1,133 ms | **11,193 ms** |
| mindtickle | 43,281 | 297 ms | 463 ms |
| hevodata | 81,006 | **20,703 ms** | 1,442 ms |
| meesho | 112,241 | **20,005 ms** | 796 ms |

The smallest board was the slowest on day two. The two boards that took 20 s on
day one returned in under 1.5 s on day two. There is no throughput relationship;
Lever's response time varies by request, by up to ~20 s, independent of payload.

**Why I got it wrong, since that is the useful part:** with a single run, size and
duration happened to rank identically across four data points, and four points
ranking the same way is not evidence of a mechanism — it has a 1-in-24 chance
under pure noise. I reached for a plausible causal story (bandwidth throttling)
when the honest statement available from one run was "two Lever boards took 20 s,
cause unknown". One extra day of data falsified it.

**What changes in practice:** nothing in the configuration, but the risk
assessment is different and worse in one respect. A size-related slowdown would
affect two known boards predictably; variable latency means *any* Lever board can
spike toward the timeout on any morning, including the 12 KB one. The 30 s read
timeout covers the observed worst case (20.7 s) with ~45% headroom, and the retry
policy covers a spike beyond it.

**Tradeoffs / costs:** Still only two observations per board. If a spike beyond
30 s appears, the answer is a Lever-specific timeout rather than raising the
global one, since Greenhouse and Ashby show no such behaviour.

**Revisit if:** a Lever fetch is recorded as failed with a timeout error, or
daily timings accumulate enough to show a distribution rather than two points.

---

## D-027: Punctuation is folded to ASCII by an explicit measured table, because NFKC misses the top of the distribution (2026-12-05, phase 1)

**Context:** `jobpipe/text.py::_collapse` normalised description text with
`unicodedata.normalize("NFKC", ...)`, and the comment above it claimed that this
folded "the typographic variants real postings are full of -- U+2013 en dash,
U+2019 curly apostrophe, U+00D7 multiplication sign -- into forms a skill regex
has a chance of matching."

That claim is false, and a test written to assert it is what exposed it. NFKC
applies *compatibility decompositions*. Curly quotes and the dash family do not
have one, so NFKC returns them exactly as it found them.

Measured over all 11,813 landed postings with `scripts/measure_punctuation.py`
(HTML stripped, no normalisation applied, so the census reflects what the sources
actually send): **64 distinct punctuation, symbol and space characters, 180,801
occurrences. Of the 30 occurring at least 50 times, NFKC folds 9 and leaves 21
unchanged** — and those 21 include almost the entire top of the distribution:

| char | occurrences | NFKC result | we fold to |
|---|---|---|---|
| U+2019 right single quote | 84,922 | unchanged | `'` |
| U+00A0 no-break space | 33,275 | → U+0020 | ` ` |
| U+2014 em dash | 29,887 | unchanged | `-` |
| U+2013 en dash | 6,302 | unchanged | `-` |
| U+2022 bullet | 4,334 | unchanged | `-` |
| U+201C / U+201D double quotes | 1,839 each | unchanged | `"` |
| U+2011 non-breaking hyphen | 912 | **→ U+2010** | `-` |
| U+2018 left single quote | 774 | unchanged | `'` |
| U+25CF black circle | 450 | unchanged | `-` |
| U+2010 hyphen | 90 | unchanged | `-` |

The full table, including every character deliberately left alone, is in
`reports/punctuation.md`.

**The sharpest single data point is U+2011.** It is the one dash character NFKC
*does* act on — and its decomposition is U+2010 HYPHEN, which is still not an
ASCII hyphen. So even where NFKC touches a dash it does not produce the
character a regex is written against: 912 occurrences move from one non-ASCII
hyphen to another and nothing downstream improves.

**Options considered:**

1. *Delete the NFKC call and the comment.* Honest, and the smallest change. But
   it leaves the actual problem in place: a true hyphen character occurs 1,002
   times (912 as U+2011 plus 90 as U+2010), and a posting writing "back‑end" with
   one does not match a regex containing an ASCII hyphen. That is a silent miss
   in Phase 6 skill extraction — no error, just a lower number.
2. *Keep NFKC, fix only the comment.* Also honest, same problem left in place.
3. *Fold aggressively: strip every non-ASCII character.* Would destroy the 112
   Japanese-language postings outright, and the brief's rule is to land
   everything and filter later.
4. *Explicit translation table of measured characters, NFKC retained for what it
   genuinely does.* Chosen.

**Decision:** Keep `NFKC` — the measurement shows it earns its place, just not
for the reason originally claimed. It folds 9 of the 30 frequent characters,
including the second most common character in the whole corpus (U+00A0, 33,275),
full-width parentheses, colon and solidus (1,174 together), the trade-mark sign
(428) and the ellipsis (94). Full-width forms matter here precisely because 112
postings are Japanese-language (D-028), where full-width Latin is ordinary; NFKC
also folds ligatures (`ﬁ` → `fi`). Then apply an explicit `str.maketrans` table covering the
characters that were measured: the quote family → `'` / `"`, the dash family
(U+2010 through U+2015, plus U+2212) → `-`, hand-typed bullets (U+2022, U+25CF,
U+2023, U+25AA) → `-` to match the `<li>` handling, the exotic spaces → a plain
space, and the invisible characters (zero-width space/joiner, soft hyphen, BOM)
→ removed.

**Explicitly not folded, though frequent:**

- **U+30FB katakana middle dot (1,086) and U+00B7 middle dot (389).** These
  separate words *inside* a word — `マネージャー・アーキテクト` is one title. Mapping
  them to `-` the way a bullet is mapped would rewrite real words. This is the
  case that makes "fold anything that looks like punctuation" wrong.
- **U+3001 / U+3002 ideographic comma and full stop (9,028 together), U+300C /
  U+300D corner brackets (216).** Already correct for the language they are in.
- **U+2192 arrow (962), U+20AC euro (992), U+00AE registered (468), U+00A3 pound
  (56), U+2265 ≥ (80).** No effect on matching — `\bJava\b` already matches
  `Java®`, since `®` is not a word character — so rewriting them would only make
  the stored text less faithful to the source.

**Why:** Three reasons, in order of weight.

1. *The dashes change results.* This is the only part with a measurable
   downstream effect. ~1,000 occurrences of a character that defeats an ASCII
   hyphen regex is a real source of undercounting in skill extraction, and
   undercounting is invisible — it reads as the skill being less in demand.
2. *A comment that claims a transformation that does not happen is worse than no
   comment.* It is the kind of thing a reader trusts and builds on. The fix had
   to include a test that fails if the claim is ever believed again, which is
   `test_nfkc_alone_would_not_fold_the_commonest_characters`.
3. *Each entry in the table is justified by a count from the real corpus*, not by
   a guess about what might appear. The only speculative entries are
   near-neighbours of characters that did appear (U+2012, U+2015, U+201A, U+201B,
   U+2032, U+2033, U+2212, U+2023, U+200C, U+200D, U+FEFF), which cost nothing
   and close an obvious gap.

**Provenance note:** the figures in this entry come from
`scripts/measure_punctuation.py` as committed. An earlier draft, written minutes
before in the same session, carried slightly different counts taken from a
throwaway script that measured *after* normalisation. That inflated U+2010 to
1,002 by counting the U+2011 occurrences NFKC had already folded into it, and
hid U+00A0 entirely because the old code removed it before counting — which is
exactly why the committed script passes `normalise=False`. A census taken
through the transformation it exists to justify shrinks every time the table
grows. The decision itself did not change; only the evidence for it got more
accurate, and it is recorded here rather than silently replaced.

**Tradeoffs / costs:**

- **This rewrites text we store.** Raw keeps the original bytes (D-002), and
  staging text is a projection recomputed at load time (D-025), so the
  transformation is reversible by rebuilding — but anyone reading the warehouse
  is reading folded text, and `description_hash` is computed over it.
- **An apostrophe fold loses a real distinction** in a few languages. Not in this
  corpus; accepted.
- **The table is a maintenance surface.** A character that starts appearing next
  year will not be in it. Mitigated by the measurement script being committed and
  cheap to re-run, not by trying to be exhaustive now.
- **NFKC stays, so its other effects stay too** — `①` → `1`, `㍿` → `株式会社`. All
  harmless here, but they are not individually justified the way the table is.

**Revisit if:** the Phase 6 skill-extraction evaluation shows misses traceable to
a character not in the table; or re-running
`scripts/measure_punctuation.py` on a later corpus shows a new punctuation
character above ~50 occurrences; or a non-Latin posting ever needs to reach the
marts rather than being filtered out by location, at which point folding rules
need to be language-aware rather than global.

---

## D-028: Non-English postings are landed and filtered by location, not detected or translated (2026-12-05, phase 1)

**Context:** Measuring punctuation turned up 1,450 distinct CJK and kana
characters in the corpus. 112 postings across six boards are Japan-located, most
of them written in Japanese:

| board | postings with >50 CJK characters |
|---|---|
| greenhouse/rubrik | 38 |
| greenhouse/datadog | 34 |
| ashby/snowflake | 22 |
| greenhouse/mongodb | 8 |
| ashby/clickhouse | 6 |
| greenhouse/databricks | 4 |

Example titles: `シニアコンサルティングエンジニア` (ClickHouse, location `Japan`),
`Technical Architect` (Snowflake, location `JP-Tokyo`). Greenhouse's `language`
field reads `ja` on 30 of them, `en` on 54 and `null` on 28 — so the field is
present but not reliable enough to filter on.

**Options considered:**

1. *Drop non-English postings at extraction.* Violates the brief's rule directly:
   don't filter at extraction time, data dropped there can never be recovered.
2. *Language-detect and store a `language` column.* A dependency and a model to
   evaluate, for a population that the Bangalore location filter already removes.
3. *Land everything; let the location filter handle it.* Chosen.

**Decision:** Land them unchanged. These postings are excluded by the same
location filter that excludes every other non-Bangalore posting — `Japan` and
`JP-Tokyo` are not Bangalore aliases — so no language-specific handling is
needed anywhere in the pipeline. The folding table (D-027) is written so it does
not damage them.

**Why:** The brief's reason for not filtering at extraction is exactly this
situation: a posting that looks irrelevant today is the control group tomorrow.
"Does this company post more in Bangalore or Tokyo?" is answerable from landed
raw and unanswerable if extraction had dropped it. And adding language detection
to serve a population that is filtered out anyway is work with no consumer.

**Tradeoffs / costs:** The skill dictionary is English-only, so these postings
would yield near-zero skills if they ever reached `bridge_posting_skills`. They
do not, because they are filtered by location first — but that is an ordering
dependency rather than a guarantee, so it is stated in the model as a comment
rather than left implicit. If the project later reports on a non-Bangalore
market, the skill extractor's coverage for that market is unmeasured and should
not be assumed.

**Revisit if:** the project widens beyond Bangalore; or a Bangalore-located
posting turns up in a language other than English, which would put non-English
text inside the filtered population for the first time.

---

## D-029: Measured raw volume is 18% above the Phase 0 estimate; the data-branch runway is four months, not five (2026-12-05, phase 1)

**Updates the volume figures in D-021.** The storage decision itself — orphan
`data` branch rather than S3 — is unchanged, as is the named follow-up
(content-addressed compaction). Only the runway moves, and it moves the wrong
way, so it is recorded rather than left to be discovered later.

**Context:** D-021's runway table was built on the Phase 0 estimate of
**7.1 MB/day**, derived from `scripts/measure_payloads.py` sampling six boards
and extrapolating across forty. Two complete daily runs have now landed all 37
API boards, so the estimate can be replaced with a measurement:

| date | page files | stored bytes |
|---|---|---|
| 2026-12-04 | 38 | 8,424,686 |
| 2026-12-05 | 37 | 8,401,283 |

**8.40 MB/day, +18.3% against the estimate.** Day-to-day variation is 0.3%, so
this is a stable figure rather than two noisy samples. Annualised: **3.07 GB/year
against the 2.59 GB** in D-021.

Revised runway, replacing D-021's table:

| elapsed | data branch tip | D-021 said |
|---|---|---|
| 30 days | ~252 MB | ~210 MB |
| 60 days | ~504 MB | ~430 MB |
| **119 days** | **~1.0 GB** | ~1.0 GB at 140 days |
| 365 days | ~3.07 GB | ~2.6 GB |

**Decision:** Keep the data branch and the 1 GB trigger. Treat the runway as
**~119 days / four months** from the first collected day (2026-12-04), i.e. to
roughly **early April 2027**, rather than the five months D-021 states.

**Why the estimate was low, since that is the reusable part:** the Phase 0 sample
was six boards chosen to span the size range, and the extrapolation multiplied a
mean bytes-per-posting by an expected posting count. Both inputs were
approximately right; what the sample omitted is the per-file overhead that forty
small boards carry — 37 manifests and 37 fetch logs per day, plus gzip's poorer
ratio on small payloads (the Phase 0 table already showed 6.2x on Groww's 9-posting
board against 10.5x on Databricks' 858-posting board, and the extrapolation used a
blended ratio). A sample chosen to span a range does not represent the
*distribution* within it, and this corpus is mostly small boards.

**Tradeoffs / costs:** Four months is still well beyond the point at which the
project will have proved or disproved its own value, so nothing is pulled forward
and no work changes today. The cost of being wrong in this direction is that the
compaction follow-up arrives about three weeks earlier than planned.

**Revisit if:** the daily figure moves more than ~10% from 8.40 MB, which would
most likely mean boards were added or a source changed what it returns; or the
data branch tip passes 750 MB, at which point compaction should be started rather
than scheduled.

---

## D-030: The contact address goes in the request header only, never in anything we publish (2026-12-06, phase 1)

**Builds on D-016**, which established that the User-Agent must carry a real
contact channel and that the pipeline refuses to run without one. D-016 did not
say what the value should be or where else it may appear.

**Context:** At Checkpoint 1 I chose my own email address as the
contact. That settles the header. It does not settle three other places the same
string was being written:

1. `reports/run_<date>.md`, which is **committed to the repository**.
2. The CLI's own stdout — which in GitHub Actions becomes the workflow log, and
   **a public repository's Actions logs are world-readable**.
3. Any future workflow echo or debug output.

The first two were already live: `cli.py` passed `settings.user_agent` to both
`typer.echo` and `_write_report`.

**The inconsistency that forced the decision.** `docs/sources/pii_scan.md`
argues, in this project's own words, that redaction is kept even though the
corpus contains almost no personal data because "republishing even a role address
in bulk is how a mailbox ends up on spam lists." The project applies that
reasoning to addresses it finds in other people's job postings. Applying it to
strangers' addresses while publishing my own in every committed run
report would be incoherent.

**Options considered:**

1. *Publish the full address everywhere.* Simplest, and arguably defensible since
   a crawler's contact is meant to be findable. But GitHub repositories are
   crawled by address harvesters far more aggressively than 37 ATS boards will
   ever look at a request header, so the exposures are not comparable.
2. *Use a GitHub profile URL as the contact instead.* Avoids the problem by
   having no address at all, but makes the contact channel weaker — it only works
   if the account exists and exposes a way to reach a human. Offered and not
   chosen.
3. *Keep the address out of the header too, and put it only in the repo.* Inverts
   the priority: the header is the one place it is actually needed.
4. *Real address in the header, redacted form everywhere we publish.* Chosen.

**Decision:** Two properties on `Settings`:

- `user_agent` — the real string, with the full address. Passed to
  `PoliteClient` and therefore into the HTTP header. One call site.
- `user_agent_redacted` — same product, version and project URL, with the local
  part reduced to its first character: `f...@gmail.com`. Used by the run report
  and by the CLI's stdout.

The domain is deliberately kept. It says what kind of channel the contact is, and
it is enough to notice that the contact changed between runs, without being
harvestable.

**Why:** The two exposures differ by orders of magnitude and should not be
decided together. Sending an address in a request header to 37 boards is the
deal we made with those boards in exchange for fetching their data — it is the
*point* of D-016, and withholding it would make the politeness claim hollow.
Committing it to a git repository and printing it into public CI logs reaches an
unbounded audience of crawlers for no additional benefit: nobody who needs to
contact us is reading our run reports. Anyone with repository access who needs
the exact value reads `.env` or the repository secret.

**Tradeoffs / costs:**

- **The run report no longer records the exact string sent.** That is a small
  loss of fidelity in a record whose purpose is "what we told the servers". The
  domain plus the version and URL is enough to detect a change, and the exact
  value is recoverable from `.env` or the secret.
- **Two properties where there was one**, and a future call site could pick the
  wrong one. Mitigated by `tests/test_config.py`, which asserts the published
  form contains no local part for several address shapes, and by there being
  exactly one call site for the unredacted form.
- **This does not make the address private.** It is in git history on the
  commits themselves, as the author email, which is normal and separate. The
  decision is about not *republishing* it in content, in bulk, on every run.

**Revisit if:** the repository is made public and I would rather the
contact be a role address or an alias than a personal mailbox, which would be a
good reason to change the value in `.env` and change nothing in the code; or a
board asks for a different contact channel.

---

## D-031: Commit identity is the GitHub noreply address; the contact address stays in the header only (2026-12-07, phase 1)

**Extends D-030** from "what we publish in file content" to "what we publish in
commit metadata". Same reasoning, a place D-030 did not cover.

**Context:** D-030 kept the contact address out of `reports/run_<date>.md` and out
of stdout, and its "revisit if" named the condition that has now occurred: the
repository is going public. D-030 did not consider git metadata. All five commits
were authored and committed with a personal Gmail address, and **GitHub publishes
author email addresses on public repositories** — they are visible in the commit
view and in the public events API, which is crawled far more aggressively than a
request header sent to 37 ATS boards.

So the exposure D-030 was built to avoid existed anyway, by a route D-030 never
looked at.

**Also resolved here:** the project URL in the User-Agent pointed at
`github.com/Faiz-1606` while git's `user.name` was `drAkEn-69`, which looked like
a mismatch worth flagging. It was not one. `gh auth status` shows the
authenticated account is `Faiz-1606`; `drAkEn-69` is only a local display name.
`PROJECT_URL` has been correct since Phase 0 and needs no change.

**Options considered:**

1. *Leave it.* The address is already the published crawler contact, so arguably
   nothing is gained by hiding it. Rejected for the same reason as D-030: a
   request header and a crawlable public repository are different audiences by
   orders of magnitude.
2. *Make the repository private.* Solves it, but gives up free unlimited Actions
   minutes and the ability to link the repo in applications.
3. *Re-author with the plain `username@users.noreply.github.com` form.* This
   account was created 2023-02-10, and GitHub only attributes the ID-prefixed
   form for accounts created after July 2017 — so commits would show an
   unlinked author, which defeats the point.
4. *Re-author with the ID-prefixed noreply address.* Chosen.

**Decision:** Rewrite all five commits to author and commit as
`<id>+Faiz-1606@users.noreply.github.com`, and set the repository's local
`user.email` so future commits use it too. `user.name` is unchanged.

Done before any remote existed, so nothing was force-pushed and no collaborator
had to recover from a rewrite. `filter-branch`'s backup ref was deleted after
verification, which makes the old commits unreachable — they are therefore never
sent by `git push`, which sends only objects reachable from the pushed refs.

**Why:** Two reasons.

1. *This was the one moment the rewrite was free.* With no remote, re-authoring is
   a local operation with no coordination cost. After the first push it becomes a
   force-push, and after anyone clones it becomes their problem too. The cost of
   this decision rises permanently the moment the repo is pushed, which is a
   strong argument for making it now rather than carefully later.
2. *The commit metadata is not the contact channel.* Nobody who wants to report
   that this crawler is misbehaving goes looking in git history; they read the
   User-Agent, which still carries the real address. Nothing is lost by making
   commit identity an alias.

**Tradeoffs / costs:**

- **Every commit SHA changed.** Verified harmless: all five tree hashes and all
  five messages are byte-for-byte identical before and after, so only authorship
  moved. Any SHA written down elsewhere — and none is, since nothing is pushed
  and no doc cites a SHA — would be stale.
- **The recovery path is thinner.** The backup ref is gone; the old objects
  survive only in the reflog until it expires. Acceptable because the content was
  verified identical, so there is nothing to recover except two email strings.
- **`user.email` is local repository config and is not committed.** A fresh clone
  on another machine will use the global identity and quietly reintroduce the
  personal address. The CI workflow must set the identity explicitly rather than
  relying on it.
- **This does not retroactively protect the address.** It was never pushed
  anywhere, so in this case nothing was exposed — the decision is only valid
  because it was made before the first push.

**Revisit if:** a commit appears in `git log` with an address other than the
noreply one, which would mean a clone or CI job used a different identity; or
GitHub changes how noreply addresses are attributed.

## D-032: The `data` branch carries collection provenance, not the postings themselves (2026-12-07, phase 2)

**Revises the scope of D-021, and with it the volume figures in D-029.** The
storage *mechanism* they chose — an orphan `data` branch rather than S3 — is
unchanged, and so is the reason (no cloud credentials). What changes is what
goes on it. D-021 put the whole `data/raw/...` tree at the branch tip; this
entry keeps the manifests, the fetch logs and the run report there, and leaves
the payload on the machine that collected it.

**Context:** D-021 was written on 2026-12-04, while D-018 — repository public or
private — was still an open placeholder. D-018 was settled on 2026-12-06:
public. Neither decision is wrong on its own, and neither entry mentions the
other. They are only a problem together, and Phase 2 is the first point at which
anything actually executes them.

`docs/sources/pii_scan.md` already measured what the landed corpus contains:
**3,179 email occurrences across 2,918 postings, 10 distinct local parts**, of
which 3,039 occurrences are company role addresses (`hr@`, `recruiting@`,
`candidate_accessibility@`, `privacy@`) sitting in legally-required
accommodation boilerplate — and **2 occurrences with a `firstname.lastname`
shape**. Zero phone numbers. That document then states, as the third of three
consequences it asks the reader to be explicit about:

> The redaction boundary is the warehouse, not the landing zone — and the
> landing zone is not published.

Running D-021 against a public repository makes the second half of that sentence
false. It would also do in bulk the precise thing the same page gives as the
reason for redacting role addresses in the first place: "republishing even a
role address in bulk is how a mailbox ends up on spam lists." Applying that
argument to other people's addresses while publishing 3,179 of them would be
incoherent, and the brief's rule is simply "no personal data".

**Options considered:**
- **Publish the full raw tree as D-021 planned.** These are addresses the
  companies themselves put on public careers pages. Con: it contradicts a
  committed claim in our own docs; it republishes what is probably one real
  individual's address; and it is irreversible in a way almost nothing else here
  is. A public git history is forked, cached by third parties and archived; a
  later force-push recalls none of those copies.
- **Make the repository private.** Con: already decided the other way, and a
  portfolio nobody can read is not one.
- **Publish a redacted mirror of the raw files.** Con: the `sha256` in each
  manifest describes the exact bytes the server sent, which is the entire point
  of keeping it. A redacted copy would not match it, so the published artifact
  would be neither the raw bytes nor the staged text — a third representation
  with no owner and no stated meaning.
- **Publish raw to a second, private repository** with a fine-grained token.
  Con: another repository, another secret, and the only copy is still inside one
  GitHub account.
- **Publish provenance only.** Manifests, fetch logs, run reports. Con: no
  off-machine copy of the payload.

**Decision:** The `data` branch holds exactly
`raw/**/_manifest.json`, `raw/**/_fetch_runs.jsonl` and `reports/run_<dt>.md`.
The payload stays in the local landing zone. Enforcement is
`scripts/check_publishable.py`, which runs before every push and is an
**allowlist, not a filter**: a file whose path it does not recognise aborts the
whole publish instead of being quietly dropped, because a silent skip is how a
published corpus becomes incomplete without anyone noticing.

**Why:** What the landing zone is *for* is re-parsing (D-002) and close
detection (D-013), and both of those run where the payload already is. What a
reader of this repository needs is different: the record of what was fetched,
when, whether it succeeded, and what it contained. That is what the manifests
and fetch logs are, and they carry no third-party text at all.

The part that turns a constraint into something worth having: each manifest
publishes the **sha256 of the exact bytes the board returned**, daily, in a
commit that is never rewritten. That makes a private corpus checkable by someone
who cannot see it — hash a raw file, compare it against the manifest committed
that morning, and you can tell whether it is what the server actually served. An
immutability claim only its author can verify is close to worthless, and this
costs nothing to publish.

The constraint also made the mechanism simpler, which is worth noticing rather
than taking credit for. D-021's design has the daily CI job fetch a branch whose
tip grows by 8.40 MB every day, and its "Revisit if" is a 1 GB ceiling about
four months out (D-029). Provenance-only removes that problem instead of
engineering around it. Measured, by publishing all three Phase 1 runs to a local
bare repository one day at a time and reading the packed object size after each:

| after | packed branch size | added that day |
|---|---|---|
| 2026-12-04 | 33,586 bytes | — (includes the branch README, once) |
| 2026-12-05 | 62,031 bytes | 28,445 bytes |
| 2026-12-06 | 89,448 bytes | 27,417 bytes |

**~27.9 KB/day, ~10.2 MB/year** — against 8.40 MB/day and 3.07 GB/year for the
payload (D-029), about **300× smaller**. So the whole branch history after a
year is a ~10 MB fetch, which is why `scripts/publish_run.sh` fetches it in full
rather than `--depth 1`: a shallow fetch would save nothing measurable and would
make every push a shallow update the server may refuse.

**Tradeoffs / costs.** The honest accounting is that this trades a storage
ceiling for a single point of failure. D-021's runway was a limit on GitHub's
repository size; the binding limit is now one laptop's disk, where 3.07 GB/year
is nothing, and one laptop's survival, where it is everything. **If this machine
dies, the corpus dies with it, and the published hashes become a precise
inventory of data nobody has.** D-029's compaction follow-up therefore becomes
much less urgent and an off-machine copy becomes the real outstanding risk.

Smaller costs: the ops history now lives on a branch rather than in `main`, so
reading it means `git fetch origin data`. And a reviewer cannot reproduce the
warehouse from the public repository alone — they can see every number's
provenance, but not re-derive the numbers. For a project whose claim is "here is
how I know", that is a smaller loss than it first looks, but it is a loss.

**The named follow-up, so this is a plan and not a surprise:** one off-machine
copy of the payload that is not a public branch — the cheapest honest options
being a private repository with a fine-grained token, or a periodic archive to
external storage the maintainer already has. Until that exists, the project
should say plainly in the README that raw lives in one place.

**Revisit if:** the local landing zone passes ~50 GB, the laptop is replaced, or
the corpus becomes something other people want a copy of. If raw is ever
published, the gate is the thing to change, deliberately and in a decision
entry — not the thing to work around.

---

## D-033: The published User-Agent reveals no part of the contact address (2026-12-07, phase 2)

**Reverses one part of D-030.** D-030's rule — the real address goes in the HTTP
header and nowhere else — stands and is the reason this entry exists. What it
got wrong is the *form* of the redacted string, which it set to
`f...@example.com`: first character, then the domain.

**Context:** the publication gate written for D-032 refused this project's own
run report on its first run, with `reports/run_2026-12-06.md: contains 1 email
address(es)`. It was right. `f...@example.com` matches an email regex exactly as
a real address does, because `.` is a legal character in a local part — the same
false positive that bit an earlier leak check of mine, from the same cause.

That forced a question D-030 never asked: what did the surviving character and
domain buy a reader? D-030's test asserted the domain was kept because it "says
what kind of channel it is... and is enough to spot a contact change between
runs". Set against what it costs: it names the mail provider, reveals the first
letter, and is indistinguishable from a leak to every scanner that will ever read
this repository — including our own, which is now a required step before any
publish. "Spot a contact change between runs" is a need nobody has.

**Options considered:**
- **Keep the form and exempt it in the gate.** Con: the gate's whole value is
  that it has no exemptions. The first entry on an allowlist of approved
  email-shaped strings is the end of it as a hard rule.
- **Publish a short hash of the address instead**, e.g. `sha256:3f9a1c`. It keeps
  the comparable-between-runs property with no readable content. Con: solving a
  problem nobody has with cryptography, and a 24-bit prefix invites exactly the
  "is this brute-forceable" argument it is meant to avoid.
- **Publish no address at all.**

**Decision:** the published form is
`blr-jobs-pipeline/0.1 (+<project URL>; contact: withheld, reachable via the
project URL)`. No `@`, no domain, no local part. The HTTP header is untouched and
still carries the real address.

**Why:** a redaction that cannot be told apart from the thing it redacts is not a
redaction. And the project URL is a working contact channel — the repository
takes issues — so a site owner reading a run report is not left without a way to
reach a human, which is the requirement D-016 actually imposes.

**Tradeoffs / costs:** a site owner who sees the real User-Agent in their logs
and then reads a run report here will find two different strings, and nothing
says so at the point of confusion. `reports/run_2026-12-06.md` was updated to
the new form rather than left inconsistent; that file is a derived summary, the
record is the fetch log beside the data, and the edit strictly reduces what is
published. The two earlier reports needed nothing: they were generated while the
contact was still a GitHub profile URL, and they correctly record that.

One residual, named rather than hidden. Writing this entry and then scanning the
repository turned up the old form quoted literally — as the illustrative example
— in the build log and the learning notes that explain why it changed. Those now
use a synthetic domain. It also appears once in **D-030**, in the entry that was
choosing it. This log is append-only and old entries are never rewritten, so that
occurrence stays: one character and a mail provider, inside the reasoning this
entry reverses. Quietly editing it is precisely what the append-only rule exists
to prevent, and the rule is worth more than the character.

**Revisit if:** a site owner ever needs to confirm from published material that a
given header was ours. The answer then is a published fingerprint, not a
published address.

---

## D-034: The scheduled workflow never writes to the default branch (2026-12-07, phase 2)

**Context:** the daily run produces a run report as well as raw data, and
`reports/run_*.md` is already tracked on `main` — the three Phase 1 runs were
committed there by hand. The obvious thing is for CI to keep doing that.

**Options considered:**
- **Commit the report to `main` daily.** The ops history is then visible in the
  repository you land on, and a year of green daily commits is itself evidence
  the pipeline ran. Con: 365 `chore(collect)` commits a year bury the design
  history, and `git log` stops being readable as a record of decisions.
- **Write the report to `main` and the data to `data`.** Con: the worst of both —
  two write targets per run, two failure modes, and the derived artifact
  separated from the fetch log it is derived from.
- **Everything to `data`, nothing to `main`.**

**Decision:** the workflow pushes only to `refs/heads/data`. `main` receives no
automated commits at all. The three Phase 1 reports stay where they are, as
committed examples of the format; every report from Phase 2 onward lives on
`data` beside the fetch logs it summarises.

**Why:** the strongest reason is not tidiness. A workflow that never writes to
the code branch cannot, through a bug of mine or a compromised dependency,
modify the code that runs tomorrow. The report is also *derived* from the fetch
log, so keeping the two together means a reader never has to trust that a summary
on one branch matches records on another.

**Tradeoffs / costs:** be precise about what this does and does not guarantee.
`GITHUB_TOKEN` scopes are repository-wide — `contents: write` permits writing to
any branch, `main` included. The restraint is in the workflow, not in the grant.
A **branch protection rule on `main`** is what would actually enforce it, and it
is worth adding; until then this is a convention, and the entry should not
pretend otherwise.

The visible cost is that the ops history is one `git fetch origin data` away
rather than in front of you, and that the daily-commit graph — which is real
evidence of a pipeline that runs — is on a branch most readers will not open. The
README has to carry that evidence instead, with a link.

**Revisit if:** the ops history turns out to be what people actually want to see,
or branch protection makes a daily commit to `main` safe. A rolling one-file
summary updated in place would be the compromise to try, not 365 separate files.

---

## D-035: The collector's exit code is acted on after the fetch log is published, never before (2026-12-07, phase 2)

**Context:** D-023 gave the collector three exit codes — 0 success, 1 degraded, 2
systemic failure — so that CI can tell them apart. The default way to use them is
to let the step fail, which stops the job. That would discard the fetch log for
the run that just failed.

D-013 and D-022 both turn on this: a posting closes only after consecutive
complete, successful misses, and a fetch that leaves no record cannot be treated
as *unknown*, because close detection never learns it happened. A run that fails
is exactly the run whose log matters most — it is the evidence that prevents an
outage being read later as a mass closure event.

**Options considered:**
- **Let the collector's failure fail the step.** Simple, conventional. Con: the
  job stops, nothing is published, and the day looks like no run rather than a
  failed run.
- **Publish first, then exit non-zero from the collector step.** Con: ordering by
  luck; a step timeout still skips the publish.
- **Record the code, publish, then fail on the record.**

**Decision:** the collect step runs with `continue-on-error`, captures the exit
code into a step output and exits 0. The publish step runs `if: always()`. A
final step reads the recorded code and fails the job on 1 or 2, with the message
D-023's codes imply. An empty code means the step never reported one — in
practice the 25-minute step timeout — and also fails the job.

**Why:** it separates "what happened" from "how the job is reported", and it puts
the irreversible-loss operation (publishing the record) before the
status-reporting one. The timeout is on the step rather than the job for the same
reason: a job-level timeout cancels everything after it, so the log would be lost
precisely when a run hung.

**Tradeoffs / costs:** the collect step always shows green in the Actions UI even
when collection failed, and the red comes from a later step. That is mildly
confusing for anyone reading the step list instead of the summary, and it is the
price of not throwing away the record. `continue-on-error` is also doing real
work only in the timeout case, which makes it look redundant; it is not, and the
workflow says so.

**Revisit if:** the fetch log ever lands somewhere the job cannot lose — object
storage written per company, say. Then the collector can simply fail.

---

## D-036: `dt` is the UTC date everywhere, not the machine's local date (2026-12-07, phase 2)

**Context:** `jobpipe extract --date` documents its default as "today (UTC)", and
the code read `date.today()`, which returns the **local** date. On a GitHub
runner that is UTC and the two agree. On this laptop it is IST, UTC+05:30, and
between 18:30 and 00:00 UTC the local date is already tomorrow — so the same
command would have landed a run under a different partition key depending on
where it ran.

Found while wiring the workflow, not by a failure: the four runs landed so far
all started between 01:39 and 16:42 UTC, where IST and UTC agree on the date, so
nothing is wrong in the data.

**Options considered:**
- **Make the help text match the code** and declare `dt` local. Con: a partition
  key that means a different day depending on the machine is not a key, and the
  whole point of the daily snapshot (D-005) is that consecutive days are
  comparable.
- **Make the code match the help text:** `datetime.now(UTC).date()`.

**Decision:** UTC, explicitly, in the CLI. The workflow also resolves the date
**once**, in its own step, and passes it to both the collector and the publisher,
rather than letting each work it out.

**Why:** the partition key has to mean one thing everywhere, and the code
contradicting its own documented behaviour is the kind of defect that produces a
one-day gap and a duplicate months later, with no error anywhere. Resolving it
once in the workflow closes the other end of the same hole: a run that starts at
00:59 UTC and publishes at 01:01 would otherwise have computed two different
dates.

**Tradeoffs / costs:** running the pipeline by hand late in an Indian evening now
lands the data under the previous UTC date, which will read as surprising at
least once. The alternative is worse. 06:17 IST (D-014) is 00:47 UTC, comfortably
inside the same UTC day, so the scheduled run is unaffected.

**Revisit if:** the project ever reports on an IST calendar, in which case the
conversion belongs in the models, where it can be stated and tested — not in the
partition key.

---

## D-037: Workflow hardening — SHA-pinned actions, no third-party actions, no schedule on forks, inputs via `env` (2026-12-07, phase 2)

**Context:** the collect workflow holds a token that can write to the repository
and a secret carrying a personal email address. Four separate ways in exist,
each with a cheap mitigation, and taking them one at a time is how they get
taken.

**Decisions, with the reason for each:**

- **Actions are pinned to commit SHAs, not tags** (`actions/checkout@fbc6f39…`,
  `actions/setup-python@ece7cb0…`, resolved via `gh api` and recorded in a
  comment beside each). A tag is a mutable pointer in someone else's
  repository; `@v5` today and `@v5` tomorrow need not be the same code, and this
  job holds a write token.
- **No third-party actions at all.** `uv` is installed with
  `pip install uv==0.11.3` rather than `astral-sh/setup-uv`. A pinned package
  from PyPI is a smaller trust surface than a pinned action, and the caching the
  action provides is worth little when `uv sync --frozen` on this lockfile takes
  seconds.
- **The scheduled job runs only in this repository**
  (`if: github.repository == 'Faiz-1606/blr-jobs-pipeline'`). A fork would
  otherwise fetch 37 other people's job boards every morning for nobody's
  benefit — and with no contact secret, so that traffic would be anonymous,
  which is exactly what D-016 refuses.
- **Dispatch inputs reach the shell through `env:`, never through `${{ }}`
  interpolation.** Interpolating an input into a `run:` block is the standard
  Actions injection: the expression is substituted before the shell sees it, so
  `$(…)` in an input becomes a command. Only the maintainer can dispatch this
  workflow today, which is a reason the habit is cheap to keep, not a reason to
  skip it.
- **`permissions` is `contents: read` at the top level**, widened to
  `contents: write` on the one job that pushes. The default is otherwise
  whatever the repository setting is, which is not a decision anyone made here.
- **Tests and lint are a separate workflow** (`ci.yml`) which runs on pull
  requests from anywhere and has no secret and no write permission. The two
  must not be one workflow: a workflow that runs on untrusted input must not be
  the workflow that holds a token.

**Tradeoffs / costs:** SHA pins do not update themselves, so the actions here
will quietly age; Dependabot can raise that as a pull request, and until it is
configured this is a thing to remember. Pinning also makes the YAML harder to
read, which the comments mitigate but do not remove. And installing `uv` by pip
on every run costs a few seconds that a cached action would save.

**Revisit if:** the workflow ever needs a third-party action badly enough to
justify auditing it, or the project gains contributors — at which point
`pull_request_target`, the `ci.yml` separation and branch protection all need
looking at together rather than one at a time.

---

## D-038: `main` is protected against rewriting and deletion, and that is all branch protection can do here (2026-12-07, phase 2)

**Follows D-034**, which said the scheduled workflow writes only to `data` and
was explicit that this is a convention in the workflow rather than something the
token enforces — `contents: write` is repository-wide. This entry is the part
that is enforced, and an honest account of the part that is not.

**Context:** the daily job holds a token that can write to any branch. The
restraint is in the YAML. A bug in a script I wrote, or a compromised dependency
inside a step, could modify the code that runs tomorrow.

**Options considered:**
- **Restrict who may push to `main`** (a push allowlist). This is what would
  actually enforce D-034. It is an **organization-only** feature: on a
  user-owned repository the API requires `restrictions: null`, so it is not
  available. A repository **ruleset** with "restrict updates" plus a bypass for
  the admin role could approximate it. Con: a misconfiguration locks the only
  human out of their own default branch, and it goes beyond what was asked for.
- **Require status checks to pass.** Tempting — `ci` is green and fast. Con: it
  would be actively harmful here. Required checks on a protected branch reject
  **direct pushes**, because checks only run after a push exists, so a direct
  push can never satisfy them. On a repository with no pull-request workflow
  that means no pushes at all.
- **Require pull-request reviews.** Con: a solo repository with no second
  reviewer. It would convert every commit into a self-approved PR, which is
  ceremony that enforces nothing.
- **Block force-pushes and deletion, and nothing else.**

**Decision:** classic branch protection on `main` with
`allow_force_pushes: false`, `allow_deletions: false`, no required reviews, no
required status checks, and `enforce_admins: false`.

**Why:** it blocks the two operations that destroy evidence — rewriting history
and deleting the branch — while leaving an ordinary `git push origin main`
working. `enforce_admins: false` is deliberate rather than lazy: the actor D-034
is worried about is `GITHUB_TOKEN`, which has write permission and is **not** an
admin, so the rule applies to it either way. Exempting the admin keeps a
legitimate history repair possible without first disabling protection — which
matters in a repository whose history has already been rewritten once, for a
good reason (D-031).

**Tradeoffs / costs — the honest ceiling.** This does **not** stop the workflow
from making an ordinary commit to `main`. Nothing available on a personal
repository does, short of a ruleset, and the push-allowlist that would is an
organization feature. So D-034 remains a convention for ordinary writes, and
what is now enforced is narrower than it sounds: `main` cannot be rewritten or
deleted by the scheduler, by a dependency, or by me.

`data` is deliberately **not** protected by this entry — it was not what was
asked for — and that is the weaker half, because `data` is the branch whose
entire value is being a record. `scripts/publish_run.sh` already refuses to
force-push and rebuilds on a new tip instead; that is a property of the script,
not of the branch.

**Revisit if:** the project moves to an organization (then use a push
allowlist), gains a contributor (then pull requests and required checks start
earning their cost), or `data` grows valuable enough that its immutability
should be enforced by the server rather than by a shell script.

---

## D-039: `data` is protected too — and a correction to D-038, because the admin exemption does not do what I said it does (2026-12-07, phase 2)

**Extends D-038 to the `data` branch, and corrects its tradeoffs section.**

**Context:** D-038 protected `main` and said in as many words that `data` was
"the weaker half, because `data` is the branch whose entire value is being a
record", with its immutability a property of `scripts/publish_run.sh` rather than
of the branch. A script can be edited; a protected ref cannot be bypassed by
one.

**Decision:** `data` now carries the same protection as `main` —
`allow_force_pushes: false`, `allow_deletions: false`, no required reviews, no
required status checks.

**Why the daily job is unaffected, measured rather than assumed.** The risk of
protecting the branch the scheduler writes to is that it stops the scheduler. So
this was tested on a throwaway branch created at `data`'s tip and protected with
the identical payload, then deleted:

| operation | result |
|---|---|
| fast-forward push of a new commit (what the daily job does) | **accepted** |
| force-push to an earlier commit | **refused** — `GH006: Protected branch update failed. Cannot force-push to this branch` / `protected branch hook declined` |

So the publish path works and the rewrite path does not. Worth noting that the
failure mode was never silent anyway: `publish_run.sh` retries three times and
exits 1, which fails the publish step and turns the run red.

**Correction to D-038.** That entry justified `enforce_admins: false` on the
grounds that it "keeps a legitimate history repair possible without first
disabling protection — which matters in a repository whose history has already
been rewritten once". **That is wrong, and the probe above is what showed it.**
The force-push was refused for the repository *administrator*, with
`enforce_admins` set to false. `enforce_admins` governs the *require* rules —
reviews, status checks, linear history, conversation resolution — not the
force-push and deletion toggles, which are absolute unless explicitly allowed.

Two consequences, both worth stating plainly:

1. **There is no admin escape hatch.** Repairing history on either branch, or
   deleting a branch, now requires removing the protection first. That is one
   deliberate API call or UI toggle, not a wall — but it is a step, and D-038
   claimed it was not needed.
2. **`enforce_admins: false` is inert in this configuration.** With no required
   reviews and no required status checks, there is nothing for it to exempt
   anyone from. I reasoned carefully about a setting that turns out to govern
   nothing here. Left as it is rather than flipped, because flipping it would
   also change nothing and the reasoning for the flip would be no better.

**Tradeoffs / costs.** The scenario this makes slower is the one that matters
most: if the publication gate ever fails and payload reaches the public `data`
branch, the remedy is to rewrite or delete it, and that now needs protection
removed first. On reflection that is an argument *for* the setting rather than
against it — the one operation that destroys a public record should not be
available by accident or in haste, and an incident response that begins with
"turn off the protection" is one where you have had to state what you are about
to do.

What remains a convention rather than an enforced rule, exactly as in D-038: an
ordinary fast-forward commit to `main` by the workflow. Nothing available on a
personal repository prevents that.

**Revisit if:** an incident actually requires rewriting `data` and the extra step
proves to be in the way; or the project moves to an organization, where a push
allowlist would make D-034 enforced rather than conventional.

---

## D-040: Collection is stopped rather than run lossily — a missing day is honest, a payload-less day is corrupt (2026-12-07, phase 2)

**Context:** the first automated run succeeded and discarded what it collected.
The runner landed 8.44 MB of raw payload, published 48 KB of provenance
describing it, and was destroyed. D-032 says the payload "stays in the local
landing zone", which is false the moment the collector is not the machine that
keeps anything. The publication rule and the automation were designed in the same
phase and never checked against each other — the same failure as D-021 against
D-018, one phase later, with the lesson already written down.

The schedule would have manufactured one such day every morning at 06:17 IST.

**Why a payload-less day is not merely a gap.** Under D-004 the loader parses raw
into postings. With no payload there are no postings for that date, while the
fetch log records `success` for all 37 boards. A loader that trusts the fetch log
— which is exactly what D-013 instructs it to do — reads 5,885 postings as having
vanished overnight. That is a fabricated mass-closure event, the precise failure
D-013 exists to prevent, and it would be indistinguishable in the warehouse from
a real one.

**Options considered:**
- **Leave the schedule on and special-case it in Phase 4** as a third state,
  "fetch succeeded, payload unavailable". Con: it makes the loader carry a
  permanent branch for a condition that is a bug, not a fact about the world, and
  every such day is 8.4 MB of postings that can never be recovered — no titles,
  no skills, no days-open. The dataset would be mostly holes wearing a success
  status.
- **Leave it on and accept provenance-only history.** Con: it publishes sha256
  values for bytes nobody has, which inverts the one property D-032 was pleased
  about.
- **Stop the schedule until the payload has an off-machine home.**

**Decision:** the `schedule:` trigger in `.github/workflows/collect.yml` is
commented out, with the reason inline at the only place that can switch it back
on. `workflow_dispatch` is kept, so the workflow stays runnable by hand to test
whatever fixes this. The whole workflow is *not* disabled via the API, because
that would also block manual dispatch.

**Why:** D-014 already accepted that best-effort scheduling means some days may
not run, that missed days are unrecoverable by nature, and that gaps are
"directly visible as gaps in the data, which is why the run report tracks
coverage". A gap is a known unknown and the pipeline is built to represent it. A
day that claims 37 successful fetches and has no postings behind them is a wrong
answer wearing the costume of a right one. The project's governing principle,
from D-013 onward, is that unknown beats wrong.

Stopping also keeps the cost of the mistake at one day instead of letting it
accrue while the real fix is decided.

**Tradeoffs / costs:** collection has stopped. Every day this stays off is a day
of market data that nobody can recover later, which is a real loss for a dataset
whose only value is being longitudinal — and the project's first commitment
(D-008) was that collection starts before the warehouse exists, i.e. that
collecting *today* matters more than anything downstream. That argument is now
pulling the other way and it is the strongest case against this entry.

Running `jobpipe extract` by hand still collects a full day to the local landing
zone, so the gap is a choice about automation, not about whether data can be
gathered at all. 2026-12-07's payload is recoverable that way today; it lands
under a second `run_id` for the same date, which is what D-003 is for.

**Revisit if** — and this is the whole point — the payload gets an off-machine
home. D-032's named follow-up is no longer a follow-up: it is the thing that
decides whether this automation is worth running. The candidates are a private
mirror repository written by CI with a fine-grained token, or collection staying
local with CI reduced to a health check.
