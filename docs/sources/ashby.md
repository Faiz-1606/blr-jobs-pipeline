# Ashby Posting API

```
GET https://api.ashbyhq.com/posting-api/job-board/{board_name}?includeCompensation=true
```

No authentication.

- **Companies on this source:** 9
- **Verified against real responses:** 2026-12-04, 2026-12-05
- **Parser:** `jobpipe/extractors/ashby.py` (`ashby/1`)
- **Schema:** `jobpipe/schemas/ashby.py`
- **Fixture:** `tests/fixtures/ashby_spotdraft.json`

## Shape

An object with `jobs` and `apiVersion`. No pagination; largest observed is
Snowflake at ~396 postings in one response.

## Trimmed real response

From `api.ashbyhq.com/posting-api/job-board/spotdraft?includeCompensation=true`.
One posting of twelve; long strings truncated and marked.

```json
{
  "jobs": [
    {
      "id": "62a79224-efa6-4a0d-8cfc-29ab3fc48f7d",
      "title": "Software Development Engineer III | Backend",
      "department": "Product, Engineering, Design",
      "team": "Engineering",
      "employmentType": "FullTime",
      "location": "SpotDraft HQ, Bengaluru",
      "secondaryLocations": [],
      "publishedAt": "2026-05-04T08:13:34.611+00:00",
      "isListed": true,
      "isRemote": false,
      "workplaceType": "OnSite",
      "address": {
        "postalAddress": {
          "postalCode": "560102",
          "addressRegion": "Karnataka",
          "addressCountry": "India",
          "addressLocality": "Bangalore",
          "streetAddress": "Urban Vault, 1193 and 1194, Rajiv Gandhi Nagar, 7th Sector, HSR Layout, Bengaluru, Karnataka 560102"
        }
      },
      "jobUrl": "https://jobs.ashbyhq.com/spotdraft/62a79224-efa6-4a0d-8cfc-29ab3fc48f7d",
      "applyUrl": "https://jobs.ashbyhq.com/spotdraft/62a79224-efa6-4a0d-8cfc-29ab3fc48f7d/application",
      "descriptionHtml": "<p style=\"min-height:1.5em\">This is a senior IC role with significant architectural ownership and technical leadership expectations... [truncated, 5021 chars total]",
      "descriptionPlain": "This is a senior IC role with significant architectural ownership and technical leadership expectations... [truncated, 3442 chars total]",
      "shouldDisplayCompensationOnJobPostings": false,
      "compensation": {
        "compensationTierSummary": null,
        "scrapeableCompensationSalarySummary": null,
        "compensationTiers": [],
        "summaryComponents": []
      }
    }
  ],
  "apiVersion": "1"
}
```

## Fields we use

| field | used for |
|---|---|
| `id` | `source_posting_id` (a UUID) |
| `title` | title, role-family and seniority rules |
| `jobUrl` | `url` |
| `location` | `location_raw` |
| `address.postalAddress.addressLocality` / `addressRegion` / `addressCountry` | structured location — the cleanest city signal of the three sources |
| `secondaryLocations` | additional locations on multi-site postings |
| `department`, `team` | `department` |
| `employmentType` | `employment_type` |
| `workplaceType`, `isRemote` | `workplace_type` |
| `publishedAt` | left-censoring (D-013) |
| `descriptionPlain` | `description_text`; skill extraction |

Deliberately unused in v1: `compensation` (empty on every board we fetch — see
surprise 3), `isListed`, `shouldDisplayCompensationOnJobPostings`.

## Surprises

**1. The richest of the three sources, and the only one with a structured address.**
`address.postalAddress` gives `addressLocality`, `addressRegion`,
`addressCountry` and `postalCode` as separate fields. Note that the display
`location` says `"SpotDraft HQ, Bengaluru"` while `addressLocality` says
`"Bangalore"` — the two spellings of the city appear in the *same posting*, which
is a neat illustration of why `location_aliases` is a seed and not a `WHERE`
clause.

**2. `descriptionHtml` is real HTML, not entity-escaped.**
The exact opposite of Greenhouse's `content`. Unescaping it would be a no-op at
best and destructive at worst. Ashby also supplies `descriptionPlain`, so no
stripping is needed either way. Pinned by
`test_ashby_description_html_is_real_html_not_escaped`.

**3. `includeCompensation=true` returns a compensation object that is empty.**
On every board we fetch, `compensationTiers` and `summaryComponents` are `[]` and
the summaries are `null` — presumably because these companies have not opted into
publishing ranges. The parameter is kept in the request so that the data starts
arriving the day anyone turns it on, and the field is landed in raw, but nothing
downstream reads it in v1. This is the one place where the brief's suggested
parameter buys us nothing today.

**4. No total count, so there is no independent completeness check.**
Unlike Greenhouse's `meta.total`, a successful 200 with a parseable `jobs` array
is all the evidence of completeness that exists. If Ashby ever truncated a
response we would have no way to detect it, and under D-013 that would read as
closures. Recorded as a known limitation; the volume-anomaly test in Phase 5 is
the backstop.

**5. `apiVersion` is the string `"1"` on some boards and the integer `1` on
others.** The schema accepts `str | int`. Minor, but it would have been an
avoidable validation failure.

**6. `secondaryLocations` can be `null` rather than `[]`.**
Same class of problem as Greenhouse's `metadata` (see `greenhouse.md` surprise 2),
handled the same way via `jobpipe/schemas/_coerce.py`. Not observed in the wild on
Ashby yet — this one is defensive, because the Greenhouse incident showed that the
board you develop against shows you only one of `null`, `[]` and absent.

**7. `employmentType` is CamelCase, not free text.**
`"FullTime"`, not `"full time"` (Lever) and not absent (Greenhouse). All three
sources express employment type differently, so staging normalises each.

**Global boards carry postings in other languages.**
28 Ashby postings are written largely in Japanese — snowflake 22, clickhouse 6 —
with locations published as `JP-Tokyo`, `Tokyo, Japan` and `Japan`. Example
title: `シニアコンサルティングエンジニア`. Unlike Greenhouse, Ashby's posting objects
carry no `language` field at all, so there is nothing to filter on even if we
wanted to. They are landed unchanged and excluded by the Bangalore location
filter (D-028). Measured by `scripts/measure_punctuation.py`; full counts in
`reports/punctuation.md`.
