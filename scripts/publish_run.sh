#!/usr/bin/env bash
#
# Publish one run's provenance to the orphan `data` branch.
#
# What goes: `_manifest.json` and `_fetch_runs.jsonl` for every run_id of the
# given date, plus `reports/run_<date>.md`. What does not go: the raw payload
# itself. The repository is public, and the landed pages carry other people's
# text -- see D-032 and docs/sources/pii_scan.md.
#
# Nothing is checked out. The commit is assembled with plumbing against a
# temporary index, so the working tree is never touched and the data branch
# never has to exist on disk. That matters on a CI runner, where the working
# tree holds the code and 8 MB of freshly landed raw files that must stay put.
#
# Usage:
#   scripts/publish_run.sh --dt 2026-12-07 [--dry-run]
#                          [--branch data] [--remote origin] [--raw data/raw]
#
# Exit codes: 0 published (or dry run clean), 1 refused by the gate or failed,
# 2 bad usage.

set -euo pipefail

DT=""
BRANCH="data"
REMOTE="origin"
RAW="data/raw"
DRY_RUN=0
PUSH_ATTEMPTS=3

# D-031: commit identity is the GitHub noreply address, never the contact
# address. Set explicitly because `user.email` is local repo config and a fresh
# CI checkout inherits nothing.
AUTHOR_NAME="${JOBPIPE_GIT_AUTHOR_NAME:-drAkEn-69}"
AUTHOR_EMAIL="${JOBPIPE_GIT_AUTHOR_EMAIL:-125003592+Faiz-1606@users.noreply.github.com}"
# The committer defaults to the author, and CI overrides it to say it was a
# machine. git keeps the two fields apart for exactly this case, but the script
# must not claim to be the scheduler when a human ran it from a laptop -- which
# is how the three Phase 1 days were backfilled.
COMMITTER_NAME="${JOBPIPE_GIT_COMMITTER_NAME:-$AUTHOR_NAME}"
COMMITTER_EMAIL="${JOBPIPE_GIT_COMMITTER_EMAIL:-$AUTHOR_EMAIL}"

while [ $# -gt 0 ]; do
  case "$1" in
    --dt) DT="${2:-}"; shift 2 ;;
    --branch) BRANCH="${2:-}"; shift 2 ;;
    --remote) REMOTE="${2:-}"; shift 2 ;;
    --raw) RAW="${2:-}"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

case "$DT" in
  [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;;
  *) echo "--dt must be YYYY-MM-DD, got '${DT}'" >&2; exit 2 ;;
esac

ROOT="$(git rev-parse --show-toplevel)"
GITDIR="$(git -C "$ROOT" rev-parse --absolute-git-dir)"
cd "$ROOT"

# The gate imports jobpipe.text so that it scans with the same regex the
# pipeline redacts with (scan_pii.py makes the same argument: a checker with its
# own private copy of the pattern measures the checker). So it needs the
# project's environment, not whatever python is first on PATH.
PY="${JOBPIPE_PYTHON:-}"
if [ -z "$PY" ]; then
  for candidate in "$ROOT/.venv/bin/python" "$ROOT/.venv/Scripts/python.exe" python3 python; do
    if [ -x "$candidate" ] || command -v "$candidate" >/dev/null 2>&1; then
      PY="$candidate"; break
    fi
  done
fi

STAGE="$(mktemp -d)"
TMPIDX="$(mktemp -u)"
cleanup() { rm -rf "$STAGE" "$TMPIDX"; }
trap cleanup EXIT

say() { printf '%s\n' "$*"; }

# ---------------------------------------------------------------------------
# 1. Stage exactly what will be committed, at the paths it will live under.
# ---------------------------------------------------------------------------
# `raw/` not `data/raw/`: this branch is not a drop-in replacement for the local
# landing zone (it holds no payload), and the shorter path means an accidental
# `git checkout data` in the main worktree creates a new directory instead of
# colliding with the real one.
if [ ! -d "$RAW" ]; then
  say "no landing zone at $RAW: the collector wrote nothing at all" >&2
  exit 1
fi

n_prov=0
while IFS= read -r src; do
  rel="${src#"$RAW"/}"
  dest="$STAGE/raw/$rel"
  mkdir -p "$(dirname "$dest")"
  cp "$src" "$dest"
  n_prov=$((n_prov + 1))
done < <(find "$RAW" -path "*dt=$DT*" \
           \( -name '_manifest.json' -o -name '_fetch_runs.jsonl' \) | sort)

if [ "$n_prov" -eq 0 ]; then
  say "no provenance files under $RAW for dt=$DT -- did the run land?" >&2
  exit 1
fi

report="reports/run_$DT.md"
if [ -f "$report" ]; then
  mkdir -p "$STAGE/reports"
  cp "$report" "$STAGE/reports/"
else
  say "note: $report is absent, publishing provenance without it"
fi

# Committed as written. These records are the evidence behind every number the
# project publishes, and a line-ending rewrite would change their bytes.
printf '%s\n' \
  '# Records, not source. Never transform them: the sha256 values inside the' \
  '# manifests describe exact bytes, and an end-of-line rewrite would make them' \
  '# describe something the server never sent.' \
  '* -text' > "$STAGE/.gitattributes"

cat > "$STAGE/README.md" <<'BRANCHREADME'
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
BRANCHREADME

# ---------------------------------------------------------------------------
# 2. Gate it. An allowlist, not a filter: anything unrecognised stops the push.
# ---------------------------------------------------------------------------
say "--- staged for dt=$DT"
if ! "$PY" scripts/check_publishable.py "$STAGE"; then
  say "publish refused by scripts/check_publishable.py" >&2
  exit 1
fi

MSG="$("$PY" scripts/check_publishable.py "$STAGE" --commit-message --dt "$DT" --quiet)"

if [ "$DRY_RUN" -eq 1 ]; then
  say ""
  say "--- files that would be committed to '$BRANCH'"
  (cd "$STAGE" && find . -type f | sed 's|^\./||' | sort | sed 's|^|    |')
  say ""
  say "--- commit message"
  printf '%s\n' "$MSG" | sed 's|^|    |'
  say ""
  say "--- author / committer"
  say "    author:    $AUTHOR_NAME <$AUTHOR_EMAIL>"
  say "    committer: $COMMITTER_NAME <$COMMITTER_EMAIL>"
  say ""
  say "dry run: nothing fetched, nothing pushed."
  exit 0
fi

# ---------------------------------------------------------------------------
# 3. Build the commit against the branch tip and push it.
# ---------------------------------------------------------------------------
# The whole branch is fetched, not `--depth 1`. It holds only provenance, so its
# full history is a few tens of MB after a year -- and a shallow fetch would buy
# nothing while making the push a shallow-update the server may refuse.
build_and_push() {
  local base="" parent_args=()

  if git ls-remote --exit-code --heads "$REMOTE" "$BRANCH" >/dev/null 2>&1; then
    git fetch --no-tags --quiet "$REMOTE" "+refs/heads/$BRANCH:refs/remotes/$REMOTE/$BRANCH"
    base="$(git rev-parse "refs/remotes/$REMOTE/$BRANCH")"
    parent_args=(-p "$base")
    say "branch '$BRANCH' is at ${base:0:12}"
  else
    say "branch '$BRANCH' does not exist yet: this commit will create it, with no parent"
  fi

  export GIT_INDEX_FILE="$TMPIDX"
  rm -f "$TMPIDX"
  if [ -n "$base" ]; then
    git read-tree "$base"
  else
    git read-tree --empty
  fi

  # --ignore-removal: add and update, never record a deletion. The branch is
  # append-only by construction, so a bug that stages one day cannot delete the
  # previous ones.
  # Run from inside the staging tree: a relative pathspec is resolved against
  # the current directory, not against --work-tree, so doing this from the repo
  # root would ask git to add paths outside the work tree it was just given.
  ( cd "$STAGE" && git --git-dir="$GITDIR" --work-tree="$STAGE" add --ignore-removal . )

  local tree commit
  tree="$(git write-tree)"
  if [ -n "$base" ] && [ "$tree" = "$(git rev-parse "$base^{tree}")" ]; then
    unset GIT_INDEX_FILE
    say "nothing new: the branch tip already has this content."
    return 0
  fi

  commit="$(
    GIT_AUTHOR_NAME="$AUTHOR_NAME" GIT_AUTHOR_EMAIL="$AUTHOR_EMAIL" \
    GIT_COMMITTER_NAME="$COMMITTER_NAME" GIT_COMMITTER_EMAIL="$COMMITTER_EMAIL" \
    git commit-tree "$tree" "${parent_args[@]}" -m "$MSG"
  )"
  unset GIT_INDEX_FILE

  say "commit ${commit:0:12} -> $REMOTE/$BRANCH"
  git push --quiet "$REMOTE" "$commit:refs/heads/$BRANCH"
}

attempt=1
while :; do
  if build_and_push; then
    say "published."
    exit 0
  fi
  if [ "$attempt" -ge "$PUSH_ATTEMPTS" ]; then
    say "push failed after $attempt attempts" >&2
    exit 1
  fi
  # Almost always a non-fast-forward because another run pushed first. Rebuild
  # on the new tip rather than forcing: the branch is a record, and force-push
  # is how a record stops being one.
  say "push rejected; re-reading the tip and rebuilding (attempt $((attempt + 1)))" >&2
  sleep $((attempt * 5))
  attempt=$((attempt + 1))
done
