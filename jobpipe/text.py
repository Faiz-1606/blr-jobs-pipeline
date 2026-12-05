"""Turning a source's description field into plain text, and removing personal data.

One module, used by both the pipeline and `scripts/scan_pii.py`, so that what we
measure about personal data is produced by the same code that removes it. A
scanner with its own private regex measures the scanner.

Each source hands us something different (see docs/sources/):
  * Greenhouse `content`      -- HTML, entity-escaped exactly once
  * Ashby `descriptionHtml`   -- real HTML; `descriptionPlain` also provided
  * Lever `description`       -- real HTML, split across several fields
"""

from __future__ import annotations

import html
import re
import unicodedata

from selectolax.parser import HTMLParser

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

# Indian mobile numbers: 10 digits starting 6-9, optional +91, optional
# separators. The lookarounds are the load-bearing part.
#
# An earlier version used \b at both ends. \b does NOT break between digits, so
# it matched 10-digit RUNS INSIDE longer numbers and produced 757 false positives
# across two runs and zero true positives: Gmail tracking stamps
# (`ust=1611062400000`), Confluence `data-local-id` attributes, a Databricks
# `sdash/<id>` URL. Redacting those would have silently corrupted descriptions
# while reporting that we were protecting someone's privacy.
PHONE_RE = re.compile(
    r"(?<![\w/\-.])"  # not inside a word/path/hyphenated token, nor after a decimal point
    r"(?:\+?91[\s.\-]?)?"  # optional country code
    r"(?:"
    r"[6-9]\d{9}"  # 9876543210
    r"|[6-9]\d{4}[\s\-]\d{5}"  # 98765 43210  <- the usual Indian grouping
    r"|[6-9]\d{2}[\s\-]\d{3}[\s\-]\d{4}"  # 987 654 3210
    r")"
    r"(?![\w])"
)

EMAIL_PLACEHOLDER = "[email removed]"
PHONE_PLACEHOLDER = "[phone removed]"

_WS_RE = re.compile(r"[ \t\r\f\v]+")
_BLANKS_RE = re.compile(r"\n{3,}")


def looks_entity_escaped(value: str) -> bool:
    """True when the string carries escaped tags rather than real ones.

    Greenhouse sends `&lt;div&gt;`; Ashby and Lever send `<div>`. Deciding per
    value rather than per source means a source changing its mind does not
    silently produce a description full of visible markup.
    """
    return "&lt;" in value and "<" not in value


def html_to_text(value: str | None, *, normalise: bool = True) -> str:
    """Flatten a description field to readable plain text.

    Block-level tags become newlines and list items get a bullet, because losing
    that structure runs requirement bullets together into one sentence -- which
    matters later for reading a posting by eye, and for any future
    section-aware skill extraction.

    `normalise=False` skips unicode normalisation and the fold table, leaving
    the source's own characters intact. Only `scripts/measure_punctuation.py`
    passes it: a census of which characters the SOURCE contains cannot be taken
    through the very transformation it exists to justify. Nothing in the pipeline
    uses it, and it is a keyword argument so it cannot be passed by accident.
    """
    if not value:
        return ""

    text = value
    if looks_entity_escaped(text):
        # Exactly once. Twice would destroy a literal '<' written in the prose.
        text = html.unescape(text)

    tree = HTMLParser(text)
    for tag in tree.css("script, style, noscript"):
        tag.decompose()

    body = tree.body or tree.root
    if body is None:
        return _collapse(html.unescape(text), normalise=normalise)

    for tag in body.css("br"):
        tag.replace_with("\n")
    for tag in body.css("li"):
        tag.insert_before("\n- ")
    for selector in ("p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "ul", "ol"):
        for tag in body.css(selector):
            tag.insert_after("\n")

    return _collapse(body.text(separator=""), normalise=normalise)


# Characters folded to ASCII. Each one was MEASURED in the landed corpus by
# scripts/measure_punctuation.py (11,813 postings) and is folded because doing so
# changes what a skill regex matches or what a reader sees -- not because it
# looked unfamiliar. Counts as of 2026-12-05; re-run the script to refresh them.
#
#   U+2019  84,922  right single quote  company's, CI's
#   U+2014  29,887  em dash             Senior Engineer - Bangalore
#   U+2013   6,302  en dash             3-5 years
#   U+2022   4,334  bullet              hand-typed list markers
#   U+201C   1,839  left double quote
#   U+201D   1,839  right double quote
#   U+2011     912  non-breaking hyphen back-end, full-stack
#   U+2018     774  left single quote
#   U+25CF     450  black circle        another hand-typed bullet
#   U+2010      90  HYPHEN
#
# The dashes are the load-bearing ones: a posting writing "back-end" with a real
# hyphen character does not match a regex containing an ASCII "-", and that is a
# silent miss in skill extraction rather than a visible error.
#
# U+2011 is the case that settles why NFKC is not enough on its own. It is the
# one dash NFKC decomposes -- and it decomposes to U+2010 HYPHEN, which is still
# not ASCII. 912 occurrences move from one non-ASCII hyphen to another and
# nothing downstream improves. See docs/DECISIONS.md D-027.
#
# Deliberately NOT folded, though they occur often:
#   U+30FB katakana middle dot (1,086) and U+00B7 middle dot (389) -- these
#     separate words INSIDE a word in Japanese and in some Latin orthographies,
#     so mapping either to "-" would corrupt real words.
#   U+3001 / U+3002 ideographic comma and full stop (9,028), U+300C / U+300D
#     corner brackets (216) -- already correct for the language they are in.
#   U+2192 arrow (962), U+20AC euro (992), U+00AE registered (468) -- no effect
#     on matching, so rewriting them would only make the text less faithful.
#   Anything NFKC already handles: U+00A0 (33,275), the full-width forms, U+2122,
#     U+2026. Duplicating those here would be two rules for one job.
_FOLD = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u2032": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u2033": '"',
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u2015": "-",
        "\u2212": "-",
        "\u2022": "-",
        "\u2023": "-",
        "\u25aa": "-",
        "\u25cf": "-",
        "\u00a0": " ",
        "\u2007": " ",
        "\u2009": " ",
        "\u202f": " ",
        "\u200b": "",
        "\u200c": "",
        "\u200d": "",
        "\u00ad": "",
        "\ufeff": "",
    }
)


def _collapse(text: str, *, normalise: bool = True) -> str:
    # NFKC first, for the compatibility decompositions it genuinely performs. It
    # earns its place: of the 30 punctuation characters occurring 50+ times in
    # the corpus it folds 9, including U+00A0 (33,275, the second most common
    # non-ASCII character here), the full-width forms -- which matter because 112
    # postings on these boards are Japanese-language -- U+2122 and U+2026.
    #
    # But NFKC is NOT what folds the punctuation listed above _FOLD, and an
    # earlier version of this comment claimed that it was. It leaves the other 21
    # untouched, and those 21 are the top of the distribution: U+2019 (84,922)
    # and U+2014 (29,887) are the two most common non-ASCII characters in the
    # data and NFKC does nothing to either. Curly quotes and dashes have no
    # compatibility decomposition, so only an explicit table folds them.
    # See docs/DECISIONS.md D-027.
    if normalise:
        text = unicodedata.normalize("NFKC", text)
        text = text.translate(_FOLD)
    text = _WS_RE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    return _BLANKS_RE.sub("\n\n", text).strip()


def redact_pii(text: str) -> tuple[str, int, int]:
    """Replace email addresses and phone numbers. Returns (text, n_email, n_phone).

    Applied to plain text, never to HTML: every false positive we have seen came
    from a digit run inside an HTML attribute, so scanning markup measures the
    markup.
    """
    if not text:
        return "", 0, 0
    text, n_email = EMAIL_RE.subn(EMAIL_PLACEHOLDER, text)
    text, n_phone = PHONE_RE.subn(PHONE_PLACEHOLDER, text)
    return text, n_email, n_phone


def description_to_text(value: str | None) -> str:
    """The full path: HTML -> plain text -> redacted. What staging stores."""
    return redact_pii(html_to_text(value))[0]
