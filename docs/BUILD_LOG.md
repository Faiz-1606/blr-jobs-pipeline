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
