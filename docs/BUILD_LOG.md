# Build log

Chronological, terse. Commands actually run, errors actually hit.

---

## 2026-12-04 — Phase 0: setup and discovery

### Environment detected

```powershell
(Get-CimInstance Win32_OperatingSystem).Caption   # Microsoft Windows 11 Home
python --version                                  # Python 3.12.4
py -0p                                            # also uv-managed 3.12.13, Anaconda 3.9
git --version                                     # git version 2.45.2.windows.1
docker --version                                  # Docker version 29.9.3, build 5457199
uv --version                                      # uv 0.11.3
```

Windows 11, PowerShell. Docker present but unused (D-001: DuckDB needs no server).

**Repo root is `C:\Users\faizz\Documents\New folder (5)`** — the folder connected
to this session. The path contains a space and parentheses. Flagged as a risk for
dbt/Playwright/shell tooling; watching for it. Nothing has broken so far
(`uv sync`, `httpx`, `duckdb` import all fine). If dbt trips on it, the fix is to
move the repo to a path without parentheses — noted at Checkpoint 1.

### Scaffolding

```powershell
git init -q; git symbolic-ref HEAD refs/heads/main
# dirs: jobpipe/{extractors,extractors/careers,schemas,load}
#       dbt/{seeds,models/{staging,intermediate,marts},macros,tests}
#       tests/fixtures scripts docs/sources analyses eval reports .github/workflows
uv sync --all-extras --group dev
```

`uv sync` resolved cleanly on 3.12 including the full dbt tree — no conflict, which
was the main thing I wanted to find out early (D-007 exists partly so that a dbt
conflict could not block the extractor; good to know it isn't needed yet).

Resolved: dbt-core 1.12.8, dbt-duckdb 1.11.1, dbt-adapters 1.25.0, duckdb 1.5.6,
httpx 0.28.1, pydantic 2.14.4, typer 0.16.1, selectolax 0.3.34, playwright 1.65.3,
pytest 8.4.2, pytest-httpx 0.35.0, ruff 0.14.14. Venv Python is 3.12.13.

Playwright **browser binaries not yet installed** — deferred to Phase 3
(`uv run playwright install chromium`).

### Error: PowerShell here-string mangled `python -c`

Tried to run an inline reachability check via `uv run python -c @'...'@`. PowerShell
stripped the double quotes inside the here-string, so Python saw
`print(UA:, s.user_agent)` → `SyntaxError`. Fix: write throwaway scripts to a file
and run the file. Not worth fighting PowerShell quoting for one-liners.

### API reachability confirmed

```powershell
uv run python <scratch>/reach_check.py
```

| probe | status | bytes | ms |
|---|---|---|---|
| `boards-api.greenhouse.io/v1/boards/databricks/jobs` | 200 | 738,876 | 297 |
| `api.lever.co/v0/postings/leverdemo?mode=json` | 200 | 83,430 | 1,782 |
| `api.ashbyhq.com/posting-api/job-board/ashby` | 200 | 2,903,764 | 1,202 |
| `boards-api.greenhouse.io/v1/boards/definitelynotarealboard9/jobs` | 404 | 38 | 250 |

All three APIs reachable from this machine with no auth. The 404 body is
`{"status":404,"error":"Job not found"}` — a clean, fast negative, which is what
makes slug probing (D-015) cheap. Confirms 404 is **not** in `RETRY_STATUSES`, so a
wrong guess costs exactly one request.

The 738 KB Greenhouse response is *without* `content=true` and is what set the 20 s
timeout reasoning in D-010.

### ATS discovery probe

```powershell
uv run python scripts/discover_ats.py --out docs/sources/_discovery.json
```

86 candidate companies, ~120 slugs, 3 APIs each. Grouped by host so the per-host
throttle (1 req/s) is what paces it. Results below.

**Round 1:** 366 probes, 41 live boards.

**Round 2:** added ~50 more candidates — alternative slugs for round-1 misses plus
data-platform companies round 1 hadn't listed. Added `--skip-probed` so the 366
already-answered `(ats, token)` pairs were not asked again (a 200 or a 404 is
final; a 5xx/timeout is not, so those stay re-probeable). 237 new probes, 10 new
hits. Total: **603 probes, 51 live boards**.

New in round 2 that mattered: `greenhouse/sigmoid` (44 postings, 38 Bangalore — a
Bangalore data-engineering firm), `lever/hevodata` (42/40), `greenhouse/rubrik`
(228/31), `greenhouse/harnessinc` (68/12 — token is `harnessinc`, not `harness`).

### Error: `ModuleNotFoundError: No module named 'jobpipe'` in pytest

`uv sync` ran while `jobpipe/` existed as a directory but had no `__init__.py`, so
hatchling built the wheel without the package. Fix:

```powershell
uv sync --all-extras --group dev --reinstall-package blr-jobs-pipeline
```

Then 19/19 tests passed. Lesson: create the package `__init__.py` before the first
`uv sync`, or reinstall after.

### Surprise: five live boards were the wrong companies

All five return HTTP 200 with real postings, so nothing about the response says
"wrong company". Caught only by printing three sample titles per hit:

| token | what it actually is |
|---|---|
| `greenhouse/slice` | 18× "Customer Experience Representative", no India. Not the fintech. |
| `lever/eternal` | "Performance Technician — Open Interest — NYC". A US motorsport shop. |
| `greenhouse/porter` | "Event Coordinator", "Experience Design Manager". Not the logistics company. |
| `lever/porter` | "Certified Medical Coder — Risk Adjustment". A US healthcare company. |
| `lever/hevo` | 1 posting, "VP of Power Electronics Role". Real one is `hevodata`. |

Also wrong in my priors, caught by the data: Druva and SingleStore have **Pune**
engineering, not Bangalore (0 Bangalore postings each). Both excluded.

### robots.txt check

```powershell
uv run python scripts/check_robots.py --out docs/sources/_robots.json
```

15/15 candidate careers paths allowed. `careers.zerodha.com` has **no robots.txt at
all** (404 → nothing disallowed). `razorpay.com` specifies `crawl-delay: 1`, which
our 1 req/s already satisfies. Verdicts and the matched rule lines are saved in
`docs/sources/_robots.json` as dated evidence.

### Careers-page static probe

```powershell
uv run python scripts/probe_careers_pages.py --out docs/sources/_careers_probe.json
```

| candidate | status | bytes | roles in static HTML |
|---|---|---|---|
| phonepe | 200 | 226,778 | 0 |
| swiggy | 200 | **865** | 0 (React root) |
| zerodha | 200 | **974** | 0 (React root) |
| zepto | **202** | **0** | — |
| browserstack | 200 | 231,540 | 1 |
| postman | 200 | 276,813 | 0 |
| juspay | 200 | 207,914 | 0 |

**Zepto returned HTTP 202 with a zero-byte body** — a bot challenge or queue, i.e.
the server declining an automated client even though robots.txt allowed the path.
Dropped (D-020). Picked Swiggy + Zerodha (true SPA shells) and PhonePe (static
shell, postings via XHR) as three genuinely different scraping problems.

### Payload measurement

```powershell
uv run python scripts/measure_payloads.py --out docs/sources/_payload_sizes.json
```

| source | board | postings | raw | gzip | gz/posting | ratio |
|---|---|---|---|---|---|---|
| greenhouse | databricks | 858 | 9,413,603 | 895,260 | 1,043 B | 10.5× |
| greenhouse | groww | 9 | 64,852 | 10,501 | 1,167 B | 6.2× |
| lever | meesho | 60 | 984,751 | 112,241 | 1,871 B | 8.8× |
| lever | cred | 11 | 79,298 | 11,965 | 1,088 B | 6.6× |
| ashby | snowflake | 396 | 5,148,532 | 723,336 | 1,827 B | 7.1× |
| ashby | sarvam | 47 | 480,524 | 70,394 | 1,498 B | 6.8× |

Job-posting JSON compresses 6–10×. This is the input to the storage decision.

### Company seed built

```powershell
uv run python scripts/build_companies_seed.py
```

**40 companies**: 24 Greenhouse, 4 Lever, 9 Ashby, 3 careers pages.
**5,916 postings** at verification, **613** Bangalore-matching.
Estimated raw volume: **7.1 MB/day gzipped → 2.59 GB/year**.

The script refuses to write the seed if any included `(ats, board_token)` is not a
live 200 in `_discovery.json`, so the seed cannot drift from verified reality.

`ruff check` clean, `ruff format` applied, 19/19 pytest green.

---

## 2026-12-04 / 12-05 — Phase 1: API extraction and raw landing

### What was built

| module | job |
|---|---|
| `jobpipe/http.py` | the only place that makes an HTTP request: throttle, retry, backoff, User-Agent |
| `jobpipe/storage.py` | hive-partitioned gzipped raw landing + manifests |
| `jobpipe/ops.py` | one fetch-run record per board per day, landed next to the data |
| `jobpipe/schemas/*.py` | pydantic models per source, `extra="allow"` so drift is logged not fatal |
| `jobpipe/extractors/*.py` | per-source pagination and completeness, shared `classify()` |
| `jobpipe/cli.py` | `jobpipe extract`, three exit codes, writes `reports/run_<date>.md` |
| `jobpipe/text.py` | HTML to plain text, punctuation folding, PII redaction |

Scripts added: `capture_fixtures.py`, `scan_pii.py`, `measure_punctuation.py`.

**150 tests** across six files — cli 10, extractors 22, http 19, schemas 28,
storage 11, text 60. `ruff check .` clean. No test touches the network.

### Three real runs

```powershell
uv run jobpipe extract --date 2026-12-04
uv run jobpipe extract --date 2026-12-05
```

| run_id | boards | result | valid postings | invalid |
|---|---|---|---|---|
| `20261204T160511Z-ac0069` | 1 | **aborted** — crashed after the first board's summary line | 11 | 0 |
| `20261204T160527Z-6adee5` | 37 | 29 success, 8 partial | 4,594 | 1,324 |
| `20261205T013952Z-af2f93` | 37 | **37 success**, exit 0 | 5,895 | 0 |

The two 2026-12-04 runs sit side by side under the same `dt=` partition as
separate `run_id=` directories — the sibling-run behaviour `test_storage.py`
asserts, demonstrated by accident rather than by design.

**On disk:** 75 page files, 75 manifests, 75 fetch logs, **16,825,969 bytes**
(16.0 MiB) of gzipped raw — 8,424,686 bytes on 2026-12-04 and 8,401,283 on
2026-12-05, remarkably stable day to day.

Against the Phase 0 estimate of 7.1 MB/day that is **+18.3%**, which annualises
to **3.07 GB/year rather than 2.59 GB**. D-021's storage choice is unaffected,
but its runway is not: the data branch reaches GitHub's ~1 GB recommended
ceiling in ~119 days, about four months, not five. Recorded as D-029 rather than
edited into D-021, which is already committed.

**Schema drift:** seven unknown Greenhouse fields on both days, identically —
`ai_disclaimer`, `include_ai_disclaimer`, `ai_opt_out_request_url`,
`application_deadline`, `data_compliance`, `education`, `employment`. Logged, not
fatal, exactly as intended.

**Slowest boards:** day one `lever/hevodata` 20,703 ms and `lever/meesho`
20,005 ms; day two `lever/cred` 11,193 ms, a board of 12 KB. That contradiction
is what produced D-026.

### Error: `metadata: null` rejected every posting on eight boards

The headline failure of the phase. Greenhouse sends `"metadata": null` — not
`[]` — on boards defining no custom fields. The schema was written against
Groww's board, which populates it, so it declared `list[dict]`.

| board | postings rejected |
|---|---|
| stripe | 756 |
| alphasense | 163 |
| grafana | 137 |
| figma | 136 |
| harness | 68 |
| starburst | 35 |
| yugabyte | 19 |
| observeai | 10 |

All eight were recorded `partial`, never `success`, so nothing closed and no
mass-closure signal was generated (D-013 holding up under a real fault). Fixed
with `jobpipe/schemas/_coerce.py`.

**The fix was verified without refetching anything.** Re-parsing the already
landed gzip files recovered all 1,324 postings — which is D-002's whole claim,
tested against a real failure rather than asserted. The fetch log still records
those boards as `partial` for 2026-12-04, because the log states what happened at
fetch time and is immutable; the loader recomputes parse facts (D-025). The raw
pages hold **11,813** postings while the fetch log counted **10,489** valid ones,
and the 1,324-posting gap is exactly what the loader will recover.

### Error: the fix regressed typed sub-models

First attempt aliased the whole annotation to a bare `list`, which tolerated the
null but turned `offices[0]` from a model back into a dict. Caught by an existing
test asserting `offices[0].location` is a string. Corrected to apply the
validator to each field's own list type.

### Error: `AttributeError: 'FetchRun' object has no attribute 'n_invalid'`

The field is `n_invalid_postings`. This crashed a real run **after** the fetch
work was done, and every unit test passed, because nothing exercised the CLI.
Wrote `tests/test_cli.py` (10 tests) specifically to close that gap. Two of its
first expectations were themselves wrong: a lone `partial` company means zero
successes, so the exit code is systemic not degraded; and one test burned 13 s on
real retry backoff until it was switched to a 404, which is not retryable.

### Error: `classify()` read the last page's status as the board's status

`test_lever_second_page_failure_is_partial` failed and was right to. A board
whose page 1 landed 100 postings and whose page 2 returned 503 was classified
`failed`, discarding the fact that real data had landed. Fixed by asking "did
anything land?" first and never consulting `http_status` alone.

### Error: Typer collapsed the single command into the root

`jobpipe extract` gave "Got unexpected extra argument (extract)". A Typer app
with exactly one command promotes it to the root. Fixed with an explicit
`@app.callback()`.

### Error: `datetime.fromtimestamp` overflowed on Windows

A test asserting Lever's `createdAt` is epoch **milliseconds** raised `OSError`
rather than returning an absurd year. Changed to assert the magnitude directly.

### PII scan: 757 reported phone numbers, all of them artefacts

```powershell
uv run python scripts/scan_pii.py --out docs/sources/pii_scan.md
```

The first version scanned raw HTML with a `\b`-anchored pattern. `\b` does not
break between digits, so it matched 10-digit runs inside longer numbers: Gmail
tracking stamps (`ust=1611062400000`), Confluence `data-local-id` attributes, a
Databricks `sdash/<id>` path. Two causes, both fixed: strip HTML first, and anchor
on non-digit boundaries.

Then testing showed the pattern **missed** the most common Indian format —
`98765 43210`, `98765-43210`, `+91-98765-43210`, the 5+5 grouping — while also
false-positiving on `0.9876543210`. Rewritten as a three-branch alternation.

Final, over all 11,813 landed postings: **2,918 postings contain an email, 0
contain a phone number.** 10 distinct local parts in the whole corpus; 3,039
role-address occurrences (`hr@`, `recruiting@`, `privacy@`) against 2 of personal
shape; 0 "contact &lt;Name&gt;" constructions. The honest finding is that public ATS
boards carry corporate boilerplate, not recruiters' personal details — stated
plainly in `docs/sources/pii_scan.md` rather than implying the pipeline protects
individuals it never encountered.

### Error: a comment claimed a normalisation that was not happening

`_collapse` ran NFKC and the comment said it folded en dashes, curly apostrophes
and the multiplication sign. It does none of those — they have no compatibility
decomposition. A test written to assert the claim is what exposed it.

```powershell
uv run python scripts/measure_punctuation.py --out reports/punctuation.md
```

**64 distinct punctuation/symbol/space characters, 180,801 occurrences. Of the 30
occurring 50+ times, NFKC folds 9 and leaves 21 untouched** — and the 21 include
the two most common non-ASCII characters in the corpus, U+2019 (84,922) and
U+2014 (29,887). Fixed with an explicit fold table (D-027). The sharpest detail:
U+2011 is the one dash NFKC decomposes, and it decomposes to U+2010, which is
still not ASCII.

### Error: the measurement measured our own output

First version of `measure_punctuation.py` called `html_to_text` normally, so it
reported 38 characters instead of 64 — it was counting what survived the fold it
existed to justify, and would have shrunk every time the table grew. It also
inflated U+2010 to 1,002 by counting U+2011 occurrences NFKC had already folded
into it, and hid U+00A0 (33,275) entirely. Fixed with `normalise=False`, a
keyword-only flag nothing in the pipeline passes. The provisional figures had
already been written into D-027 and were corrected there with a provenance note.

### Surprise: 112 postings are not in English

Measuring punctuation turned up 1,450 distinct CJK and kana characters. 112
postings across six boards are Tokyo-located, mostly Japanese: rubrik 38,
datadog 34, snowflake 22, mongodb 8, clickhouse 6, databricks 4. Greenhouse's
`language` field reads `en` on 54 of them, `ja` on 30 and `null` on 28, so it
describes the board rather than the text; Ashby postings carry no language field
at all (verified across every landed Ashby posting). Landed unchanged and
excluded by the Bangalore location filter, not by language detection (D-028).

---

## 2026-12-06 — Checkpoint 1 answers, and a timeout that was never in force

### Contact address set

Checkpoint 1 answered: the User-Agent carries my own email. That unblocks
collection — `load_settings()` raises without it (D-016), and there was no `.env`
in the repo at all, which is why the two earlier runs advertised a GitHub profile
URL as the contact instead.

Wiring it up surfaced that the same string was being written into two places
that get published: `reports/run_<date>.md` is committed, and a public
repository's Actions logs are world-readable. Split into
`Settings.user_agent` (real, header only, one call site) and
`Settings.user_agent_redacted` (`f...@example.com`, used by the report and by
stdout). Reasoning in D-030; the short version is that this project already
argues in `pii_scan.md` that republishing an address in bulk is how a mailbox
ends up on spam lists, and that argument has to apply to its own address too.

The value lives only in `.env`, which is gitignored, and in a repository secret
for CI. It is never written by any script in this repo — nothing here should be
able to put a personal address into a tracked file.

### Bug: D-024's 30 s read timeout was never actually applied

Found while writing `tests/test_config.py`. `load_settings()` built its
`Politeness` like this:

```python
timeout_seconds=_env_float("JOBPIPE_TIMEOUT_SECONDS", 20.0),
```

D-024 raised the read timeout from 20 s to 30 s and the `Politeness` dataclass
default was updated to `30.0`. This call site was not. An explicit default passed
to `_env_float` beats the dataclass default whenever the environment variable is
unset — and there was no `.env`, so **both the 2026-12-04 and 2026-12-05 runs ran
at 20 s**, the exact value D-024 had already rejected, while the code, the
dataclass and the decision log all said 30 s.

Nothing failed because of it. `httpx.Timeout` is per-operation rather than total,
so the 20,703 ms Hevo fetch and the 20,005 ms Meesho fetch both completed — no
single read exceeded the limit. But the margin D-024 was buying did not exist,
and nothing would have revealed that until a run started failing.

Two causes, both worth naming:

1. **A default expressed in two places.** Fixed by reading them from one
   `Politeness()` instance rather than retyping literals, so the two cannot
   diverge again. `JOBPIPE_CONNECT_TIMEOUT_SECONDS` is now readable from the
   environment too, which it never was, and is documented in `.env.example`.
2. **No test asserted the loaded configuration matched the recorded decision.**
   Tests covered `Politeness` and they covered `PoliteClient`; nothing covered
   the wiring between them. This is the same shape as the Phase 1 CLI crash —
   the parts were tested and the assembly was not.

`test_load_settings_does_not_override_the_recorded_defaults` now asserts
`load_settings().politeness == Politeness()`. It was verified by reintroducing
the bug and watching it fail, which also exposed a weakness in the first draft:
the test read the developer's local `.env`, and `.env.example` happens to set
`JOBPIPE_TIMEOUT_SECONDS=30`, so it would have passed for the wrong reason. It
now stubs out `load_dotenv`. A test that depends on an untracked local file is
not a test.

12 config tests added; **162 passing**, ruff clean.

### Run 4: 2026-12-06, the first clean full run

```powershell
uv run jobpipe extract --date 2026-12-06
```

**37 success, 0 partial, 0 failed. 5,897 postings, 8.45 MB, 0 invalid, exit 0.**
Also the first run at the 30 s read timeout that D-024 specified and the bug
above had been quietly withholding.

All eight boards that were `partial` on 2026-12-04 came back clean: stripe 750,
alphasense 165, grafana 137, figma 132, harness 68, starburst 34, yugabyte 19,
observeai 10. The `metadata: null` fix holds against live data on every board
that triggered it, not just the one captured as a fixture.

No board needed a retry — `max(attempts) == 1` across all 37. Slowest fetch
anywhere was `greenhouse/databricks` at 2,738 ms, nowhere near the limit.

Schema drift unchanged: the same seven unknown Greenhouse fields. (The console
line shows four per board; the seventh-distinct set only appears once the fetch
log is aggregated across boards, since `education`, `employment` and
`include_ai_disclaimer` are not on every board.)

**Third data point on Lever latency, and D-026 holds:**

| board | stored bytes | 12-04 | 12-05 | 12-06 |
|---|---|---|---|---|
| cred | 11,965 | 1,133 ms | **11,193 ms** | 978 ms |
| mindtickle | 43,281 | 297 ms | 463 ms | 804 ms |
| hevodata | 81,006 | **20,703 ms** | 1,442 ms | 1,587 ms |
| meesho | 112,241 | **20,005 ms** | 796 ms | 807 ms |

Every Lever board returned in under 1.6 s. Across three days each board has been
both fast and slow, and the ordering by size has never repeated — which is the
third independent confirmation that Lever's latency is variable per request and
not a function of payload size. The original single-run inference (D-024's
reasoning, corrected in D-026) would have predicted hevodata and meesho slow
every day. They were slow once each.

**Volume:** 8.42 / 8.40 / 8.45 MB on the three days, mean 8.42 MB/day. D-029's
revised figure of 8.40 MB/day is confirmed to within 0.6%, well inside its own
10% revisit trigger, so nothing changes.

**D-030 verified against the artifact, not just asserted.** The committed
`reports/run_2026-12-06.md` contains neither the full address nor any part of its
12-character local part — one character is revealed. A first attempt at checking
this reported a leak, which was a false positive in the *check*: `f...@example.com`
matches an email regex, because `.` is a legal local-part character. Worth
knowing rather than papering over, since it means an address harvester scanning
the repo will match the redacted form and extract a mailbox that does not exist.

## 2026-12-07 — Phase 2: the daily workflow, stopped at Checkpoint 2

Nothing has been pushed and no remote exists. The brief gates this phase: show
the workflow and exactly what gets committed before pushing anything or adding
secrets. Everything below is built and tested locally.

### What was built

| file | what it is |
|---|---|
| `.github/workflows/collect.yml` | the daily run: 00:47 UTC (06:17 IST), nine steps |
| `.github/workflows/ci.yml` | lint + tests on push and pull request; no secrets, no write token |
| `scripts/publish_run.sh` | builds and pushes one provenance commit to the `data` branch |
| `scripts/check_publishable.py` | the allowlist gate that stands in front of it |
| `tests/test_publish_gate.py` | 20 tests for the gate |

### The two decisions that were safe apart and unsafe together

D-021 (2026-12-04) put the full raw tree on the `data` branch. D-018 — repository
visibility — was still open then; it was answered on 2026-12-06 as **public**.
Neither entry mentions the other, and nothing executed either of them until
today.

`docs/sources/pii_scan.md` had already measured the corpus: 3,179 email
occurrences, 10 distinct local parts, 2 of them shaped like a person's name. The
same page says, in as many words, "the landing zone is not published" — and gives
bulk republication of role addresses as the reason redaction exists at all.
Executing D-021 on a public repository would have falsified the first and done
the second, irreversibly.

Recorded as D-032: the branch carries manifests, fetch logs and run reports; the
payload stays local. The payoff worth naming is that the published manifests
carry the sha256 of the exact bytes each board returned, so a corpus nobody can
see is still checkable by anyone. The cost worth naming is that the corpus now
lives in exactly one place.

Measured, by publishing all three Phase 1 runs into a local bare repository one
day at a time:

```
after 2026-12-04: 33,586 bytes   (includes the branch README, once)
after 2026-12-05: 62,031 bytes   (+28,445)
after 2026-12-06: 89,448 bytes   (+27,417)
```

~27.9 KB/day, ~10.2 MB/year, against 8.40 MB/day and 3.07 GB/year for the
payload (D-029) — about 300× smaller. That removes the 1 GB ceiling D-029 put
four months out, and removes the reason to fetch the branch shallowly.

### The gate's first run refused this project's own run report

```
--- staged for dt=2026-12-06
REFUSING TO PUBLISH:
  - reports/run_2026-12-06.md: contains 1 email address(es)
```

Correct. The redacted User-Agent read `f...@example.com`, and `.` is legal in a
local part, so an email regex matches it exactly as it matches a real address.
This is the second time that same false positive has appeared in this project —
it caught my own leak check during the Checkpoint 1 audit, and I noted it then
without drawing the conclusion.

The conclusion, now D-033: a redaction indistinguishable from the thing it
redacts is not a redaction, and the one character plus domain bought a reader
nothing. The published form is now `contact: withheld, reachable via the project
URL`. Fixing the form rather than exempting the string is what keeps the gate a
hard rule — the first entry on an allowlist of approved email-shaped strings
would be the end of it.

`tests/test_config.py` had a test asserting the domain *was* kept, with its
reasoning in the docstring. It now asserts the opposite, and says why it
reversed.

### Bug: `dt` was the local date, while the help text said UTC

`jobpipe extract --date` documents its default as "today (UTC)". The code read
`date.today()`, which is local. On a runner that is UTC; on this laptop it is
IST, so between 18:30 and 00:00 UTC the two disagree and the same command would
land a run under a different partition key depending on where it ran.

No data is affected — the four landed runs started between 01:39 and 16:42 UTC,
where IST and UTC agree on the date. Fixed to `datetime.now(UTC).date()`, and
the workflow now resolves the date once and passes it to both the collector and
the publisher, which closes the other end of the same hole. D-036.

### Error: `git add` resolved its pathspec against the wrong directory

The publish script assembles its commit with plumbing against a temporary index
so the working tree is never touched:

```bash
export GIT_INDEX_FILE="$TMPIDX"
git read-tree "$base"
git --git-dir="$GITDIR" --work-tree="$STAGE" add --ignore-removal .
git write-tree ; git commit-tree ...
```

The `add` line was written with the shell still in the repository root. A
relative pathspec is resolved against the current directory, not against
`--work-tree`, so `.` meant the repository — which is both wrong and, with 26 MB
of raw data sitting in it, wrong in the expensive direction. The dry-run path
never reaches that line, so it passed. Fixed by running it from inside the
staging tree.

`--ignore-removal` is deliberate: it adds and updates but never records a
deletion, so a bug that stages one day cannot delete the previous ones.

### Tested against a local bare repository

No remote exists, so the whole push cycle was exercised against
`git init --bare` on local disk:

| test | result |
|---|---|
| bootstrap into an empty remote (no parent) | branch created, 79 files |
| append 12-05, then 12-06 | parents chained, tip holds all three days |
| re-publish 12-06 | "nothing new: the branch tip already has this content" |
| unreachable remote | 3 attempts, 24 s, exit 1, working tree intact |
| author / committer | `drAkEn-69 <…noreply…>` / `github-actions[bot]` |

The working tree and the 336 local raw files were untouched throughout.

### The gate was mutation-tested, because a gate that cannot fail is decoration

Two deliberate breakages, to check the tests bite:

- `PAYLOAD = ()` → `test_a_gzipped_page_is_refused` fails. Worth noting what the
  failure said: the file was *still* refused, by the allowlist, just with a
  different reason. Two independent rules catch a payload file.
- the local-part check disabled → `test_the_local_part_alone_is_refused` fails.

One of the gate's tests asserts that a refusal message never contains the
address it found, because a refusal message is itself published into a public CI
log.

### What is not verified, and cannot be before the first push

- that GitHub accepts the plumbing push to a branch that does not yet exist
  (tested only against a local bare remote);
- that the `GITHUB_TOKEN` credential helper `actions/checkout` leaves behind
  authenticates the push (it is the documented behaviour, not something observed
  here);
- whether the workflow's own daily commit counts as repository activity for
  GitHub's 60-day scheduled-workflow disable. D-014 names the risk; the answer is
  measurable only by waiting 60 days, so it should be checked then rather than
  asserted now.

### The document arguing against publishing the old form was publishing it

Having written D-033 — the first character and the domain are not worth
publishing — I then scanned every file Phase 2 touched for the contact address
and found the old redacted form quoted literally, as the illustrative example,
in the new build-log and learning entries that explain why it changed. Two
earlier occurrences were already in this log from the Checkpoint 1 audit.

All four now use a synthetic domain. This edits two already-committed lines of
this log, which is worth being explicit about: it changes an illustrative string
and no recorded fact, and it reduces what is published.

One occurrence remains, in **D-030 itself**, where the decision log records the
form it was then choosing. `docs/DECISIONS.md` is append-only and old entries
are never rewritten, so it stays — the residual is one character and a mail
provider, in the entry that explains the reasoning D-033 later reversed. Noted
rather than quietly fixed, because quietly fixing it is the thing the
append-only rule exists to prevent.

### State at the checkpoint

183 tests pass, `ruff check .` clean. No remote, nothing pushed, no secret added.

## 2026-12-07 — first push: the repository goes public

`gh repo create blr-jobs-pipeline --public`, then `git push -u origin main`.
79 files, 8 commits, default branch `main`. The project URL baked into the
User-Agent since Phase 0 now resolves.

Audited the whole object graph first rather than just the working tree: 93 text
blobs across every ref checked for the contact address in full and local-part
form — **zero occurrences**. `.env` appears in no commit. No `data/`, `.gz`,
`.duckdb` or `.parquet` path exists anywhere in history. Every author and
committer email in history is the GitHub noreply address (D-031).

### Correction to what Checkpoint 2 said about the old redacted form

I reported that one occurrence of the `f...@domain` form would remain, in D-030.
The blob-level audit found **8 blobs** containing it — historical versions of
`docs/DECISIONS.md`, `docs/BUILD_LOG.md` and `reports/run_2026-12-06.md`, from
before D-033. The current tree has one; git history has eight, and pushing
publishes history.

Pushed as-is. The exposure is one character and a mail provider, D-030 is
append-only, and scrubbing it is now a force-push on a public branch rather than
a free local rewrite. The honest note is that the free window closed here, and
the figure I gave at the checkpoint was the working-tree figure rather than the
history figure.

### ci.yml ran on the push, and told me something

Green in 14 s on `ubuntu-latest`: 29 packages installed in 18 ms from the
lockfile, ruff clean, the gate step accepted a clean provenance tree and refused
a payload file. The first evidence this project has that it works anywhere other
than this Windows laptop.

But: **`181 passed, 2 skipped`** against 183 locally. The two are
`test_schemas.py` and `test_text.py`'s corpus-wide assertions — the one that
checks every landed posting against the schema, and the one that asserts the
whole real corpus contains no phone numbers. Both call
`pytest.skip("no local raw data")`.

That is not a CI configuration problem to fix. It is a **permanent consequence of
D-032**: the corpus is no longer published, so the tests that scan the corpus can
only ever run where the corpus is. Skipping rather than failing is the right
behaviour, but it means a green CI badge on this repository asserts strictly less
than a local `pytest` run does, and the two strongest empirical tests are the
ones it cannot make. Anyone reading the badge should know that, so it belongs
here rather than in a footnote.

### The data branch exists, and the one thing I could not test now works

Bootstrapped with the three landed runs, oldest first:

```
4a46d2e  data(2026-12-04): 38 boards, 30 success, 4,594 postings
33c651f  data(2026-12-05): 37 boards, 37 success, 5,895 postings
98795d2  data(2026-12-06): 37 boards, 37 success, 5,897 postings
```

Verified on the remote: orphan (`git merge-base origin/main origin/data` finds no
common ancestor), 112 manifests, 112 fetch logs, 3 run reports, and zero files
matching `.gz`, `page-*`, `.duckdb` or `.parquet`. The gate reported
`contact address: configured, and checked for (never printed)` on all three,
which it had not done before today — see below.

**GitHub accepted a plumbing push to a branch that did not exist.** That was the
first item on the Checkpoint 2 "cannot verify until the first push" list:
`read-tree` → `add --ignore-removal` → `write-tree` → `commit-tree` → `push
<sha>:refs/heads/data`, with no checkout and no working tree. It also accepted
the two appends on top of it.

### Bug: the gate skipped its most important check on a laptop

`scripts/check_publishable.py` read `JOBPIPE_CONTACT_EMAIL` from the environment
and never loaded `.env`. CI sets the variable directly, so the contact-address
scan worked there — and was silently skipped on every local run, printing "not
set in this environment, so not checked for". The check only ran where it was
least needed. Loads `.env` now, `override=False`.

### Bug: the publish script claimed to be the scheduler

Author and committer were split so the daily commits read "authored by Faiz,
committed by `github-actions[bot]`" — which is accurate in CI and a lie from a
laptop. Backfilling the three Phase 1 days would have attributed them to a
workflow that has never run. The script now defaults the committer to the author
and `collect.yml` sets the bot identity itself, so the environment declares what
it is instead of the script assuming.

### Still unverified

- that the `GITHUB_TOKEN` credential helper `actions/checkout` leaves behind
  authenticates the push from inside Actions. Today's pushes used the
  maintainer's own `gh` credentials, which is a different path.
- whether the workflow's own daily commit counts as repository activity for
  GitHub's 60-day scheduled-workflow disable (D-014).

### State

8 commits on `main`, 3 on `data`. 183 tests pass locally, 181 in CI with 2
structurally unrunnable. No secret has been added, so the next scheduled run will
fail at the preflight step by design.

## 2026-12-07 — the first automated run worked, and discarded the data it collected

Secret set, `gh workflow run collect.yml` dispatched. Green in **47 seconds**:

```
run_id=20261207T131609Z-0247dd  dt=2026-12-07  companies=37
user-agent: blr-jobs-pipeline/0.1 (+https://…; contact: withheld, reachable via the project URL)
success=37 partial=0 failed=0  postings=5,885  landed=8.44 MB
gate: ok   staged 77 files, 48,159 bytes
commit 3f69c241508b -> origin/data
Collection succeeded.
```

Both remaining Checkpoint 2 unknowns are settled. The `GITHUB_TOKEN` credential
helper `actions/checkout` leaves behind **does** authenticate the plumbing push,
and branch protection **does** permit the daily fast-forward — observed in
production now, not only on the probe branch. The commit reads author
`drAkEn-69`, committer `github-actions[bot]`, as designed.

The public log was audited for the one thing that matters: **no form of the
contact address appears in it.** Not the full address, not the local part, not
the domain alone, and `EMAIL_RE` finds no email-shaped string anywhere in 382
lines. GitHub's `***` mask is present, so the secret was recognised. The run
report in the job summary carries the D-033 form.

### The problem

`landed=8.44 MB`. The runner collected 8.44 MB of raw payload, published 48 KB
of provenance describing it, and was then destroyed. **That payload is gone.**

| | local payload | published provenance |
|---|---|---|
| 2026-12-04 | 38 files, 8,424,686 B | 76 files |
| 2026-12-05 | 37 files, 8,401,283 B | 74 files |
| 2026-12-06 | 37 files, 8,409,196 B | 74 files |
| **2026-12-07** | **0 files, 0 bytes** | **74 files** |

37 manifests on the public branch now publish the sha256 of bytes that existed
for 47 seconds and exist nowhere. The verifiability property D-032 was pleased
about — "publishing the hashes makes a private corpus checkable by someone who
cannot see it" — inverts: these hashes describe a corpus *nobody* has.

### How I got this wrong, which is the same mistake as last time

D-032 says the payload "stays in the local landing zone". That sentence is simply
false for a CI run: there is no local landing zone that persists. I wrote the
publication rule and the automation **in the same phase** and did not check them
against each other — which is precisely the D-021/D-018 failure this build log
described five hours ago, one phase later and with the lesson already written
down. D-032 named laptop failure as the risk and missed the immediate one.

### Why this is worse than a gap

A day with provenance but no payload does not just contribute nothing to the
warehouse. Under D-004 the loader parses raw into postings; with no payload there
are no postings for that day, while the fetch log says `success` for all 37
boards. A loader that trusts the fetch log would read 5,885 postings as having
vanished — **a fabricated mass-closure event**, which is the exact failure D-013
exists to prevent. Phase 4 would have to special-case "fetch succeeded, payload
unavailable" as a third state.

So the schedule as it stands manufactures one such day every morning at 06:17
IST. Nothing is broken today; tomorrow's run makes it two.

### Not yet decided

Where the payload lives when the collector is not the machine that keeps it.
D-032's named follow-up — "one off-machine copy of the payload that is not a
public branch" — has stopped being a follow-up and become the thing that decides
whether the automation is worth running at all.

## 2026-12-07 — 12-07 recovered locally, and the immutability claim finally tested

### The run

`jobpipe extract --date 2026-12-07` on this machine, seven minutes after the CI
run: **37/37 success, 5,885 postings, 8.44 MB landed**. Published to `data` as
`db7d274`, so 2026-12-07 now carries two run_ids and the hole is isolated to one
run rather than covering the whole date.

Worth noting as a stability signal rather than a coincidence: **both runs
returned exactly 5,885 postings**. Two independent fetches of 37 boards seven
minutes apart agreed to the posting. Day-to-day the figure moves (4,594 /
5,895 / 5,897 / 5,885), so this is the boards being consistent within a day, not
the counter being stuck.

### False alarm I raised and then withdrew

The run printed `new_fields=ai_disclaimer,ai_opt_out_request_url,
application_deadline,data_compliance` on every Greenhouse board and I flagged it
as fresh schema drift. It is not. Those fields have been present since
2026-12-04, along with `include_ai_disclaimer`, `education` and `employment` —
seven in total, recorded every day in the fetch logs and already printed in each
run report's "Schema drift" section. `_echo_record` truncates the list to four
(`unknown_fields[:4]`), which is what made a stable, logged condition look like
news. The drift tracking was working; the reader was not.

(Standing interest for Phase 5: `application_deadline` is real data the schema
currently discards.)

### scripts/verify_against_published.py

I verified the recovered payload against the published hashes with an ad-hoc
snippet, and was about to report "37 verified, 0 mismatches" from my own
scrollback. The brief's rule is that every number must come from a query saved in
the repo, so the snippet became a script.

It was worth writing for a better reason than compliance. D-032 claims that
publishing the sha256 of every page "makes a private corpus checkable by someone
who cannot see it" — and nobody had ever run that comparison. The claim was
rhetoric until something executed it.

```
published record: origin/data
  verified     149  (315,091,092 bytes of raw re-hashed)
  mismatched     0
  absent        37

published pages with no local payload, by run:
  2026-12-07  20261207T131609Z-0247dd  37 pages
```

**149 of 149 pages present locally hash to the value published for them.** The
immutability claim of D-002 now has evidence that does not come from the same
code that wrote the files. 315 MB of raw re-hashed from 25 MB on disk, which is
also the first measurement of the corpus decompressed.

The 37 absent are the destroyed CI run, and the script reports them separately
from mismatches on purpose: a mismatch means the immutability claim is false, an
absence means the record describes bytes nobody has. Those are different
failures and conflating them would hide the worse one. `--require-complete`
turns absence into a non-zero exit for the cases that need it.

### Known wrinkle: the run report is per-date, not per-run

`reports/run_<dt>.md` has no run_id in its name, and a date can now hold more
than one run. Publishing the local 12-07 run overwrote the CI run's report at the
branch tip; the CI version survives in history at `3f69c24`.

Left alone rather than fixed. The report is a derived summary — it can be
regenerated from the fetch logs, which are per-run and complete — and renaming it
would rename the three Phase 1 reports already committed. But it is a real
inconsistency between a per-date filename and a per-run fact, and it should be
written down rather than discovered by someone wondering where a report went.

### D-034 lapsed within the hour, so it is now enforced by .gitignore

`git add -A` put `reports/run_2026-12-07.md` on `main`. D-034, written about four
hours earlier, says every run report from Phase 2 onward lives on the `data`
branch beside the fetch logs it summarises, with the three Phase 1 reports kept
as committed examples of the format.

Untracked it, and added a `.gitignore` rule with the three exceptions named
explicitly. The point is not the 2.7 KB file. A decision that holds only while
someone remembers it is not enforced, and the whole afternoon has been spent
replacing conventions with checks: the publication gate instead of care, branch
protection instead of a promise not to force-push, the workflow resolving `dt`
once instead of two places agreeing. This was the last place left relying on
memory, and it had already failed once.

The alternative was to write a new entry saying reports may live on `main` after
all. That would have been legitimate — but the reason for D-034 has not changed,
so complying was the honest option rather than rewriting the rule to match what
I had accidentally done.
