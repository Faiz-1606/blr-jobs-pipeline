# Lever Postings API

```
GET https://api.lever.co/v0/postings/{site}?mode=json&limit=100&skip=0
```

No authentication. Some companies are on the EU instance,
`https://api.eu.lever.co`.

- **Companies on this source:** 4
- **Verified against real responses:** 2026-12-04, 2026-12-05
- **Parser:** `jobpipe/extractors/lever.py` (`lever/1`)
- **Schema:** `jobpipe/schemas/lever.py`
- **Fixture:** `tests/fixtures/lever_cred.json`

## Shape

A **bare JSON array**. There is no envelope, no `meta`, and no total count, so
completeness can only be inferred from pagination (see surprise 2).

## Trimmed real response

From `api.lever.co/v0/postings/cred?mode=json`. One posting of eleven; long
strings truncated and marked.

```json
[
  {
    "id": "78ee55e7-8b44-4ffc-a566-ab404eeac1ab",
    "text": "business category lead – UPI + BBPS",
    "createdAt": 1794998348070,
    "country": "IN",
    "workplaceType": "onsite",
    "categories": {
      "commitment": "full time",
      "department": "business",
      "location": "bengaluru",
      "team": "Business - Central growth",
      "allLocations": ["bengaluru"]
    },
    "descriptionPlain": "As the Business Category Lead for UPI plus Utility Bill Payments & Recharge, you will own the end-to-end strategy, growth, and P&L for one of CRED's m... [truncated, 744 chars total]",
    "description": "<div>\n<p>As the Business Category Lead for UPI plus Utility Bill Payments &amp; Recharge, you will own... [truncated, 785 chars total]",
    "descriptionBody": "<div>\n<p>As the Business Category Lead... [truncated, 809 chars total]",
    "descriptionBodyPlain": "As the Business Category Lead... [truncated, 744 chars total]",
    "opening": "",
    "openingPlain": "",
    "additional": "",
    "additionalPlain": "",
    "lists": [
      {
        "text": "what will you do ?",
        "content": "\n<li>Own the category end-to-end, including growth strategy, economics, forecasting, and reporting</li>\n<li>Drive planning cadences... [truncated, 1893 chars total]"
      }
    ],
    "hostedUrl": "https://jobs.lever.co/cred/78ee55e7-8b44-4ffc-a566-ab404eeac1ab",
    "applyUrl": "https://jobs.lever.co/cred/78ee55e7-8b44-4ffc-a566-ab404eeac1ab/apply"
  }
]
```

## Fields we use

| field | used for |
|---|---|
| `id` | `source_posting_id` (a UUID) |
| **`text`** | the **title** — see surprise 1 |
| `hostedUrl` | `url` |
| `createdAt` | left-censoring (D-013) — epoch **milliseconds** |
| `categories.commitment` | `employment_type` |
| `categories.location`, `categories.allLocations` | `location_raw` |
| `categories.department`, `categories.team` | `department` |
| `workplaceType` | `workplace_type` |
| `descriptionPlain` + `lists[].content` + `additionalPlain` | `description_text` |

## Surprises

**1. The title is `text`. There is no `title` field at all.**
This is the single easiest field mapping in the project to get wrong, and nothing
about it fails loudly — a parser that reads `title` gets `None` for every Lever
posting and the pipeline runs clean. Pinned by
`test_lever_title_lives_under_text_not_title`, which also asserts
`"title" not in raw[0]` so the test still means something if Lever ever adds one.

**2. No total count, so completeness is inferred from pagination.**
Unlike Greenhouse's `meta.total`, the only signal that the board is finished is a
page shorter than `limit`. Verified: omitting `limit` returned all 60 Meesho
postings; `limit=5&skip=5` returned a correctly offset page. The extractor pages
at 100 until a short page arrives, capped at 50 pages so a pagination bug cannot
loop against someone else's server. Our largest Lever board is 60 postings, so in
practice this is always one request — but a board that grew past 100 would
otherwise be silently truncated, and truncation looks exactly like mass closure.

**3. `createdAt` is epoch milliseconds.**
`1794998348070`. Divided by 1000 it is a plausible date; read as seconds it is a
timestamp ~50,000 years out that `datetime` cannot even represent on Windows.
Pinned by `test_lever_created_at_is_epoch_milliseconds`.

**4. Locations and titles arrive lowercased.**
Real values: `"bengaluru"`, `"tamil nadu"`, `"hyderabad"`, and titles like
`"area collections manager chennai- flows"`. Greenhouse and Ashby both use title
case. All location matching and role-family matching must therefore be
case-insensitive, or every Lever row misses.

**5. Plain text is provided, so no HTML stripping is needed.**
`descriptionPlain`, `descriptionBodyPlain`, `openingPlain` and `additionalPlain`
come pre-stripped, unlike Greenhouse. But the full posting a human reads is
`description` + `lists` + `additional`, so using `descriptionPlain` alone loses
the bulleted responsibilities and requirements in `lists[]` — which is where most
of the actual skill mentions live.

**6. One Lever board can host more than one brand.**
CRED's board (`lever/cred`) contains postings for *prefr*, a separate
CreditVidya-operated lending product, distinguishable only by
`categories.department == "Prefr"`. So "company" in the raw data means "whose
board it is", not "who you'd work for". Noted as a known limitation; the
`company_id` we record is the board owner.

**7. A 404 on the global host may mean the board is on the EU host.**
The extractor tries `api.lever.co` and falls back to `api.eu.lever.co` **only on
404** — a 5xx means "this host is broken", not "wrong datacentre", and retrying
elsewhere during an outage would just double the load. Pinned by
`test_lever_does_not_try_the_eu_host_on_a_5xx`. No company currently on our list
needs the fallback.

**8. Lever latency is wildly variable and NOT related to board size.**
Two runs, 24 hours apart, same four boards, byte-identical responses:

| board | stored bytes | 2026-12-04 | 2026-12-05 |
|---|---|---|---|
| cred | 11,965 | 1,133 ms | **11,193 ms** |
| mindtickle | 43,281 | 297 ms | 463 ms |
| hevodata | 81,006 | **20,703 ms** | 1,442 ms |
| meesho | 112,241 | **20,005 ms** | 796 ms |

All single-attempt, all HTTP 200. The smallest board took 11 s on one day and
1 s on the other; the largest went 20 s then 0.8 s. By comparison Greenhouse
served 9.4 MB in 2,364 ms.

This corrects an earlier reading of the first run's numbers. With only
2026-12-04 to look at, 20 s on the two largest boards and ~1 s on the two
smallest looked like a throughput limit, and this document said so. The second
run shows that was coincidence: the variation is per-request, not per-byte. The
30 s read timeout (D-024) is still the right call — arguably more clearly so,
since an unpredictable 20 s spike can hit *any* Lever board, not just a big one —
but the stated reason was wrong. See D-026.

A useful side observation: the stored byte counts are identical across both days
for all four boards, which confirms the landing zone's gzip is deterministic
(`mtime=0`) and that these boards genuinely did not change in 24 hours.

**9. Real en-dashes, em-dashes and curly quotes appear in titles and descriptions.**
U+2013, U+2014, U+2019 and U+00D7 are all present in live CRED data (the title
above contains a U+2013). The fixture contains no U+FFFD, so this is genuine
content and not mojibake — but text normalisation must handle it, and a terminal
that renders it as `?` is lying to you.
