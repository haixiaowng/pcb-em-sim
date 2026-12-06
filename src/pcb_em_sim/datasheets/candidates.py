"""The :class:`Candidate` record and the confidence model shared by the pattern extractors.

Confidence (0..1) follows the report's ordering *exact table cell > labelled line > free text*:

=====================  ======  ===========================================================================
method                 base    meaning
=====================  ======  ===========================================================================
``table``              0.90    number in a MIN/TYP/MAX/VALUE column of a parameter table, unit in the row
``labelled_line``      0.80    a short line or bullet with the parameter label and one quantity
``free_text``          0.65    a quantity next to a parameter keyword in running text
``llm_cited``          0.60    proposed by the optional LLM layer, citation verified against the page text
=====================  ======  ===========================================================================

Adjustments: label recognised only by its symbol (``fSW``) -0.05; unit taken from a neighbouring row (merged
cell) -0.10; a fallback column (e.g. MAX when there is no TYP) -0.05. Agreement of the same value on other
pages adds +0.05 per page (at most +0.10); a strong conflicting value for the same part and parameter
subtracts 0.15. The default acceptance threshold is 0.8: table values are accepted, labelled lines need
support from a second page or are accepted at exactly the threshold, free-text values need review.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .layout import BBox

BASE_CONFIDENCE = {"table": 0.90, "labelled_line": 0.80, "free_text": 0.65, "llm_cited": 0.60}
SYMBOL_ONLY_PENALTY = 0.05
UNIT_INFERRED_PENALTY = 0.10
FALLBACK_COLUMN_PENALTY = 0.05
AGREEMENT_BONUS = 0.05
AGREEMENT_MAX = 0.10
CONFLICT_PENALTY = 0.15
METHOD_RANK = {"table": 3, "labelled_line": 2, "free_text": 1, "llm_cited": 0, "user": -1}


@dataclass
class Candidate:
    """One extracted value with its provenance, before selection."""

    parameter: str
    value: float
    unit: str
    page: int
    bbox: BBox
    text: str
    method: str
    base_confidence: float
    tags: tuple[str, ...] = ()  # part / variant names stated with the value (empty = the whole datasheet)
    section: str | None = None
    column: str | None = None
    value_bbox: BBox | None = None
    notes: list[str] = field(default_factory=list)
    confidence: float = 0.0
    key: int = 0  # running id inside one file

    @property
    def rank(self) -> int:
        return METHOD_RANK.get(self.method, 0)
