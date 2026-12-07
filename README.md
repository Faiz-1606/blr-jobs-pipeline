# `data` branch -- collection provenance

This is an orphan branch of
[blr-jobs-pipeline](https://github.com/Faiz-1606/blr-jobs-pipeline). It shares
no history with `main` and contains no code.

One commit per collection run, holding:

```
raw/source=<ats>/company=<id>/dt=<date>/run_id=<id>/_manifest.json
raw/source=<ats>/company=<id>/dt=<date>/run_id=<id>/_fetch_runs.jsonl
reports/run_<date>.md
```

## What is here, and what is not

**Here:** the record of what was fetched. Each manifest lists the URLs called,
the HTTP status, the byte counts and the **sha256 of the exact bytes the server
returned**. Each fetch log says whether the fetch succeeded, partially
succeeded, or failed -- the distinction close detection depends on, which is why
it is stored alongside the data and not only in the warehouse (D-022).

**Not here:** the job postings themselves. The raw landing zone stays on the
maintainer's machine. This repository is public, and the landed pages contain
text other companies published, including several thousand occurrences of
corporate contact addresses. Republishing those in bulk is how a mailbox ends up
on a spam list, so the branch carries facts *about* the fetches instead
(`docs/DECISIONS.md`, D-032).

## Why the hashes are the interesting part

Because they are published daily and never change, they make the local corpus
checkable by someone who cannot see it: hash a raw file, compare it to the
manifest commit from that morning, and you can tell whether it is what the board
actually served. An immutability claim that only its author can verify is not
worth much.

## Reading it without disturbing a checkout

```bash
git fetch origin data
git worktree add ../blr-data data
```

Do not `git checkout data` in a working tree that holds the code: the two share
no files, and switching back and forth is only a way to lose your place.
