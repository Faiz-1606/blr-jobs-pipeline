"""Schema tests against real captured responses.

The point of these is field *mapping*, not pydantic. Every assertion here is a
place where the obvious guess is wrong, and where getting it wrong would produce
a pipeline that runs cleanly and emits garbage.
"""

from __future__ import annotations

import html
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from jobpipe.extractors.base import ExtractResult, validate_postings
from jobpipe.schemas.ashby import AshbyPosting
from jobpipe.schemas.greenhouse import GreenhouseBoard, GreenhousePosting
from jobpipe.schemas.lever import LeverPosting

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


# -- Greenhouse --------------------------------------------------------------


def test_greenhouse_real_board_validates():
    board = GreenhouseBoard.model_validate(load("greenhouse_groww.json"))
    assert len(board.jobs) == 3
    assert all(j.id and j.title and j.absolute_url for j in board.jobs)


def test_greenhouse_content_is_entity_escaped_html_not_html():
    """`content` arrives escaped ONCE: '&lt;div&gt;', not '<div>'.

    Stripping tags without unescaping first leaves the entire description intact
    as one blob of escaped markup, and every skill regex then matches against
    HTML attribute values.
    """
    board = GreenhouseBoard.model_validate(load("greenhouse_groww.json"))
    content = next(j.content for j in board.jobs if j.content)
    assert "&lt;" in content
    assert "<div>" not in content
    once = html.unescape(content)
    assert "<div>" in once
    # Unescaping twice must not be needed -- if it were, real '<' in the text
    # would be destroyed.
    assert html.unescape(once) == once or "&" in content


def test_greenhouse_location_is_an_object_but_offices_location_is_a_string():
    board = GreenhouseBoard.model_validate(load("greenhouse_groww.json"))
    job = board.jobs[0]
    assert job.location is not None
    assert isinstance(job.location.name, str)
    if job.offices:
        assert isinstance(job.offices[0].location, str)


def test_greenhouse_has_a_published_date_for_left_censoring():
    """Without this, every posting open before collection started biases days_open."""
    board = GreenhouseBoard.model_validate(load("greenhouse_groww.json"))
    assert any(j.first_published for j in board.jobs)
    stamp = next(j.first_published for j in board.jobs if j.first_published)
    assert datetime.fromisoformat(stamp).tzinfo is not None


def test_greenhouse_exposes_no_employment_type():
    """Documented absence, so nobody goes hunting for it in staging."""
    raw = load("greenhouse_groww.json")["jobs"][0]
    assert not {k for k in raw if "employment" in k.lower() or "commitment" in k.lower()}


def test_greenhouse_meta_total_gives_a_completeness_check():
    board = GreenhouseBoard.model_validate(load("greenhouse_groww.json"))
    # The fixture is trimmed to 3 of 9, so total and length deliberately disagree.
    assert board.declared_total is not None
    assert board.declared_total != len(board.jobs)


# -- Lever -------------------------------------------------------------------


def test_lever_title_lives_under_text_not_title():
    """Lever has no `title` key at all. This is the easiest mapping to get wrong."""
    raw = load("lever_cred.json")
    assert "title" not in raw[0]
    posting = LeverPosting.model_validate(raw[0])
    assert posting.text


def test_lever_created_at_is_epoch_milliseconds():
    posting = LeverPosting.model_validate(load("lever_cred.json")[0])
    assert posting.createdAt is not None
    # Divided by 1000 it lands in a plausible year; taken as seconds it is a
    # 50,000-year timestamp that datetime cannot even represent on Windows.
    assert posting.createdAt > 1_000_000_000_000  # ms scale, not seconds
    as_ms = datetime.fromtimestamp(posting.createdAt / 1000, tz=UTC)
    assert 2015 < as_ms.year < 2100


def test_lever_employment_type_is_categories_commitment():
    posting = LeverPosting.model_validate(load("lever_cred.json")[0])
    assert posting.categories is not None
    assert posting.categories.commitment


def test_lever_gives_plain_text_so_we_need_no_html_stripping():
    posting = LeverPosting.model_validate(load("lever_cred.json")[0])
    assert posting.descriptionPlain is not None
    assert "<div>" not in posting.descriptionPlain
    assert "<div>" in (posting.description or "")


def test_lever_locations_arrive_lowercased():
    """Real values: 'bengaluru', 'tamil nadu'. Location matching must be
    case-insensitive or every Lever row misses."""
    raw = load("lever_cred.json")
    locs = [LeverPosting.model_validate(r).categories.location for r in raw]
    assert any(loc and loc.islower() and loc != loc.title() for loc in locs)


# -- Ashby -------------------------------------------------------------------


def test_ashby_real_board_validates():
    raw = load("ashby_spotdraft.json")
    postings = [AshbyPosting.model_validate(j) for j in raw["jobs"]]
    assert len(postings) == 3


def test_ashby_gives_a_structured_postal_address():
    """The cleanest city signal of the three sources: addressLocality is
    'Bangalore' even when the display location says 'SpotDraft HQ, Bengaluru'."""
    raw = load("ashby_spotdraft.json")
    postings = [AshbyPosting.model_validate(j) for j in raw["jobs"]]
    with_addr = [p for p in postings if p.address and p.address.postalAddress]
    assert with_addr
    pa = with_addr[0].address.postalAddress
    assert pa.addressCountry or pa.addressLocality


def test_ashby_description_html_is_real_html_not_escaped():
    """Opposite of Greenhouse. Unescaping this one would be a no-op at best."""
    raw = load("ashby_spotdraft.json")
    postings = [AshbyPosting.model_validate(j) for j in raw["jobs"]]
    desc = next(p.descriptionHtml for p in postings if p.descriptionHtml)
    assert "<p" in desc or "<div" in desc
    assert "&lt;p" not in desc


# -- drift and invalid rows --------------------------------------------------


def test_malformed_board_counts_invalid_rows_without_crashing():
    raw = load("greenhouse_malformed.json")["jobs"]
    result = ExtractResult()
    valid = validate_postings(GreenhousePosting, raw, result)
    # 5 rows: two are missing a required field.
    assert len(valid) == 3
    assert result.n_invalid == 2


def test_unknown_fields_are_allowed_but_recorded():
    raw = load("greenhouse_malformed.json")["jobs"]
    result = ExtractResult()
    validate_postings(GreenhousePosting, raw, result)
    assert "brand_new_field_2027" in result.unknown_fields


def test_one_bad_row_does_not_discard_the_good_ones():
    """A board is not all-or-nothing: losing a company's whole day because one
    posting lacked a URL would be worse than losing the posting."""
    raw = load("greenhouse_malformed.json")["jobs"]
    result = ExtractResult()
    valid = validate_postings(GreenhousePosting, raw, result)
    assert [v.title for v in valid if v.title] == [
        "Valid Posting",
        "Coercible Id",
        "Future Field",
    ]


@pytest.mark.parametrize(
    ("name", "model", "key"),
    [
        ("greenhouse_groww.json", GreenhousePosting, "jobs"),
        ("ashby_spotdraft.json", AshbyPosting, "jobs"),
    ],
)
def test_real_fixtures_produce_no_validation_failures(name, model, key):
    result = ExtractResult()
    validate_postings(model, load(name)[key], result)
    assert result.n_invalid == 0


def test_real_lever_fixture_produces_no_validation_failures():
    result = ExtractResult()
    validate_postings(LeverPosting, load("lever_cred.json"), result)
    assert result.n_invalid == 0


# -- regression: null collections (the bug that broke eight boards) ----------


def test_yugabyte_fixture_has_null_metadata():
    """Guards the fixture itself. If a future recapture picks a board that
    populates `metadata`, this regression test would silently stop testing
    anything, so assert the fixture still contains the shape we care about."""
    raw = load("greenhouse_yugabyte.json")["jobs"]
    assert any(j.get("metadata", "missing") is None for j in raw)


def test_null_metadata_does_not_reject_the_posting():
    """The real bug: Greenhouse sends `"metadata": null` on boards with no custom
    fields. A plain `list[dict]` rejected it, which invalidated EVERY posting on
    Stripe (756), AlphaSense (163), Grafana (137), Figma (136), Harness (68),
    Starburst (35), Yugabyte (19) and Observe.AI (10) on the first full run."""
    result = ExtractResult()
    valid = validate_postings(GreenhousePosting, load("greenhouse_yugabyte.json")["jobs"], result)
    assert result.n_invalid == 0
    assert len(valid) == 3
    # null is normalised to an empty list, so downstream code never sees None.
    assert all(v.metadata == [] for v in valid)


@pytest.mark.parametrize("field", ["metadata", "departments", "offices"])
def test_any_greenhouse_collection_may_arrive_as_null(field):
    """`metadata` is the one we were bitten by; there is no reason to believe the
    others are safe, so all three tolerate null."""
    posting = {
        "id": 1,
        "title": "Data Engineer",
        "absolute_url": "https://x.test/1",
        field: None,
    }
    obj = GreenhousePosting.model_validate(posting)
    assert getattr(obj, field) == []


def test_lever_null_collections_are_tolerated():
    posting = {
        "id": "abc",
        "text": "Data Engineer",
        "hostedUrl": "https://jobs.lever.co/x/abc",
        "lists": None,
        "categories": {"location": "bengaluru", "allLocations": None},
    }
    obj = LeverPosting.model_validate(posting)
    assert obj.lists == []
    assert obj.categories.allLocations == []


def test_ashby_null_secondary_locations_is_tolerated():
    obj = AshbyPosting.model_validate(
        {
            "id": "abc",
            "title": "Data Engineer",
            "jobUrl": "https://jobs.ashbyhq.com/x/abc",
            "secondaryLocations": None,
        }
    )
    assert obj.secondaryLocations == []


def test_every_landed_board_validates_after_the_fix():
    """Re-parses the real raw files from the first full run, which is the point of
    an immutable landing zone: the parser bug is fixed and history is recovered
    without refetching anything (D-002).

    Skipped when no raw data is present, so a fresh clone still gets a green suite.
    """
    import gzip

    raw_root = Path(__file__).parent.parent / "data" / "raw"
    boards = sorted(raw_root.glob("source=greenhouse/company=*/**/page-0001.json.gz"))
    if not boards:
        pytest.skip("no local raw data; run `jobpipe extract` first")

    bad: list[str] = []
    for path in boards:
        company = next(p.split("=")[1] for p in path.parts if p.startswith("company="))
        payload = json.loads(gzip.decompress(path.read_bytes()))
        result = ExtractResult()
        validate_postings(GreenhousePosting, payload.get("jobs", []), result)
        if result.n_invalid:
            bad.append(f"{company}: {result.n_invalid} invalid")
    assert not bad, f"boards still failing validation: {bad}"
