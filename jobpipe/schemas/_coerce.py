"""Coercions for shapes the APIs actually send.

`NullableList` exists because of a real bug. Greenhouse sends `"metadata": null`
-- not `[]` -- on boards that define no custom fields. The schema was written
against Groww's board, which happens to populate `metadata`, so it declared a
plain `list[dict]`. On the first full run that rejected EVERY posting on eight
boards (Stripe: 756/757 invalid, Figma 136, AlphaSense 163...). The fetches were
correctly recorded `partial` rather than `success`, so nothing silently closed,
but the data was unusable.

The lesson generalises: for any JSON API, an absent collection may arrive as
`null`, `[]`, or not at all, and the one board you developed against will show
you only one of the three.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BeforeValidator


def _none_to_empty_list(value: Any) -> Any:
    return [] if value is None else value


def _none_to_empty_str(value: Any) -> Any:
    return "" if value is None else value


# Applied to a field's OWN list type rather than replacing it, e.g.
# `Annotated[list[GreenhouseOffice], NoneToEmptyList]`. An earlier version aliased
# the whole annotation to a bare `list`, which tolerated the null but quietly
# turned the typed sub-models back into plain dicts; a test asserting
# `offices[0].location` caught it.
NoneToEmptyList = BeforeValidator(_none_to_empty_list)

NullableDictList = Annotated[list[dict], NoneToEmptyList]
NullableStrList = Annotated[list[str], NoneToEmptyList]
NullableStr = Annotated[str, BeforeValidator(_none_to_empty_str)]
