"""Greenhouse Job Board API.

GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true

Verified against real responses on 2026-12-04. See docs/sources/greenhouse.md.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from jobpipe.schemas._coerce import NoneToEmptyList, NullableDictList


class GreenhouseLocation(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str | None = None


class GreenhouseDepartment(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: int | None = None
    name: str | None = None
    parent_id: int | None = None


class GreenhouseOffice(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: int | None = None
    name: str | None = None
    # Note: offices[].location is a STRING here, while the top-level `location`
    # is an object with a `name`. Easy to mix up.
    location: str | None = None
    parent_id: int | None = None


class GreenhousePosting(BaseModel):
    model_config = ConfigDict(extra="allow")

    # Required: without these a row is useless to us.
    id: int
    title: str
    absolute_url: str

    # Optional but relied on.
    updated_at: str | None = None
    # `first_published` is what makes left-censoring correctable (D-013): it tells
    # us a posting existed before we started watching.
    first_published: str | None = None
    requisition_id: str | None = None
    company_name: str | None = None
    internal_job_id: int | None = None
    language: str | None = None
    # HTML-ENTITY-ESCAPED HTML, e.g. '&lt;div&gt;'. Needs html.unescape() once,
    # then tag stripping. Absent unless the request sets content=true.
    content: str | None = None
    location: GreenhouseLocation | None = None
    # All three of these arrive as `null` on some boards -- see _coerce.py.
    departments: Annotated[list[GreenhouseDepartment], NoneToEmptyList] = Field(
        default_factory=list
    )
    offices: Annotated[list[GreenhouseOffice], NoneToEmptyList] = Field(default_factory=list)
    # Custom per-company fields. Shape varies wildly between boards, so this stays
    # untyped and is not used by any model.
    metadata: NullableDictList = Field(default_factory=list)

    # Greenhouse exposes NO employment type on this endpoint. Noted here so nobody
    # goes looking for it: employment_type is null for every Greenhouse row.


class GreenhouseBoard(BaseModel):
    """Top-level envelope.

    `meta.total` is the useful part: it lets us verify we received the whole board
    rather than assuming it, which is what turns 'the board looks smaller today'
    into a detectable `partial` fetch instead of a fake mass closure.
    """

    model_config = ConfigDict(extra="allow")
    jobs: list[GreenhousePosting]
    meta: dict = Field(default_factory=dict)

    @property
    def declared_total(self) -> int | None:
        total = self.meta.get("total")
        return total if isinstance(total, int) else None
