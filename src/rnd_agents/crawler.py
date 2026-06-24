from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import date
from typing import cast
from urllib.parse import urlencode, urljoin

import httpx
from bs4 import BeautifulSoup
from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig
from tenacity import retry, stop_after_attempt, wait_exponential

from rnd_agents.models import RawListing, SourceConfig

logger = logging.getLogger(__name__)

DATE_PATTERN = re.compile(r"(20\d{2})[.\-/년\s]+(\d{1,2})[.\-/월\s]+(\d{1,2})")
IRIS_VIEW_PATTERN = re.compile(r"f_ancmPrntcListForm_view\((?P<args>[^)]*)\)")
NOISE = ("로그인", "회원가입", "개인정보", "사이트맵", "검색", "전체메뉴", "본문", "이전", "다음")


@dataclass
class CrawlResult:
    source: SourceConfig
    listings: list[RawListing]
    error: str | None = None


class ListingCrawler:
    def __init__(self, timeout: float = 30.0, concurrency: int = 4) -> None:
        self._timeout = timeout
        self._semaphore = asyncio.Semaphore(concurrency)

    async def crawl_many(self, sources: list[SourceConfig]) -> list[CrawlResult]:
        return await asyncio.gather(*(self.crawl_source(source) for source in sources))

    async def crawl_source(self, source: SourceConfig) -> CrawlResult:
        async with self._semaphore:
            try:
                logger.info("Fetching source %s", source.name)
                html = await self._fetch_html(str(source.url))
                listings = parse_listings(source, html)
                if len(listings) < min(3, source.max_items):
                    try:
                        logger.info("Trying rendered fetch for source %s", source.name)
                        rendered_html = await self._fetch_rendered_html(str(source.url))
                        rendered_listings = parse_listings(source, rendered_html)
                        if rendered_listings:
                            listings = rendered_listings
                    except Exception:
                        logger.exception("Rendered fetch failed for source %s", source.name)
                return CrawlResult(source=source, listings=listings[: source.max_items])
            except Exception as exc:  # noqa: BLE001 - surfaced in report, not swallowed silently.
                return CrawlResult(source=source, listings=[], error=f"{source.name}: {exc}")

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=1, max=8))
    async def _fetch_html(self, url: str) -> str:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "KHTML, like Gecko) Chrome/126.0 Safari/537.36"
            ),
            "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.7,en;q=0.6",
        }
        async with httpx.AsyncClient(follow_redirects=True, timeout=self._timeout, headers=headers) as client:
            response = await client.get(url)
            response.raise_for_status()
            return response.text

    async def _fetch_rendered_html(self, url: str) -> str:
        browser_config = BrowserConfig(
            headless=True,
            verbose=False,
            user_agent=(
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "KHTML, like Gecko) Chrome/126.0 Safari/537.36"
            ),
        )
        run_config = CrawlerRunConfig(
            wait_until="networkidle",
            page_timeout=int(self._timeout * 1000),
            delay_before_return_html=1.0,
            remove_overlay_elements=True,
            scan_full_page=True,
            verbose=False,
        )
        async with AsyncWebCrawler(config=browser_config) as crawler:
            result = await crawler.arun(url=url, config=run_config)
            html = getattr(result, "html", None)
            if not html:
                raise RuntimeError("Crawl4AI returned no HTML")
            return html


def parse_listings(source: SourceConfig, html: str) -> list[RawListing]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()

    listings: list[RawListing] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        title = normalize_title(anchor.get_text(" ", strip=True))
        if not is_probable_notice_title(title):
            continue

        href = normalized_href(source, anchor)
        if should_skip_href(href):
            continue

        url = urljoin(str(source.url), href)
        if not source_url_allowed(source, url, title):
            continue
        key = f"{title}|{url}"
        if key in seen:
            continue
        seen.add(key)

        context = anchor.find_parent(["li", "tr", "div", "article"]) or anchor
        snippet = normalize_title(context.get_text(" ", strip=True))
        published_at = extract_date(snippet)
        listings.append(
            RawListing(
                source_id=source.id,
                source_name=source.name,
                title=title,
                url=url,
                published_at=published_at,
                snippet=snippet[:1000],
                raw={"href": href},
            )
        )
    return listings


def normalized_href(source: SourceConfig, anchor) -> str:
    href = cast(str, anchor.get("href", ""))
    if source.id == "nrf":
        post_no = anchor.get("data-post_no")
        biz_no = anchor.get("data-biz_no")
        if post_no and biz_no:
            query = urlencode({"menu_no": "362", "biz_no": biz_no, "post_no": post_no})
            return f"/biz/notice/view?{query}"

    if source.id == "iris":
        onclick = cast(str, anchor.get("onclick", ""))
        match = IRIS_VIEW_PATTERN.search(onclick)
        if match:
            args = [part.strip().strip("'\"") for part in match.group("args").split(",")]
            keys = ["blank1", "year", "ancm_id", "blank2", "blank3", "seq", "program_id", "agency_id"]
            params = {key: value for key, value in zip(keys, args, strict=False) if value}
            return f"/contents/retrieveAncmPrntcListView.do?{urlencode(params)}"

    return href


def should_skip_href(href: str) -> bool:
    normalized = href.strip().lower()
    return (
        not normalized
        or normalized == "#"
        or normalized.startswith("javascript:")
        or normalized.startswith("mailto:")
        or normalized.startswith("tel:")
    )


def source_url_allowed(source: SourceConfig, url: str, title: str) -> bool:
    if source.include_url_contains and not any(pattern in url for pattern in source.include_url_contains):
        return False
    if source.exclude_title_contains and any(pattern in title for pattern in source.exclude_title_contains):
        return False
    return True


def normalize_title(value: str) -> str:
    title = re.sub(r"\s+", " ", value).strip()
    if "_" in title:
        left, right = title.split("_", 1)
        right_clean = re.sub(r"^\(\d{4}\)", "", right).strip()
        if right_clean and (left in right_clean or right_clean in left):
            title = right_clean if len(right_clean) <= len(left) else left
    midpoint = len(title) // 2
    if len(title) > 30 and title[:midpoint] == title[midpoint:]:
        title = title[:midpoint]
    return title.strip()


def is_probable_notice_title(title: str) -> bool:
    if len(title) < 8 or len(title) > 220:
        return False
    if title in NOISE:
        return False
    if any(noise in title and len(title) < 20 for noise in NOISE):
        return False
    notice_tokens = ("공고", "사업", "과제", "연구", "모집", "지원", "R&D", "RND", "신청")
    return any(token in title for token in notice_tokens)


def extract_date(text: str) -> date | None:
    match = DATE_PATTERN.search(text)
    if not match:
        return None
    year, month, day = (int(part) for part in match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None
