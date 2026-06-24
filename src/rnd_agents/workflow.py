from __future__ import annotations

import logging
from typing import Any, TypedDict, cast

from langgraph.graph import END, START, StateGraph

from rnd_agents.cache import LocalCache
from rnd_agents.crawler import ListingCrawler
from rnd_agents.dedupe import decide_duplicates
from rnd_agents.extractor import OpportunityExtractor
from rnd_agents.models import DuplicateDecision, RawListing, ResearchOpportunity, SourceConfig, WorkflowReport
from rnd_agents.notion_store import NotionStore
from rnd_agents.settings import Settings
from rnd_agents.source_loader import load_sources

logger = logging.getLogger(__name__)


class RndWorkflowState(TypedDict, total=False):
    settings: Settings
    include_optional: bool
    dry_run: bool
    sources: list[SourceConfig]
    raw_listings: list[RawListing]
    listings_to_extract: list[RawListing]
    opportunities: list[ResearchOpportunity]
    decisions: list[DuplicateDecision]
    created_page_ids: list[str]
    report: WorkflowReport


def require(state: RndWorkflowState, key: str) -> Any:
    value = state.get(key)
    if value is None:
        raise RuntimeError(f"Workflow state is missing required key: {key}")
    return value


def build_workflow():
    graph = StateGraph(RndWorkflowState)
    graph.add_node("load_sources", load_sources_node)
    graph.add_node("crawl_sources", crawl_sources_node)
    graph.add_node("prefilter_against_notion", prefilter_against_notion_node)
    graph.add_node("extract_opportunities", extract_opportunities_node)
    graph.add_node("dedupe_against_notion", dedupe_against_notion_node)
    graph.add_node("write_new_items", write_new_items_node)
    graph.add_node("finalize", finalize_node)

    graph.add_edge(START, "load_sources")
    graph.add_edge("load_sources", "crawl_sources")
    graph.add_edge("crawl_sources", "prefilter_against_notion")
    graph.add_edge("prefilter_against_notion", "extract_opportunities")
    graph.add_edge("extract_opportunities", "dedupe_against_notion")
    graph.add_edge("dedupe_against_notion", "write_new_items")
    graph.add_edge("write_new_items", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile()


def load_sources_node(state: RndWorkflowState) -> RndWorkflowState:
    settings: Settings = require(state, "settings")
    sources = load_sources(settings.sources_path, include_optional=state.get("include_optional", False))
    logger.info("Loaded %d sources from %s", len(sources), settings.sources_path)
    for source in sources:
        logger.debug("Source enabled: %s (%s)", source.name, source.url)
    report = WorkflowReport(scanned_sources=len(sources))
    return {"sources": sources, "report": report}


async def crawl_sources_node(state: RndWorkflowState) -> RndWorkflowState:
    settings: Settings = require(state, "settings")
    crawler = ListingCrawler(timeout=settings.request_timeout_seconds, concurrency=settings.concurrency)
    sources: list[SourceConfig] = require(state, "sources")
    results = await crawler.crawl_many(sources)
    listings: list[RawListing] = []
    report_state: WorkflowReport = require(state, "report")
    errors = list(report_state.errors)
    for result in results:
        listings.extend(result.listings)
        logger.info(
            "Crawled source=%s listings=%d error=%s",
            result.source.name,
            len(result.listings),
            result.error or "-",
        )
        if result.error:
            errors.append(result.error)

    report = report_state.model_copy(update={"raw_items": len(listings), "errors": errors})
    return {"raw_listings": listings, "report": report}


def prefilter_against_notion_node(state: RndWorkflowState) -> RndWorkflowState:
    settings: Settings = require(state, "settings")
    raw_listings: list[RawListing] = require(state, "raw_listings")
    report_state: WorkflowReport = require(state, "report")
    store = NotionStore(settings)
    existing = store.list_existing()
    logger.info("Loaded %d existing Notion rows for prefilter", len(existing))
    minimal_opportunities = [
        ResearchOpportunity(
            source_id=listing.source_id,
            source_name=listing.source_name,
            title=listing.title,
            url=listing.url,
            published_at=listing.published_at,
        )
        for listing in raw_listings
    ]
    decisions = decide_duplicates(
        minimal_opportunities,
        existing,
        threshold=settings.duplicate_threshold,
    )

    listings_to_extract: list[RawListing] = []
    duplicates = 0
    errors = list(report_state.errors)
    for listing, decision in zip(raw_listings, decisions, strict=True):
        if not decision.is_duplicate:
            listings_to_extract.append(listing)
            continue
        duplicates += 1
        if not decision.matched_page_id:
            continue
        try:
            if store.page_has_missing_target_properties(decision.matched_page_id):
                listings_to_extract.append(listing)
        except Exception as exc:  # noqa: BLE001 - report carries operational failures.
            errors.append(f"Notion prefilter failed for {listing.title}: {exc}")
            listings_to_extract.append(listing)

    report = report_state.model_copy(update={"duplicates": duplicates, "errors": errors})
    logger.info(
        "Prefilter complete raw=%d duplicates=%d to_extract=%d",
        len(raw_listings),
        duplicates,
        len(listings_to_extract),
    )
    return {"listings_to_extract": listings_to_extract, "report": report}


async def extract_opportunities_node(state: RndWorkflowState) -> RndWorkflowState:
    settings: Settings = require(state, "settings")
    raw_listings: list[RawListing] = require(state, "listings_to_extract")
    report_state: WorkflowReport = require(state, "report")
    extractor = OpportunityExtractor(settings)
    logger.info("Starting LLM extraction for %d listings", len(raw_listings))
    reviewed = await extractor.extract_many(raw_listings)
    opportunities = [item for item in reviewed if item.is_relevant]
    irrelevant = len(reviewed) - len(opportunities)
    logger.info("LLM extraction complete relevant=%d irrelevant=%d", len(opportunities), irrelevant)
    report = report_state.model_copy(update={"extracted_items": len(opportunities)})
    return {"opportunities": opportunities, "report": report}


def dedupe_against_notion_node(state: RndWorkflowState) -> RndWorkflowState:
    settings: Settings = require(state, "settings")
    store = NotionStore(settings)
    existing = store.list_existing()
    logger.info("Loaded %d existing Notion rows for final dedupe", len(existing))
    opportunities: list[ResearchOpportunity] = require(state, "opportunities")
    decisions = decide_duplicates(
        opportunities,
        existing,
        threshold=settings.duplicate_threshold,
    )
    duplicates = sum(1 for decision in decisions if decision.is_duplicate)
    logger.info(
        "Final dedupe complete opportunities=%d duplicates=%d new=%d",
        len(opportunities),
        duplicates,
        len(opportunities) - duplicates,
    )
    report_state: WorkflowReport = require(state, "report")
    report = report_state.model_copy(update={"duplicates": duplicates})
    return {"decisions": decisions, "report": report}


def write_new_items_node(state: RndWorkflowState) -> RndWorkflowState:
    settings: Settings = require(state, "settings")
    cache = LocalCache(settings.cache_path)
    store = NotionStore(settings)
    dry_run = state.get("dry_run", False) or not store.enabled
    created_page_ids: list[str] = []
    updated_page_ids: list[str] = []
    report_state: WorkflowReport = require(state, "report")
    errors = list(report_state.errors)

    decisions: list[DuplicateDecision] = require(state, "decisions")
    for decision in decisions:
        item = decision.opportunity
        if decision.is_duplicate:
            if not dry_run and decision.matched_page_id:
                try:
                    if store.update_missing_properties(decision.matched_page_id, item):
                        updated_page_ids.append(decision.matched_page_id)
                        logger.info(
                            "Updated missing Notion fields title=%s page_id=%s",
                            item.title,
                            decision.matched_page_id,
                        )
                    else:
                        logger.debug(
                            "No missing fields to update title=%s page_id=%s",
                            item.title,
                            decision.matched_page_id,
                        )
                except Exception as exc:  # noqa: BLE001 - report carries operational failures.
                    errors.append(f"Notion update failed for {item.title}: {exc}")
                    logger.exception("Notion update failed title=%s", item.title)
            cache.remember(item, decision.matched_page_id)
            continue
        if dry_run:
            logger.info("Dry-run would create Notion page title=%s", item.title)
            continue
        try:
            page_id = store.create_page(item)
            if page_id:
                created_page_ids.append(page_id)
                cache.remember(item, page_id)
                logger.info("Created Notion page title=%s page_id=%s", item.title, page_id)
        except Exception as exc:  # noqa: BLE001 - report carries operational failures.
            errors.append(f"Notion write failed for {item.title}: {exc}")
            logger.exception("Notion create failed title=%s", item.title)

    report = report_state.model_copy(
        update={
            "created_pages": len(created_page_ids),
            "updated_pages": len(updated_page_ids),
            "errors": errors,
        }
    )
    logger.info(
        "Write complete created=%d updated=%d errors=%d dry_run=%s",
        len(created_page_ids),
        len(updated_page_ids),
        len(errors),
        dry_run,
    )
    return {"created_page_ids": created_page_ids, "report": report}


def finalize_node(state: RndWorkflowState) -> RndWorkflowState:
    return state


async def run_workflow(
    settings: Settings,
    include_optional: bool = False,
    dry_run: bool = False,
) -> RndWorkflowState:
    app = build_workflow()
    return cast(
        RndWorkflowState,
        await app.ainvoke(
            {
                "settings": settings,
                "include_optional": include_optional,
                "dry_run": dry_run,
            }
        ),
    )
