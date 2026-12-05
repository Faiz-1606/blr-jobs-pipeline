"""Pydantic models for each source's response shape.

These are not a transformation layer -- renaming and cleaning happens in dbt
staging. Their only job is to catch *schema drift*: if a source renames a field
or stops sending one we depend on, we want to know on the day it happens rather
than three weeks later when a mart quietly goes empty.

Two rules, both from the brief:
  * Extra fields are ALLOWED and logged. A source adding a field is normal and
    must never break a fetch; but it is worth recording, because it is sometimes
    the first sign of a deprecation.
  * A missing required field is a problem, recorded on the fetch run.
"""

from jobpipe.schemas.ashby import AshbyBoard, AshbyPosting
from jobpipe.schemas.greenhouse import GreenhouseBoard, GreenhousePosting
from jobpipe.schemas.lever import LeverPosting

__all__ = [
    "AshbyBoard",
    "AshbyPosting",
    "GreenhouseBoard",
    "GreenhousePosting",
    "LeverPosting",
]
