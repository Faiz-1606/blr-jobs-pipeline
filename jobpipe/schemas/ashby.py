"""Ashby Posting API.

GET https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true

Richest of the three: gives a structured postal address, both HTML and plain
description, an explicit publish timestamp and a compensation object.

Verified against real responses on 2026-12-04. See docs/sources/ashby.md.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from jobpipe.schemas._coerce import NullableDictList


class AshbyPostalAddress(BaseModel):
    model_config = ConfigDict(extra="allow")
    addressLocality: str | None = None  # noqa: N815  -- e.g. 'Bangalore'
    addressRegion: str | None = None  # noqa: N815  -- e.g. 'Karnataka'
    addressCountry: str | None = None  # noqa: N815  -- e.g. 'India'
    postalCode: str | None = None  # noqa: N815
    streetAddress: str | None = None  # noqa: N815  -- an OFFICE address, not personal


class AshbyAddress(BaseModel):
    model_config = ConfigDict(extra="allow")
    postalAddress: AshbyPostalAddress | None = None  # noqa: N815


class AshbyPosting(BaseModel):
    model_config = ConfigDict(extra="allow")

    # Required.
    id: str
    title: str
    jobUrl: str  # noqa: N815

    # Optional but relied on.
    applyUrl: str | None = None  # noqa: N815
    department: str | None = None
    team: str | None = None
    employmentType: str | None = None  # noqa: N815  -- e.g. 'FullTime'
    # Free text, often a building name: 'SpotDraft HQ, Bengaluru'. The structured
    # `address.postalAddress.addressLocality` is usually the cleaner signal.
    location: str | None = None
    secondaryLocations: NullableDictList = Field(default_factory=list)  # noqa: N815
    publishedAt: str | None = None  # noqa: N815  -- ISO-8601, used for left-censoring
    isListed: bool | None = None  # noqa: N815
    isRemote: bool | None = None  # noqa: N815
    workplaceType: str | None = None  # noqa: N815  -- e.g. 'OnSite'
    address: AshbyAddress | None = None
    descriptionHtml: str | None = None  # noqa: N815  -- real HTML, NOT entity-escaped
    descriptionPlain: str | None = None  # noqa: N815
    compensation: dict | None = None
    shouldDisplayCompensationOnJobPostings: bool | None = None  # noqa: N815


class AshbyBoard(BaseModel):
    model_config = ConfigDict(extra="allow")
    jobs: list[AshbyPosting]
    apiVersion: str | int | None = None  # noqa: N815  -- 1 at time of writing
