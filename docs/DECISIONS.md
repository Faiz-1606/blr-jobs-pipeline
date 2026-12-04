# Decision log

Append-only. Entries are never rewritten. If a decision changes, a new entry is
added that says which entry it supersedes.

Format per entry: context, options, decision, why, tradeoffs, revisit-if.

---

## D-001: DuckDB as the warehouse, not Postgres (2026-12-04, phase 0, decided by: Claude)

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

## D-002: Raw is the immutable source of truth; the warehouse is disposable (2026-12-04, phase 0, decided by: Faiz, via brief)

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

## D-003: Raw layout partitioned by source / company / date / run (2026-12-04, phase 0, decided by: Faiz, via brief)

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

## D-004: v1 rebuilds the warehouse from all raw data on every run (2026-12-04, phase 0, decided by: Faiz, via brief)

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

## D-005: History comes from daily raw snapshots, not dbt snapshots (2026-12-04, phase 0, decided by: Faiz, via brief)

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

## D-006: Python 3.12 with uv and a committed lockfile (2026-12-04, phase 0, decided by: Claude)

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

## D-007: Optional dependencies split into `scrape` and `transform` extras (2026-12-04, phase 0, decided by: Claude)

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

## D-008: Collection starts before the warehouse exists (2026-12-04, phase 0, decided by: Faiz, via brief)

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

## D-009: One shared `PoliteClient`; politeness is enforced in exactly one place (2026-12-04, phase 1, decided by: Claude)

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

## D-010: Rate limits — 1 req/s per host, 1 concurrent per host, 20 s timeout, 4 retries, full jitter (2026-12-04, phase 1, decided by: Faiz, via brief)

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

## D-011: Synchronous HTTP client, not async (2026-12-04, phase 1, decided by: Claude)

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

## D-012: Nothing is filtered at extraction time (2026-12-04, phase 1, decided by: Faiz, via brief)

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

## D-013: A posting closes only after two consecutive complete, successful misses (2026-12-04, phase 0, decided by: Faiz, via brief)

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

## D-014: GitHub Actions now, Airflow later (never, probably) (2026-12-04, phase 0, decided by: Faiz, via brief)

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

## D-015: Each company's ATS is discovered by probing, not from memory (2026-12-04, phase 0, decided by: Claude)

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

## D-016: The User-Agent must carry a real contact channel, and the pipeline refuses to run without one (2026-12-04, phase 0, decided by: Claude)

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

## D-019: A company earns a place on the list by evidence, not by reputation (2026-12-04, phase 0, decided by: Claude)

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

## D-020: Swiggy, Zerodha and PhonePe are the Playwright targets; Zepto is dropped (2026-12-04, phase 0, decided by: Claude)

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
