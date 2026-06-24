from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from rapidfuzz import fuzz

from rnd_agents.models import DuplicateDecision, ExistingNotionItem, ResearchOpportunity, normalize_key


def decide_duplicates(
    opportunities: list[ResearchOpportunity],
    existing: list[ExistingNotionItem],
    threshold: int,
) -> list[DuplicateDecision]:
    decisions: list[DuplicateDecision] = []
    existing_by_url = {normalize_url(item.url): item for item in existing if item.url}
    existing_titles = [(normalize_key(item.title), item.title, item) for item in existing if item.title]

    for opportunity in opportunities:
        normalized_url = normalize_url(opportunity.url)
        if normalized_url in existing_by_url:
            item = existing_by_url[normalized_url]
            decisions.append(
                DuplicateDecision(
                    opportunity=opportunity,
                    is_duplicate=True,
                    reason="URL already exists in Notion",
                    matched_page_id=item.page_id,
                    score=100,
                )
            )
            continue

        normalized_title = normalize_key(opportunity.title)
        best_score = 0.0
        best_item: ExistingNotionItem | None = None
        for existing_title, raw_existing_title, item in existing_titles:
            if normalized_title == existing_title:
                score = 100
            elif normalized_title in existing_title or existing_title in normalized_title:
                score = 96
            else:
                score = max(
                    fuzz.token_set_ratio(opportunity.title, raw_existing_title),
                    fuzz.ratio(normalized_title, existing_title),
                    fuzz.partial_ratio(normalized_title, existing_title),
                )
            if score > best_score:
                best_score = score
                best_item = item

        if best_item and best_score >= threshold:
            decisions.append(
                DuplicateDecision(
                    opportunity=opportunity,
                    is_duplicate=True,
                    reason=f"Title is similar to Notion page: {best_item.title}",
                    matched_page_id=best_item.page_id,
                    score=best_score,
                )
            )
        else:
            decisions.append(
                DuplicateDecision(
                    opportunity=opportunity,
                    is_duplicate=False,
                    reason="No matching Notion page",
                    score=best_score,
                )
            )
    return decisions


def normalize_url(url: str) -> str:
    parsed = urlparse(url.strip())
    path = parsed.path.split(";jsessionid=", 1)[0]
    query_items = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=False)
        if key.lower() not in {"source", "popupyn", "viewtype"}
    ]
    query = urlencode(sorted(query_items))
    return urlunparse((parsed.scheme, parsed.netloc, path, "", query, ""))
