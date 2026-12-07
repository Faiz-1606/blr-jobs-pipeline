"""Tests for settings, and for what the project is allowed to publish.

`tests/test_config.py` exists mainly for the redaction boundary. Everything here
uses a synthetic address; the real one lives only in .env and in a repository
secret, and never in the repo.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from jobpipe.config import PROJECT_URL, VERSION, Politeness, Settings, load_settings
from jobpipe.text import EMAIL_RE

ADDRESS = "someone@example.com"


def settings(email: str = ADDRESS) -> Settings:
    """A Settings with every field filled, so the test says what it tests."""
    return Settings(
        contact_email=email,
        storage_backend="local",
        local_raw_root=Path("data/raw"),
        s3_bucket=None,
        aws_region="ap-south-1",
        duckdb_path=Path("data/warehouse.duckdb"),
        politeness=Politeness(),
    )


# -- the header gets the real address ---------------------------------------


def test_the_header_carries_the_real_address():
    """D-016: a site owner seeing our traffic must be able to reach a human."""
    ua = settings().user_agent
    assert ADDRESS in ua
    assert PROJECT_URL in ua
    assert ua.startswith(f"blr-jobs-pipeline/{VERSION}")


# -- anything we publish does not ------------------------------------------


def test_the_published_form_does_not_carry_the_address():
    """The report is committed and a public repo's Actions logs are world-readable.

    pii_scan.md argues that republishing an address in bulk is how a mailbox
    ends up on spam lists. That argument has to apply to our own address too.
    See D-030.
    """
    published = settings().user_agent_redacted
    assert ADDRESS not in published
    assert "someone" not in published


def test_the_published_form_still_identifies_us():
    """Redaction must not make the report useless as a record of what we sent."""
    published = settings().user_agent_redacted
    assert published.startswith(f"blr-jobs-pipeline/{VERSION}")
    assert PROJECT_URL in published
    # The project URL is the surviving contact channel, and it is a real one:
    # the repository takes issues. So redacting the address does not leave a
    # site owner with no way to reach a human, which is what D-016 requires.
    assert "project URL" in published


def test_the_published_form_is_not_email_shaped():
    """D-033, and the reason it exists.

    This assertion reverses the one that used to live in the test above, which
    kept the domain on the argument that it showed what kind of channel was
    used. Phase 2's publication gate refused this project's own run report over
    exactly that: `f...@example.com` matches an email regex the same way a real
    address does, so every scanner that will ever read this repository has to
    treat the redacted form as a leak. A redaction indistinguishable from the
    thing it redacts buys nothing.

    Scanned with the pipeline's own EMAIL_RE rather than a pattern written here,
    for the reason scan_pii.py gives: a checker with a private copy of the
    pattern measures the checker.
    """
    published = settings().user_agent_redacted
    assert "@" not in published
    assert not EMAIL_RE.search(published)
    assert "example.com" not in published


@pytest.mark.parametrize(
    ("email", "must_not_contain"),
    [
        ("faiz.zameer@example.com", "faiz.zameer"),
        ("a@example.com", "a@example.com"),
        ("verylonglocalpart@example.co.in", "verylonglocalpart"),
    ],
)
def test_no_local_part_survives_redaction(email, must_not_contain):
    assert must_not_contain not in settings(email).user_agent_redacted


def test_an_unset_contact_is_reported_as_unset_not_as_an_address():
    assert "unset" in settings("").user_agent_redacted
    assert "@" not in settings("").user_agent_redacted


# -- the refusal to run anonymously ----------------------------------------


def test_load_settings_refuses_without_a_contact(monkeypatch):
    """D-016. No anonymous traffic, even by accident."""
    monkeypatch.setenv("JOBPIPE_CONTACT_EMAIL", "")
    with pytest.raises(RuntimeError, match="JOBPIPE_CONTACT_EMAIL"):
        load_settings()


def test_an_unrequired_contact_becomes_an_unresolvable_sentinel(monkeypatch):
    """Scripts that make no requests still need to read other settings.

    The sentinel uses the reserved `.invalid` TLD, so if it ever did reach a
    header it could not resolve and could not reach a real mailbox. That is
    deliberate: a plausible-looking fake address would be worse than an
    obviously broken one.
    """
    monkeypatch.setenv("JOBPIPE_CONTACT_EMAIL", "")
    contact = load_settings(require_contact=False).contact_email
    assert contact.endswith(".invalid")


# -- politeness defaults are a promise, so assert them ----------------------


def test_politeness_defaults_match_the_recorded_decision():
    """D-010 and D-024. A silent change to any of these breaks a promise."""
    p = Politeness()
    assert p.requests_per_second == 1.0
    assert p.max_concurrency_per_host == 1
    assert p.timeout_seconds == 30.0
    assert p.connect_timeout_seconds == 10.0
    assert p.min_interval_seconds == 1.0


def test_load_settings_does_not_override_the_recorded_defaults(monkeypatch):
    """The regression this file was written during.

    load_settings used to pass its own literal 20.0 for the read timeout, which
    beat the Politeness default of 30.0 whenever JOBPIPE_TIMEOUT_SECONDS was
    unset -- so the first two collection runs used the value D-024 had already
    rejected, while the code and the decision log both said 30 s. Defaults now
    come from the dataclass, and this asserts they still do.
    """
    # .env must not be read here. .env.example happens to set
    # JOBPIPE_TIMEOUT_SECONDS=30, so a developer's local copy would supply the
    # right answer for the wrong reason and hide exactly the bug under test.
    monkeypatch.setattr("jobpipe.config.load_dotenv", lambda *a, **k: False)
    for name in (
        "JOBPIPE_REQUESTS_PER_SECOND",
        "JOBPIPE_MAX_CONCURRENCY_PER_HOST",
        "JOBPIPE_TIMEOUT_SECONDS",
        "JOBPIPE_CONNECT_TIMEOUT_SECONDS",
        "JOBPIPE_MAX_RETRIES",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JOBPIPE_CONTACT_EMAIL", ADDRESS)

    loaded = load_settings().politeness
    assert loaded == Politeness(), "load_settings diverged from the recorded defaults"


def test_the_environment_can_still_slow_us_down(monkeypatch):
    """.env.example says "Override only to go SLOWER." The override must work."""
    monkeypatch.setenv("JOBPIPE_CONTACT_EMAIL", ADDRESS)
    monkeypatch.setenv("JOBPIPE_REQUESTS_PER_SECOND", "0.5")
    monkeypatch.setenv("JOBPIPE_TIMEOUT_SECONDS", "45")

    p = load_settings().politeness
    assert p.requests_per_second == 0.5
    assert p.min_interval_seconds == 2.0
    assert p.timeout_seconds == 45.0
