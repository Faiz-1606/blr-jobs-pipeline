# Greenhouse Job Board API

```
GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true
```

No authentication. This is the same endpoint that powers each company's own
Greenhouse-hosted careers page.

- **Companies on this source:** 24 (see `dbt/seeds/companies.csv`)
- **Verified against real responses:** 2026-12-04, 2026-12-05
- **Parser:** `jobpipe/extractors/greenhouse.py` (`greenhouse/1`)
- **Schema:** `jobpipe/schemas/greenhouse.py`
- **Fixtures:** `tests/fixtures/greenhouse_groww.json`,
  `tests/fixtures/greenhouse_yugabyte.json`

## Shape

An object with `jobs` and `meta`. No pagination — the whole board comes back in
one response. Largest observed: Databricks, 858 postings, 9.4 MB with
`content=true`, in 2.4 s.

## Trimmed real response

From `boards-api.greenhouse.io/v1/boards/groww/jobs?content=true`. One posting of
nine; long strings truncated and marked.

```json
{
  "jobs": [
    {
      "absolute_url": "https://job-boards.eu.greenhouse.io/groww/jobs/4970739101",
      "internal_job_id": 4520058101,
      "id": 4970739101,
      "title": "Assistant Manager - Internal Audit",
      "company_name": "Groww",
      "requisition_id": "GRID-17832",
      "updated_at": "2026-09-14T03:52:53-04:00",
      "first_published": "2026-09-14T03:49:28-04:00",
      "language": "en",
      "application_deadline": null,
      "location": { "name": "Bengaluru-VTP, India" },
      "departments": [
        { "id": 4043270101, "name": "Internal Controls", "child_ids": [], "parent_id": null }
      ],
      "offices": [
        {
          "id": 4018978101,
          "name": "Bengaluru-VTP",
          "location": "Bengaluru-VTP, India",
          "child_ids": [],
          "parent_id": 4018977101
        }
      ],
      "metadata": [
        { "id": 9193480101, "name": "Designation", "value": "Assistant Manager",
          "value_type": "short_text" }
      ],
      "content": "&lt;div&gt;&lt;strong&gt;About Groww:&lt;/strong&gt;&lt;/div&gt;\n&lt;div&gt;We are a passionate group of people focused on making financial services a... [truncated, 5913 chars total]",
      "data_compliance": [
        { "type": "gdpr", "requires_consent": false, "requires_processing_consent": false,
          "requires_retention_consent": false, "retention_period": null,
          "demographic_data_consent_applies": false }
      ],
      "ai_disclaimer": null,
      "include_ai_disclaimer": null,
      "ai_opt_out_request_url": "http://s101.recruiting.eu.greenhouse.io/ai_opt_out_request/job_post/4970739101/ai_opt_out"
    }
  ],
  "meta": { "total": 9 }
}
```

## Fields we use

| field | used for |
|---|---|
| `id` | `source_posting_id` — stable per posting |
| `title` | title, and input to role-family and seniority rules |
| `absolute_url` | `url` |
| `location.name` | `location_raw`, resolved against the `location_aliases` seed |
| `offices[].name`, `offices[].location` | secondary location signal |
| `departments[].name` | `department` |
| `content` | `description_text` after unescaping and tag-stripping; skill extraction |
| `first_published` | left-censoring (D-013): tells us a posting predates our collection |
| `updated_at` | change detection |
| `requisition_id` | cross-source dedupe candidate |

Deliberately unused: `metadata` (per-company custom fields, shape varies
completely between boards), `data_compliance`, `ai_*`, `internal_job_id`,
`language`, `company_name` (we already know the company from the seed).

## Surprises

**1. `content` is HTML-entity-escaped HTML, escaped exactly once.**
It arrives as `&lt;div&gt;&lt;strong&gt;About Groww:...`, so stripping tags
without unescaping first leaves the entire description intact as one blob of
escaped markup and every skill regex then matches against nothing useful.
`html.unescape()` once yields real HTML; a second pass is wrong and would destroy
any literal `<` in the prose. Pinned by
`test_greenhouse_content_is_entity_escaped_html_not_html`.

**2. `metadata` can be `null` rather than `[]`, and this broke eight boards.**
The schema was first written against Groww's board, which populates `metadata`,
so it declared a plain `list[dict]`. Boards that define no custom fields send
`"metadata": null`, which rejected **every posting** on eight of the 24 boards on
the first full run: Stripe 756/757 invalid, AlphaSense 163, Grafana 137, Figma
136, Harness 68, Starburst 35, Yugabyte 19, Observe.AI 10. All eight were
correctly recorded `partial` rather than `success`, so nothing was silently
closed, but the data was unusable until the parser was fixed and the landed bytes
re-parsed. See D-025, and `jobpipe/schemas/_coerce.py`. `departments` and
`offices` are treated the same way on the assumption that nothing protects them
either.

**3. There is no employment type on this endpoint at all.**
No `employment_type`, no `commitment`, nothing equivalent. `employment_type` is
therefore `null` for every Greenhouse row, while Lever and Ashby both supply one.
Worth knowing before someone goes looking for it in staging.

**4. `location` is an object; `offices[].location` is a string.**
`location.name` vs `offices[0].location`. Easy to mix up, and it type-errors
rather than failing loudly if you do.

**5. `meta.total` gives a free completeness check.**
Verified on the Databricks board: `meta.total == len(jobs) == 858`. The extractor
compares them and records `partial` on a mismatch rather than assuming the
response is whole — without that, a short board would read as a mass closure
(D-013).

**6. Board tokens are often the legal entity name, not the brand.**
Razorpay is `razorpaysoftwareprivatelimited`. Harness is `harnessinc`, not
`harness`. This is why the company list is probed rather than written from
memory (D-015).

**7. Some boards are served from Greenhouse's EU instance.**
Groww's `absolute_url` points at `job-boards.eu.greenhouse.io`, but
`boards-api.greenhouse.io` serves it correctly regardless — unlike Lever, no
host fallback is needed.

**8. Newer fields are appearing.**
`ai_disclaimer`, `include_ai_disclaimer`, `ai_opt_out_request_url`,
`application_deadline` and `data_compliance` are all reported as drift by our
schema (which is intentional — extras are allowed and logged). They appear on
every Greenhouse board we fetch.

**9. An unknown board token returns a clean, fast 404.**
`{"status":404,"error":"Job not found"}` in ~250 ms. 404 is deliberately not
retryable, which is what made probing 603 candidate tokens defensible.

**10. Global boards carry postings in other languages, and `language` is not
reliable enough to filter on.**
Measured across the landed corpus (`scripts/measure_punctuation.py`,
`reports/punctuation.md`): 84 Greenhouse postings on four boards are written
largely in Japanese — rubrik 38, datadog 34, mongodb 8, databricks 4 — all
located in Tokyo. The `language` field exists but reads `en` on 54 of the 112
non-Latin postings across all sources, `ja` on 30 and `null` on 28, so it
describes the board's locale rather than the posting's text. These postings are
landed unchanged and excluded by the Bangalore location filter, not by language
detection (D-028). Their typography is also why the text normaliser folds
punctuation with an explicit table instead of relying on NFKC (D-027).
