from rnd_agents.dedupe import decide_duplicates
from rnd_agents.models import ExistingNotionItem, ResearchOpportunity


def make_item(title: str, url: str = "https://example.com/new") -> ResearchOpportunity:
    return ResearchOpportunity(source_id="test", source_name="Test", title=title, url=url)


def test_url_duplicate_wins() -> None:
    decisions = decide_duplicates(
        [make_item("신규 연구과제 공고", "https://example.com/a")],
        [ExistingNotionItem(page_id="p1", title="다른 제목", url="https://example.com/a")],
        threshold=88,
    )

    assert decisions[0].is_duplicate
    assert decisions[0].matched_page_id == "p1"


def test_similar_title_duplicate() -> None:
    decisions = decide_duplicates(
        [make_item("2026년 국토교통 R&D 신규 과제 공고")],
        [ExistingNotionItem(page_id="p2", title="국토교통 R&D 신규과제 공고", url=None)],
        threshold=80,
    )

    assert decisions[0].is_duplicate


def test_new_item() -> None:
    decisions = decide_duplicates(
        [make_item("완전히 새로운 데이터 기반 안전 연구")],
        [ExistingNotionItem(page_id="p3", title="스마트시티 실증 사업", url=None)],
        threshold=95,
    )

    assert not decisions[0].is_duplicate
