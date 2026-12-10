from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

EvidenceType = Literal["verified", "inferred", "estimated", "unknown"]


@dataclass(frozen=True)
class PageSnapshotInput:
    fetched_page_id: int | None
    page_category: str
    url: str
    title: str | None
    meta_description: str | None
    text_content: str
    html_snapshot: str


@dataclass(frozen=True)
class EvidenceDraft:
    fetched_page_id: int | None
    signal_category: str
    signal_key: str
    signal_value: str
    confidence: Decimal
    source_url: str
    page_category: str
    evidence_snippet: str
    evidence_type: EvidenceType = "verified"