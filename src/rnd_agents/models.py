from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, HttpUrl, computed_field


class SourceKind(StrEnum):
    REQUIRED = "required"
    OPTIONAL = "optional"


class SourceConfig(BaseModel):
    id: str
    name: str
    url: HttpUrl
    kind: SourceKind = SourceKind.REQUIRED
    enabled: bool = True
    max_items: int = 20
    keywords: list[str] = Field(default_factory=list)
    include_url_contains: list[str] = Field(default_factory=list)
    exclude_title_contains: list[str] = Field(default_factory=list)


class RawListing(BaseModel):
    source_id: str
    source_name: str
    title: str
    url: str
    published_at: date | None = None
    snippet: str = ""
    raw: dict[str, Any] = Field(default_factory=dict)


class ResearchOpportunity(BaseModel):
    source_id: str
    source_name: str
    title: str
    url: str
    is_relevant: bool = True
    confidence: float = 0.0
    published_at: date | None = None
    agency: str | None = None
    ministry: str | None = None
    institution: str | None = None
    program: str | None = None
    application_start: date | None = None
    deadline: date | None = None
    budget: str | None = None
    research_period: str | None = None
    importance: str | None = None
    status: str | None = None
    summary: str = ""
    keywords: list[str] = Field(default_factory=list)
    notes: str = ""
    rejection_reason: str | None = None
    evidence: str = ""
    discovered_at: datetime = Field(default_factory=datetime.now)

    @computed_field
    @property
    def fingerprint(self) -> str:
        return f"{self.source_id}:{normalize_key(self.title)}"


class ExistingNotionItem(BaseModel):
    page_id: str
    title: str
    url: str | None = None


class DuplicateDecision(BaseModel):
    opportunity: ResearchOpportunity
    is_duplicate: bool
    reason: str
    matched_page_id: str | None = None
    score: float = 0.0


class WorkflowReport(BaseModel):
    scanned_sources: int = 0
    raw_items: int = 0
    extracted_items: int = 0
    duplicates: int = 0
    created_pages: int = 0
    updated_pages: int = 0
    errors: list[str] = Field(default_factory=list)


def normalize_key(value: str | None) -> str:
    if not value:
        return ""
    return "".join(ch.lower() for ch in value.strip() if ch.isalnum())
