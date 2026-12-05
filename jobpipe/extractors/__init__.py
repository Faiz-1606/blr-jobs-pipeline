"""One extractor module per ATS, registered here.

The registry is what the CLI dispatches on, keyed by the `ats` column in
dbt/seeds/companies.csv. Adding a source means adding a module and one line here.
"""

from __future__ import annotations

from dataclasses import dataclass

from jobpipe.extractors import ashby, greenhouse, lever
from jobpipe.extractors.base import (
    Company,
    ExtractorFn,
    ExtractResult,
    load_companies,
    run_extraction,
)


@dataclass(frozen=True)
class Source:
    name: str
    fn: ExtractorFn
    parser_version: str


REGISTRY: dict[str, Source] = {
    "greenhouse": Source("greenhouse", greenhouse.extract, greenhouse.PARSER_VERSION),
    "lever": Source("lever", lever.extract, lever.PARSER_VERSION),
    "ashby": Source("ashby", ashby.extract, ashby.PARSER_VERSION),
    # careers_page is registered in Phase 3, when the Playwright scrapers exist.
}

__all__ = [
    "REGISTRY",
    "Company",
    "ExtractResult",
    "ExtractorFn",
    "Source",
    "load_companies",
    "run_extraction",
]
