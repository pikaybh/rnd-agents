from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import date
from typing import Any, TypedDict, cast

import httpx
from bs4 import BeautifulSoup
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field, SecretStr

from rnd_agents.attachments import AttachmentText, fetch_attachment_texts
from rnd_agents.crawler import extract_date
from rnd_agents.models import RawListing, ResearchOpportunity
from rnd_agents.notion_store import NotionStore
from rnd_agents.settings import Settings

logger = logging.getLogger(__name__)


class DetailPayload(TypedDict):
    text: str
    attachments: list[AttachmentText]


class ExtractedOpportunity(BaseModel):
    is_relevant: bool = Field(description="True only when this is a concrete R&D/project/funding notice.")
    confidence: float = Field(ge=0, le=1, description="Confidence in the relevance and extraction quality.")
    rejection_reason: str | None = Field(
        default=None,
        description="Why this item should not be saved, if irrelevant.",
    )
    title: str = Field(
        description="Clean Korean announcement title without source prefixes or duplicated fragments."
    )
    ministry: str | None = Field(default=None, description="Government ministry, e.g. 국토교통부.")
    institution: str | None = Field(
        default=None,
        description="Managing/funding agency or announcing institution.",
    )
    agency: str | None = Field(
        default=None,
        description="Human-readable agency if different from ministry/institution.",
    )
    program: str | None = Field(default=None, description="Program name, if distinct from title.")
    application_start: date | None = Field(default=None, description="Application/submission start date.")
    deadline: date | None = Field(default=None, description="Application deadline.")
    budget: str | None = Field(default=None, description="Budget or funding amount if present.")
    research_period: str | None = Field(
        default=None,
        description="Research/project period as written in the notice.",
    )
    importance: str | None = Field(
        default=None,
        description="One of the Notion importance options if clearly applicable.",
    )
    status: str | None = Field(default=None, description="One of the Notion status options.")
    summary: str = Field(
        default="",
        description="2-4 sentence Korean summary focused on the research opportunity.",
    )
    keywords: list[str] = Field(default_factory=list, description="3 to 8 useful Korean keywords.")
    notes: str = Field(default="", description="Concise evidence and caveats for Notion notes.")
    title_evidence: str | None = None
    ministry_evidence: str | None = None
    institution_evidence: str | None = None
    application_start_evidence: str | None = None
    deadline_evidence: str | None = None
    budget_evidence: str | None = None
    research_period_evidence: str | None = None
    status_evidence: str | None = None


class OpportunityExtractor:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.schema_context = self._load_schema_context()
        self._semaphore = asyncio.Semaphore(settings.concurrency)
        self._llm: Any = None
        if settings.openai_api_key:
            self._llm = ChatOpenAI(
                model=settings.openai_model,
                api_key=SecretStr(settings.openai_api_key),
                temperature=0,
            ).with_structured_output(ExtractedOpportunity)

    async def extract_many(self, listings: list[RawListing]) -> list[ResearchOpportunity]:
        return await asyncio.gather(*(self._extract_bounded(item) for item in listings))

    async def _extract_bounded(self, listing: RawListing) -> ResearchOpportunity:
        async with self._semaphore:
            try:
                logger.info("Extracting listing title=%s source=%s", listing.title, listing.source_name)
                return await asyncio.wait_for(
                    self.extract(listing),
                    timeout=self.settings.extraction_timeout_seconds,
                )
            except TimeoutError:
                logger.warning("Extraction timed out title=%s", listing.title)
                return self._failed_extraction(listing, reason="항목별 추출 제한 시간 초과")

    async def extract(self, listing: RawListing) -> ResearchOpportunity:
        detail = await self._fetch_detail(listing)
        detail_text = detail["text"]
        attachment_texts = detail["attachments"]
        logger.info(
            "Fetched detail title=%s detail_chars=%d attachments=%d attachment_chars=%d",
            listing.title,
            len(detail_text),
            len(attachment_texts),
            sum(len(attachment.text) for attachment in attachment_texts),
        )
        source_corpus = build_source_corpus(listing, detail_text, attachment_texts)
        if not self._llm:
            return self._failed_extraction(
                listing,
                detail_text,
                "OPENAI_API_KEY가 없어 LLM 검토를 수행하지 않음",
            )

        prompt = (
            "너는 한국 R&D/연구과제 공고를 검토해 Notion DB에 입력 가능한 구조로 정리하는 에이전트다.\n"
            "반드시 공고 본문 근거에 기반해 판단한다. 단순 메뉴, FAQ, 행사 알림, 채용, 일반 안내는 "
            "is_relevant=false로 둔다. 연구용역 입찰/정책연구/신규 R&D 과제/기술수요조사/지원사업은 "
            "저장 후보로 볼 수 있다.\n"
            "날짜/금액/기관은 본문에 없으면 추측하지 말고 null로 둔다.\n"
            "Status와 중요도는 아래 Notion 옵션 중 하나만 사용한다. 맞는 값이 불명확하면 null로 둔다.\n"
            "부처명/공고기관명은 Notion 옵션 존재 여부와 무관하게 본문에 나온 실제 명칭을 그대로 추출한다. "
            "문자열 'null', '없음', 'N/A'를 절대 출력하지 말고 실제 null을 사용한다.\n\n"
            "공고명, 부처명, 공고기관명, 접수일, 마감일, 공고금액, 연구기간, Status에는 반드시 "
            "각 evidence 필드에 원문에서 그대로 복사한 짧은 근거 문장을 넣는다. "
            "근거 문장을 찾지 못한 필드는 null로 둔다.\n\n"
            "첨부파일의 공식 공고문/사업안내서가 있으면 상세 HTML보다 첨부파일을 우선한다. "
            "특히 공고금액이 상세 HTML에 0억원으로 나오지만 첨부 공고문에 세부과제별 "
            "정부지원연구개발비가 있으면 0억원을 쓰지 말고 세부 금액을 요약한다. "
            "여러 세부과제 금액이 있으면 모두 보존한다.\n\n"
            f"[Notion DB schema/options]\n{self.schema_context}\n\n"
            f"출처: {listing.source_name}\n"
            f"제목: {listing.title}\n"
            f"URL: {listing.url}\n"
            f"게시일 후보: {listing.published_at}\n"
            f"목록 주변 텍스트: {listing.snippet[:2000]}\n\n"
            f"[상세 페이지 및 첨부파일 본문]\n{source_corpus[:12000]}"
        )
        try:
            extracted = cast(ExtractedOpportunity, await self._llm.ainvoke(prompt))
        except Exception:
            logger.exception("LLM extraction failed title=%s", listing.title)
            return self._failed_extraction(listing, detail_text, "LLM 추출 실패")

        verified = EvidenceVerifier(source_corpus).verify(
            ResearchOpportunity(
                source_id=listing.source_id,
                source_name=listing.source_name,
                is_relevant=extracted.is_relevant,
                confidence=extracted.confidence,
                rejection_reason=extracted.rejection_reason,
                title=extracted.title or listing.title,
                url=listing.url,
                published_at=listing.published_at,
                agency=extracted.agency,
                ministry=extracted.ministry,
                institution=extracted.institution,
                program=extracted.program,
                application_start=extracted.application_start,
                deadline=extracted.deadline,
                budget=extracted.budget,
                research_period=extracted.research_period,
                importance=extracted.importance,
                status=extracted.status,
                summary=extracted.summary,
                keywords=extracted.keywords,
                notes=extracted.notes,
                evidence=json.dumps(
                    {
                        "listing": listing.model_dump(mode="json"),
                        "detail_excerpt": detail_text[:4000],
                        "attachments": [
                            {
                                "filename": attachment.filename,
                                "url": attachment.url,
                                "text_excerpt": attachment.text[:4000],
                                "error": attachment.error,
                            }
                            for attachment in attachment_texts
                        ],
                        "field_evidence": {
                            "title": extracted.title_evidence,
                            "ministry": extracted.ministry_evidence,
                            "institution": extracted.institution_evidence,
                            "application_start": extracted.application_start_evidence,
                            "deadline": extracted.deadline_evidence,
                            "budget": extracted.budget_evidence,
                            "research_period": extracted.research_period_evidence,
                            "status": extracted.status_evidence,
                        },
                    },
                    ensure_ascii=False,
                ),
            ),
            extracted,
        )
        logger.info(
            "Extraction reviewed title=%s relevant=%s confidence=%.2f "
            "deadline=%s budget=%s research_period=%s",
            verified.title,
            verified.is_relevant,
            verified.confidence,
            verified.deadline,
            bool(verified.budget),
            verified.research_period,
        )
        return verified

    async def _fetch_detail(self, listing: RawListing) -> DetailPayload:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "KHTML, like Gecko) Chrome/126.0 Safari/537.36"
            ),
            "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.7,en;q=0.6",
        }
        try:
            async with httpx.AsyncClient(
                follow_redirects=True,
                timeout=self.settings.request_timeout_seconds,
            ) as client:
                response = await client.get(listing.url, headers=headers)
                response.raise_for_status()
        except Exception:
            return {"text": listing.snippet, "attachments": []}

        soup = BeautifulSoup(response.text, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg", "nav", "header", "footer"]):
            tag.decompose()
        text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()
        attachments = await fetch_attachment_texts(
            listing.url,
            response.text,
            timeout=self.settings.request_timeout_seconds,
        )
        return {"text": text or listing.snippet, "attachments": attachments}

    def _load_schema_context(self) -> str:
        try:
            store = NotionStore(self.settings)
            props = store.database_properties()
        except Exception:
            return "Notion schema unavailable."

        lines: list[str] = []
        for name, config in props.items():
            prop_type = config.get("type")
            line = f"- {name}: {prop_type}"
            options = config.get(prop_type, {}).get("options", []) if prop_type else []
            option_names = [option.get("name") for option in options if option.get("name")]
            if option_names:
                line += f" options={option_names}"
            lines.append(line)
        return "\n".join(lines)

    def _failed_extraction(
        self,
        listing: RawListing,
        detail_text: str = "",
        reason: str = "LLM 검토 실패",
    ) -> ResearchOpportunity:
        return normalize_opportunity(
            ResearchOpportunity(
                source_id=listing.source_id,
                source_name=listing.source_name,
                title=listing.title,
                url=listing.url,
                is_relevant=False,
                confidence=0,
                rejection_reason=reason,
                published_at=listing.published_at,
                summary="",
                keywords=[],
                notes=reason,
                evidence=json.dumps(
                    {
                        "listing": listing.model_dump(mode="json"),
                        "detail_excerpt": detail_text[:4000],
                    },
                    ensure_ascii=False,
                ),
            )
        )


def infer_agency(source_name: str, text: str) -> str | None:
    agencies = [
        "국토교통부",
        "과학기술정보통신부",
        "산업통상자원부",
        "행정안전부",
        "중소벤처기업부",
        "한국연구재단",
        "국토교통과학기술진흥원",
        "서울대학교",
    ]
    for agency in agencies:
        if agency in text or agency in source_name:
            return agency
    return source_name


def infer_ministry(text: str) -> str | None:
    ministries = [
        "국토교통부",
        "과학기술정보통신부",
        "산업통상자원부",
        "행정안전부",
        "중소벤처기업부",
        "교육부",
        "환경부",
        "농림축산식품부",
        "국방부",
    ]
    for ministry in ministries:
        if ministry in text:
            return ministry
    return None


def normalize_opportunity(item: ResearchOpportunity) -> ResearchOpportunity:
    agency = clean_optional(item.agency)
    ministry = clean_optional(item.ministry)
    institution = clean_optional(item.institution)
    budget = clean_optional(item.budget)
    research_period = clean_optional(item.research_period)
    importance = clean_optional(item.importance)
    status = clean_optional(item.status)

    if not ministry and agency and agency.endswith("부"):
        ministry = agency
    if not institution and agency and not agency.endswith("부"):
        institution = agency
    if not status:
        status = infer_status(item.deadline)

    notes = clean_notes(item.notes)
    return item.model_copy(
        update={
            "agency": agency,
            "ministry": ministry,
            "institution": institution,
            "budget": budget,
            "research_period": research_period,
            "importance": importance,
            "status": status,
            "notes": notes,
        }
    )


class EvidenceVerifier:
    critical_fields = {
        "ministry": "ministry_evidence",
        "institution": "institution_evidence",
        "application_start": "application_start_evidence",
        "deadline": "deadline_evidence",
        "budget": "budget_evidence",
        "research_period": "research_period_evidence",
        "status": "status_evidence",
    }

    def __init__(self, source_corpus: str) -> None:
        self.source_corpus = source_corpus
        self.normalized_corpus = normalize_for_evidence(source_corpus)

    def verify(
        self,
        item: ResearchOpportunity,
        extracted: ExtractedOpportunity,
    ) -> ResearchOpportunity:
        item = normalize_opportunity(item)
        updates: dict[str, Any] = {}
        missing: list[str] = []
        for field_name, evidence_name in self.critical_fields.items():
            value = getattr(item, field_name)
            if value in (None, "", []):
                continue
            evidence = clean_optional(cast(str | None, getattr(extracted, evidence_name)))
            if not evidence or not self.has_evidence(evidence):
                updates[field_name] = None
                missing.append(field_name)

        if missing:
            logger.info("Evidence verifier cleared fields=%s title=%s", missing, item.title)
            existing_notes = item.notes.strip()
            verifier_note = "근거 미확인으로 공란 처리: " + ", ".join(missing)
            updates["notes"] = f"{existing_notes}\n{verifier_note}".strip()

        if item.budget and is_placeholder_budget(item.budget) and "정부지원연구개발비" in self.source_corpus:
            updates["budget"] = None
            existing_notes = updates.get("notes", item.notes).strip()
            budget_note = "공고금액이 포털 placeholder로 판단되어 공란 처리"
            updates["notes"] = f"{existing_notes}\n{budget_note}".strip()

        return item.model_copy(update=updates) if updates else item

    def has_evidence(self, evidence: str) -> bool:
        normalized = normalize_for_evidence(evidence)
        if not normalized:
            return False
        if normalized in self.normalized_corpus:
            return True
        compact = normalized.replace(" ", "")
        return len(compact) >= 8 and compact in self.normalized_corpus.replace(" ", "")


def build_source_corpus(
    listing: RawListing,
    detail_text: str,
    attachments: list[AttachmentText],
) -> str:
    parts = [
        f"[목록 제목]\n{listing.title}",
        f"[목록 텍스트]\n{listing.snippet}",
        f"[상세 페이지]\n{detail_text[:4000]}",
    ]
    for attachment in attachments:
        if attachment.text:
            parts.append(f"[첨부파일: {attachment.filename}]\n{attachment.text[:8000]}")
        elif attachment.error:
            parts.append(f"[첨부파일 파싱 실패: {attachment.filename}]\n{attachment.error}")
    return "\n\n".join(parts)


def normalize_for_evidence(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().lower()


def is_placeholder_budget(value: str) -> bool:
    compact = value.replace(" ", "")
    return compact in {"0억원", "0원", "0"} or compact.startswith("0억원")


def clean_optional(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if normalized.lower() in {"null", "none", "n/a", "na", "없음", "미상", "unknown"}:
        return None
    return normalized


def clean_notes(value: str) -> str:
    notes = value.strip()
    notes = re.sub(r"Notion DB 옵션에 없어[^.。]*[.。]?", "", notes)
    notes = re.sub(r"\s+", " ", notes).strip()
    return notes


def infer_deadline(text: str) -> date | None:
    deadline_match = re.search(
        r"(접수|신청|마감|기한).{0,30}(20\d{2}[.\-/년\s]+\d{1,2}[.\-/월\s]+\d{1,2})",
        text,
    )
    if deadline_match:
        return extract_date(deadline_match.group(0))
    return None


def infer_status(deadline: date | None) -> str | None:
    if deadline is None:
        return "접수중"
    return "접수 종료" if deadline < date.today() else "접수중"


def infer_keywords(text: str) -> list[str]:
    candidates = [
        "R&D",
        "국토교통",
        "건설",
        "안전",
        "AI",
        "데이터",
        "디지털",
        "탄소중립",
        "스마트시티",
        "모빌리티",
        "중소기업",
        "산학협력",
    ]
    return [keyword for keyword in candidates if keyword.lower() in text.lower()][:8]


def make_fallback_summary(listing: RawListing) -> str:
    if listing.snippet and listing.snippet != listing.title:
        return listing.snippet[:350]
    return f"{listing.source_name}에서 발견된 R&D 공고 후보입니다."
