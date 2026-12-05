"""Tests for HTML flattening and personal-data redaction.

Both halves of this module have already been wrong once in ways that produced
confident, plausible, false output, so the tests are written around those
failures rather than around the happy path.
"""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path

import pytest

from jobpipe.text import (
    EMAIL_PLACEHOLDER,
    PHONE_PLACEHOLDER,
    PHONE_RE,
    description_to_text,
    html_to_text,
    looks_entity_escaped,
    redact_pii,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def ashby_description() -> str:
    jobs = load("ashby_spotdraft.json")["jobs"]
    return next(j["descriptionHtml"] for j in jobs if j.get("descriptionHtml"))


# -- escaping detection ------------------------------------------------------


def test_greenhouse_content_is_detected_as_entity_escaped():
    content = next(j["content"] for j in load("greenhouse_groww.json")["jobs"] if j.get("content"))
    assert looks_entity_escaped(content)


def test_ashby_html_is_not_detected_as_entity_escaped():
    desc = next(
        j["descriptionHtml"]
        for j in load("ashby_spotdraft.json")["jobs"]
        if j.get("descriptionHtml")
    )
    assert not looks_entity_escaped(desc)


def test_escaped_html_is_unescaped_exactly_once():
    """Unescaping twice would turn quoted markup into live markup.

    The payload is Greenhouse-shaped: escaped once overall, with a doubly
    escaped `&amp;lt;script&amp;gt;` standing for the literal text a posting
    wrote. One unescape leaves that as an entity the parser renders as text.
    A second would make it a real <script> element, which `html_to_text`
    decomposes -- silently eating the rest of the sentence.
    """
    text = html_to_text("&lt;p&gt;Write &amp;lt;script&amp;gt; to embed&lt;/p&gt;")
    assert text == "Write <script> to embed"


def test_real_greenhouse_content_becomes_readable_prose():
    content = next(j["content"] for j in load("greenhouse_groww.json")["jobs"] if j.get("content"))
    text = html_to_text(content)
    assert "About Groww" in text
    # No markup survives, escaped or otherwise.
    assert "<div>" not in text
    assert "&lt;" not in text
    assert "&amp;" not in text


def test_real_ashby_html_becomes_readable_prose():
    desc = next(
        j["descriptionHtml"]
        for j in load("ashby_spotdraft.json")["jobs"]
        if j.get("descriptionHtml")
    )
    text = html_to_text(desc)
    assert "senior IC role" in text
    assert "<p" not in text


# -- structure ---------------------------------------------------------------


def test_list_items_keep_their_boundaries():
    """Requirement bullets are where most skill mentions live. Flattening them
    into one sentence loses the boundary between 'Python' and 'Spark'."""
    text = html_to_text("<ul><li>Python</li><li>Spark</li><li>Airflow</li></ul>")
    assert text.count("-") == 3
    lines = [line for line in text.split("\n") if line.strip()]
    assert lines == ["- Python", "- Spark", "- Airflow"]


def test_block_tags_become_newlines_not_run_together_words():
    text = html_to_text("<div>Data Engineer</div><div>Bangalore</div>")
    assert "EngineerBangalore" not in text
    assert "Data Engineer" in text and "Bangalore" in text


def test_script_and_style_content_is_dropped():
    text = html_to_text("<div>Real text</div><script>var x=1;</script><style>.a{}</style>")
    assert text == "Real text"


def test_whitespace_is_collapsed_and_trimmed():
    assert html_to_text("<p>  lots   of \t space  </p>") == "lots of space"


def test_none_and_empty_are_safe():
    assert html_to_text(None) == ""
    assert html_to_text("") == ""
    assert description_to_text(None) == ""


# -- punctuation folding ----------------------------------------------------
#
# Escapes rather than literal characters throughout this section: an invisible
# U+00A0 sitting in a test file is indistinguishable from a space on screen,
# and an editor that normalises whitespace would quietly delete the thing under
# test.


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("back‐end", "back-end"),  # U+2010 HYPHEN, 1,002 in the corpus
        ("3–5 years", "3-5 years"),  # en dash
        ("Engineer — Bangalore", "Engineer - Bangalore"),  # em dash
        ("−5 degrees", "-5 degrees"),  # minus sign
        ("company’s team", "company's team"),  # 84,086 in the corpus
        ("“remote”", '"remote"'),
        ("• Python", "- Python"),  # hand-typed bullet
        ("● Spark", "- Spark"),
        ("Data Engineer", "Data Engineer"),  # no-break space
        ("Data​Engineer", "DataEngineer"),  # zero-width space
        ("co­operate", "cooperate"),  # soft hyphen
        ("﻿Python", "Python"),  # BOM used as a space
    ],
)
def test_measured_punctuation_is_folded_to_ascii(raw, expected):
    assert html_to_text(f"<p>{raw}</p>") == expected


def test_nfkc_alone_would_not_fold_the_commonest_characters():
    """The reason _FOLD exists at all.

    An earlier comment in jobpipe/text.py claimed NFKC folded curly quotes and
    dashes. It does not -- they have no compatibility decomposition. Measured
    over 11,813 postings, NFKC leaves 21 of the 30 punctuation characters that
    occur 50+ times untouched, and those 21 are the top of the distribution:
    U+2019 (84,922) and U+2014 (29,887) are the two most common non-ASCII
    characters in the corpus and NFKC does nothing to either.

    This test fails if that claim is ever believed again.
    """
    for ch in ("’", "—", "–", "‐", "•", "“", "●"):
        assert unicodedata.normalize("NFKC", ch) == ch, ch
        assert html_to_text(f"<p>{ch}</p>") != ch


def test_nfkc_does_not_even_fix_the_one_dash_it_touches():
    """U+2011 is the case that settles the argument.

    It is the single dash character NFKC decomposes -- and it decomposes to
    U+2010 HYPHEN, which is still not an ASCII hyphen. So 912 occurrences would
    move from one non-ASCII hyphen to another and no regex downstream would
    start matching. NFKC acting on a character is not the same as NFKC solving
    the problem.
    """
    assert unicodedata.normalize("NFKC", "‑") == "‐"
    assert unicodedata.normalize("NFKC", "‑") != "-"
    # Our table is what actually gets it to ASCII.
    assert html_to_text("<p>back‑end</p>") == "back-end"


def test_nfkc_still_earns_its_place():
    """Full-width Latin and ligatures DO decompose, and 112 postings on these
    boards are Japanese-language, where full-width Latin is normal."""
    assert html_to_text("<p>Ｐｙｔｈｏｎ</p>") == "Python"
    assert html_to_text("<p>conﬁrm</p>") == "confirm"


@pytest.mark.parametrize(
    "ch",
    [
        "・",  # katakana middle dot: separates words INSIDE a word
        "·",  # middle dot
        "、",  # ideographic comma
        "。",  # ideographic full stop
        "→",  # rightwards arrow
        "®",  # registered sign
    ],
)
def test_meaningful_characters_are_left_alone(ch):
    """Folding these would corrupt real words or make the text less faithful.

    U+30FB is the load-bearing case: it joins words in Japanese, so mapping it
    to '-' the way a bullet is mapped would rewrite 112 postings' titles.
    """
    assert ch in html_to_text(f"<p>a{ch}b</p>")


def test_normalise_false_leaves_the_source_characters_alone():
    """The escape hatch scripts/measure_punctuation.py depends on.

    A census of which characters the sources send cannot be taken through the
    fold it exists to justify -- the counts would shrink every time the table
    grew. This asserts the flag actually bypasses both NFKC and _FOLD while
    still stripping HTML and collapsing whitespace, which is the whole point.
    """
    raw = "<p>company’s  back‑end — Ｐｙ</p>"
    assert html_to_text(raw) == "company's back-end - Py"
    assert html_to_text(raw, normalise=False) == "company’s back‑end — Ｐｙ"


def test_folding_does_not_damage_japanese_text():
    """Land everything; filter later. A Tokyo posting must survive intact."""
    title = "シニアコンサルティング"
    assert html_to_text(f"<p>{title}</p>") == title


# -- email redaction ---------------------------------------------------------


def test_emails_are_replaced_and_counted():
    text, n_email, n_phone = redact_pii("Write to hr@example.com or careers@example.co.in today")
    assert n_email == 2
    assert n_phone == 0
    assert "@" not in text
    assert text.count(EMAIL_PLACEHOLDER) == 2


def test_redaction_happens_before_hashing_is_possible():
    """`description_to_text` is what staging stores and hashes. If an address
    survived to that point, the hash would be a fingerprint of the removed data."""
    out = description_to_text("<p>Contact hr@example.com for accommodations.</p>")
    assert "hr@example.com" not in out
    assert EMAIL_PLACEHOLDER in out


# -- phone redaction: the regression that produced 757 false positives -------


@pytest.mark.parametrize(
    "raw",
    [
        "9876543210",
        "+91 9876543210",
        "+919876543210",
        "+91-98765-43210",
        "98765 43210",  # the usual Indian grouping
        "98765-43210",
        "987 654 3210",
        "+91 98765 43210",
        "7012345678",
        "call 9876543210 now",
    ],
)
def test_real_phone_formats_are_matched(raw):
    assert PHONE_RE.search(raw), raw


@pytest.mark.parametrize(
    "raw",
    [
        # Every one of these appeared in real raw data and was matched by an
        # earlier pattern that used \b, which does not break between digits.
        "ust=1611062400000",  # Gmail tracking stamp in a mailto link
        "data-local-id=ed9876543210",  # Confluence element id
        "sdash/9876543210",  # Databricks requisition URL
        "1611062400000",  # bare 13-digit epoch ms
        "0.9876543210",  # a decimal
        "1234567890",  # Indian mobiles cannot start with 1
        "5876543210",  # nor 5
        "12345678901",  # 11 digits
        "98765432100",  # 11 digits
        "60000 - 90000",  # a salary range
        "INR 1200000",
        "2026-12-05",
        "GAQ427R222",  # a requisition id
    ],
)
def test_digit_runs_that_are_not_phone_numbers_are_left_alone(raw):
    assert not PHONE_RE.search(raw), raw


def test_phones_are_replaced_and_counted():
    text, _, n_phone = redact_pii("Reach the team on +91 98765 43210 or 9123456780.")
    assert n_phone == 2
    assert text.count(PHONE_PLACEHOLDER) == 2


def test_the_whole_real_corpus_contains_no_phone_numbers():
    """The claim docs/sources/pii_scan.md makes, asserted against the real files.

    This is the test that makes that zero trustworthy: with the old pattern the
    same corpus reported 757 phone numbers, all of them artefacts.
    """
    import gzip

    raw_root = Path(__file__).parent.parent / "data" / "raw"
    pages = sorted(raw_root.glob("source=*/company=*/**/page-*.json.gz"))
    if not pages:
        pytest.skip("no local raw data; run `jobpipe extract` first")

    fields = (
        "content",
        "descriptionHtml",
        "descriptionPlain",
        "description",
        "descriptionBodyPlain",
        "additionalPlain",
    )
    found: list[str] = []
    for path in pages:
        payload = json.loads(gzip.decompress(path.read_bytes()))
        jobs = payload if isinstance(payload, list) else payload.get("jobs", [])
        for job in jobs:
            blob = "\n".join(html_to_text(str(job.get(k))) for k in fields if job.get(k))
            if PHONE_RE.search(blob):
                found.append(str(path))
    assert not found, f"phone-like matches appeared in {len(found)} pages"
