"""Measure which non-ASCII characters actually occur in landed descriptions.

Reads the local raw zone -- no network. This is the query behind the numbers in
docs/DECISIONS.md D-027 and D-028, saved because the project's rule is that every
figure in the docs comes from a run that was actually executed.

Two questions, one pass:

1. Which punctuation and symbol characters are present, how often, and does NFKC
   fold them? The answer decided the contents of `jobpipe.text._FOLD`. The short
   version is that NFKC folds none of them, which is the opposite of what the
   code's comment used to claim.
2. Which boards carry non-Latin text, and where are those postings located? The
   answer decided that no language handling is needed, because the Bangalore
   location filter already excludes them.

Writes UTF-8 to a file rather than printing: a Windows console using cp1252
cannot encode the characters under measurement, which is itself a small lesson
about measuring text.

Usage:
    uv run python scripts/measure_punctuation.py --out reports/punctuation.md
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import unicodedata
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from jobpipe.text import html_to_text  # noqa: E402

# The same free-text fields scripts/scan_pii.py reads, for the same reason: this
# is where a human wrote prose, so this is where typography lives.
TEXT_FIELDS = (
    "content",
    "descriptionHtml",
    "descriptionPlain",
    "description",
    "descriptionBody",
    "descriptionBodyPlain",
    "additional",
    "additionalPlain",
)

# Report every punctuation character at or above this count. Characters rarer
# than this are listed in the tail total but not folded: a fold rule should earn
# its place, and a handful of occurrences is not evidence of a pattern.
REPORT_THRESHOLD = 50

CJK_THRESHOLD = 50  # characters in one posting before calling it non-Latin


def is_cjk(ch: str) -> bool:
    o = ord(ch)
    return (0x3000 <= o <= 0x30FF) or (0x4E00 <= o <= 0x9FFF) or (0xFF00 <= o <= 0xFFEF)


def postings_of(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("jobs"), list):
        return payload["jobs"]
    return []


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw", default="data/raw")
    parser.add_argument("--out", default="reports/punctuation.md")
    args = parser.parse_args()

    root = REPO / args.raw
    if not root.exists():
        print(f"no raw data at {root}; run `jobpipe extract` first")
        return 1

    files = sorted(root.rglob("page-*.json.gz"))
    chars: Counter[str] = Counter()
    cjk_by_board: Counter[str] = Counter()
    cjk_languages: Counter[str] = Counter()
    cjk_locations: Counter[str] = Counter()
    n_postings = 0
    n_cjk_postings = 0

    for path in files:
        parts = {p.split("=")[0]: p.split("=")[1] for p in path.parts if "=" in p}
        board = f"{parts.get('source', '?')}/{parts.get('company', '?')}"
        try:
            payload = json.loads(gzip.decompress(path.read_bytes()))
        except (ValueError, OSError):
            continue

        for posting in postings_of(payload):
            if not isinstance(posting, dict):
                continue
            n_postings += 1
            # Strip HTML with the pipeline's own normaliser, but with
            # `normalise=False`: this is a census of what the SOURCE contains.
            # Measuring after the fold would hide the very characters the fold
            # exists to handle, and the counts would then shrink every time the
            # table grew -- which is how a measurement stops being one.
            text = "\n".join(
                html_to_text(str(posting.get(k)), normalise=False)
                for k in TEXT_FIELDS
                if posting.get(k)
            )
            chars.update(ch for ch in text if ord(ch) > 127)

            raw_blob = "".join(str(posting.get(k, "")) for k in TEXT_FIELDS)
            if sum(1 for ch in raw_blob if is_cjk(ch)) > CJK_THRESHOLD:
                n_cjk_postings += 1
                cjk_by_board[board] += 1
                cjk_languages[str(posting.get("language"))] += 1
                location = posting.get("location") or posting.get("address") or {}
                name = location.get("name") if isinstance(location, dict) else location
                if not name:
                    cats = posting.get("categories")
                    name = cats.get("location") if isinstance(cats, dict) else None
                cjk_locations[str(name)[:40]] += 1

    punct = {
        ch: n for ch, n in chars.items() if unicodedata.category(ch).startswith(("P", "S", "Z"))
    }
    reported = {ch: n for ch, n in punct.items() if n >= REPORT_THRESHOLD}
    unfolded_by_nfkc = sum(1 for ch in reported if unicodedata.normalize("NFKC", ch) == ch)

    def name_of(ch: str) -> str:
        try:
            return unicodedata.name(ch)
        except ValueError:
            return "<unnamed>"

    out = [
        "# Non-ASCII characters in landed descriptions",
        "",
        f"Generated by `scripts/measure_punctuation.py` over {len(files)} raw page "
        f"files ({n_postings:,} postings). Reads local raw only; no network.",
        "",
        "## Punctuation and symbols, and what NFKC does to them",
        "",
        f"{len(punct)} distinct punctuation/symbol/space characters, "
        f"{sum(punct.values()):,} occurrences. Of the {len(reported)} occurring at "
        f"least {REPORT_THRESHOLD} times, **{unfolded_by_nfkc} are left unchanged by "
        "NFKC** -- which is why `jobpipe.text._FOLD` exists (D-027).",
        "",
        "| character | occurrences | NFKC | folded by us | name |",
        "|---|---|---|---|---|",
    ]

    # Import here so the table reflects the table actually in use, not a copy.
    from jobpipe.text import _FOLD

    for ch, n in sorted(reported.items(), key=lambda kv: -kv[1]):
        folded = unicodedata.normalize("NFKC", ch)
        nfkc = "unchanged" if folded == ch else "-> " + " ".join(f"U+{ord(c):04X}" for c in folded)
        ours = _FOLD.get(ord(ch))
        mine = f"`{ours}`" if ours else ("removed" if ours == "" else "no")
        out.append(f"| U+{ord(ch):04X} | {n:,} | {nfkc} | {mine} | {name_of(ch)} |")

    tail = sum(n for ch, n in punct.items() if n < REPORT_THRESHOLD)
    out += [
        "",
        f"The remaining {len(punct) - len(reported)} punctuation characters account "
        f"for {tail:,} occurrences between them and are not folded.",
        "",
        "## Non-Latin postings",
        "",
        f"{n_cjk_postings} postings carry more than {CJK_THRESHOLD} CJK/kana "
        f"characters ({len(cjk_by_board)} boards). See D-028: these are landed "
        "unchanged and excluded by the Bangalore location filter, not by any "
        "language-specific handling.",
        "",
        "| board | postings |",
        "|---|---|",
    ]
    for board, n in cjk_by_board.most_common():
        out.append(f"| `{board}` | {n} |")
    out += [
        "",
        "Locations on those postings:",
        "",
        "| location as published | postings |",
        "|---|---|",
    ]
    for location, n in cjk_locations.most_common(12):
        out.append(f"| `{location}` | {n} |")
    out += [
        "",
        "Greenhouse `language` field on those postings "
        "(present, but not reliable enough to filter on):",
        "",
        "| value | postings |",
        "|---|---|",
    ]
    for lang, n in cjk_languages.most_common():
        out.append(f"| `{lang}` | {n} |")
    out.append("")

    target = REPO / args.out
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(out), encoding="utf-8")

    print(f"scanned {len(files)} files / {n_postings:,} postings")
    print(f"{len(punct)} distinct punctuation chars; {len(reported)} above threshold")
    print(f"{unfolded_by_nfkc} of those {len(reported)} are NOT folded by NFKC")
    print(f"{n_cjk_postings} non-Latin postings across {len(cjk_by_board)} boards")
    print(f"-> {target.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
