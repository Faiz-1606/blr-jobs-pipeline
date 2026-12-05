"""Lever Postings API.

GET https://api.lever.co/v0/postings/{site}?mode=json[&limit=&skip=]

The response is a BARE JSON ARRAY, not an object -- there is no envelope and no
total count, so completeness has to be inferred from pagination.

Verified against real responses on 2026-12-04. See docs/sources/lever.md.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from jobpipe.schemas._coerce import NoneToEmptyList, NullableStrList


class LeverCategories(BaseModel):
    model_config = ConfigDict(extra="allow")
    commitment: str | None = None  # this is the employment type, e.g. 'full time'
    department: str | None = None
    location: str | None = None
    team: str | None = None
    allLocations: NullableStrList = Field(default_factory=list)  # noqa: N815


class LeverListSection(BaseModel):
    model_config = ConfigDict(extra="allow")
    text: str | None = None
    content: str | None = None


class LeverPosting(BaseModel):
    model_config = ConfigDict(extra="allow")

    # Required.
    id: str
    # THE TITLE IS `text`, NOT `title`. Lever has no `title` field at all. This is
    # the single easiest field mapping to get wrong in this project.
    text: str
    hostedUrl: str  # noqa: N815

    # Optional but relied on.
    applyUrl: str | None = None  # noqa: N815
    # Epoch MILLISECONDS, not seconds and not ISO-8601. 1787308401605.
    createdAt: int | None = None  # noqa: N815
    categories: LeverCategories | None = None
    country: str | None = None
    workplaceType: str | None = None  # noqa: N815
    # Lever gives us plain text for free, so we do not have to strip HTML here.
    # `descriptionPlain` is the opening; `descriptionBodyPlain` is the body; the
    # full posting a human sees is description + lists + additional.
    description: str | None = None
    descriptionPlain: str | None = None  # noqa: N815
    descriptionBody: str | None = None  # noqa: N815
    descriptionBodyPlain: str | None = None  # noqa: N815
    opening: str | None = None
    openingPlain: str | None = None  # noqa: N815
    additional: str | None = None
    additionalPlain: str | None = None  # noqa: N815
    lists: Annotated[list[LeverListSection], NoneToEmptyList] = Field(default_factory=list)
