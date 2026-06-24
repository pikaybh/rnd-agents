from __future__ import annotations

from datetime import date
from typing import Any, cast

from notion_client import Client

from rnd_agents.models import ExistingNotionItem, ResearchOpportunity
from rnd_agents.settings import Settings


class NotionStore:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.enabled = bool(settings.notion_token and settings.notion_database_id)
        self.client: Any = Client(auth=settings.notion_token) if self.enabled else None
        self._database_properties: dict[str, Any] | None = None
        self._data_source_id: str | None = None

    def list_existing(self) -> list[ExistingNotionItem]:
        if not self.enabled or not self.client or not self.settings.notion_database_id:
            return []

        items: list[ExistingNotionItem] = []
        cursor: str | None = None
        while True:
            payload: dict[str, Any] = {"page_size": 100}
            if cursor:
                payload["start_cursor"] = cursor
            if self.data_source_id:
                response = cast(
                    dict[str, Any],
                    self.client.data_sources.query(data_source_id=self.data_source_id, **payload),
                )
            else:
                response = cast(
                    dict[str, Any],
                    self.client.databases.query(database_id=self.settings.notion_database_id, **payload),
                )
            for page in response.get("results", []):
                props = page.get("properties", {})
                items.append(
                    ExistingNotionItem(
                        page_id=page["id"],
                        title=extract_title(props, self.settings.notion_title_property),
                        url=extract_url(props, self.settings.notion_url_property),
                    )
                )
            if not response.get("has_more"):
                break
            cursor = response.get("next_cursor")
        return items

    def create_page(self, item: ResearchOpportunity) -> str | None:
        if not self.enabled or not self.client or not self.settings.notion_database_id:
            return None

        properties = self.build_properties(item, include_title=True)

        response = cast(
            dict[str, Any],
            self.client.pages.create(
                parent=self.parent_payload(),
                properties=properties,
                children=page_children(item),
            ),
        )
        return response.get("id")

    def update_missing_properties(self, page_id: str, item: ResearchOpportunity) -> bool:
        if not self.enabled or not self.client:
            return False
        current_page = cast(dict[str, Any], self.client.pages.retrieve(page_id=page_id))
        current_props = current_page.get("properties", {})
        candidate_props = self.build_properties(item, include_title=False)
        patch = {
            name: value
            for name, value in candidate_props.items()
            if name in current_props and property_is_empty(current_props[name])
        }
        if not patch:
            return False
        self.client.pages.update(page_id=page_id, properties=patch)
        return True

    def page_has_missing_target_properties(self, page_id: str) -> bool:
        if not self.enabled or not self.client:
            return False
        current_page = cast(dict[str, Any], self.client.pages.retrieve(page_id=page_id))
        current_props = current_page.get("properties", {})
        for name in self.target_property_names():
            prop = current_props.get(name)
            if prop and property_is_empty(prop):
                return True
        return False

    def target_property_names(self) -> list[str]:
        return [
            self.settings.notion_ministry_property,
            self.settings.notion_institution_property,
            self.settings.notion_budget_property,
            self.settings.notion_application_start_property,
            self.settings.notion_deadline_property,
            self.settings.notion_published_property,
            self.settings.notion_research_period_property,
            self.settings.notion_importance_property,
            self.settings.notion_source_property,
        ]

    def build_properties(self, item: ResearchOpportunity, include_title: bool) -> dict[str, Any]:
        db_props = self.database_properties()
        properties: dict[str, Any] = {}
        title_prop = self.settings.notion_title_property
        if title_prop not in db_props:
            title_prop = first_property_of_type(db_props, "title") or title_prop

        if include_title:
            properties[title_prop] = {"title": [{"text": {"content": item.title[:2000]}}]}
        add_property(properties, db_props, self.settings.notion_url_property, "url", item.url)
        add_property(
            properties,
            db_props,
            self.settings.notion_source_property,
            "rich_text",
            build_notes(item),
        )
        add_property(
            properties,
            db_props,
            self.settings.notion_status_property,
            "select",
            self.settings.notion_status_value,
        )
        add_property(
            properties,
            db_props,
            self.settings.notion_status_property,
            "status",
            item.status or self.settings.notion_status_value,
        )
        add_property(properties, db_props, self.settings.notion_ministry_property, "select", item.ministry)
        add_property(
            properties,
            db_props,
            self.settings.notion_institution_property,
            "select",
            item.institution or item.agency,
        )
        add_property(properties, db_props, self.settings.notion_budget_property, "rich_text", item.budget)
        add_property(
            properties,
            db_props,
            self.settings.notion_application_start_property,
            "date",
            item.application_start,
        )
        add_property(properties, db_props, self.settings.notion_deadline_property, "date", item.deadline)
        add_property(properties, db_props, self.settings.notion_published_property, "date", item.published_at)
        add_property(
            properties,
            db_props,
            self.settings.notion_research_period_property,
            "rich_text",
            item.research_period,
        )
        add_property(
            properties,
            db_props,
            self.settings.notion_importance_property,
            "select",
            item.importance,
        )
        add_property(properties, db_props, "Keywords", "multi_select", item.keywords)
        return properties

    def database_properties(self) -> dict[str, Any]:
        if self._database_properties is None:
            if not self.client or not self.settings.notion_database_id:
                self._database_properties = {}
            else:
                database = cast(
                    dict[str, Any],
                    self.client.databases.retrieve(database_id=self.settings.notion_database_id),
                )
                self._data_source_id = first_data_source_id(database)
                if self._data_source_id:
                    data_source = cast(
                        dict[str, Any],
                        self.client.data_sources.retrieve(data_source_id=self._data_source_id),
                    )
                    self._database_properties = data_source.get("properties", {})
                else:
                    self._database_properties = database.get("properties", {})
        return cast(dict[str, Any], self._database_properties)

    @property
    def data_source_id(self) -> str | None:
        if self._data_source_id is None:
            self.database_properties()
        return self._data_source_id

    def parent_payload(self) -> dict[str, str]:
        if self.data_source_id:
            return {"data_source_id": self.data_source_id}
        if not self.settings.notion_database_id:
            raise RuntimeError("NOTION_DATABASE_ID is required")
        return {"database_id": self.settings.notion_database_id}


def extract_title(properties: dict[str, Any], preferred: str) -> str:
    prop = properties.get(preferred)
    if prop and prop.get("type") == "title":
        return rich_text_plain(prop.get("title", []))
    for candidate in properties.values():
        if candidate.get("type") == "title":
            return rich_text_plain(candidate.get("title", []))
    return ""


def extract_url(properties: dict[str, Any], preferred: str) -> str | None:
    prop = properties.get(preferred)
    if prop and prop.get("type") == "url":
        return prop.get("url")
    for candidate in properties.values():
        if candidate.get("type") == "url" and candidate.get("url"):
            return candidate.get("url")
    return None


def rich_text_plain(parts: list[dict[str, Any]]) -> str:
    return "".join(part.get("plain_text", "") for part in parts).strip()


def property_is_empty(prop: dict[str, Any]) -> bool:
    prop_type = prop.get("type")
    if prop_type == "title":
        return not rich_text_plain(prop.get("title", []))
    if prop_type == "rich_text":
        return not rich_text_plain(prop.get("rich_text", []))
    if prop_type == "url":
        return not prop.get("url")
    if prop_type == "date":
        return not prop.get("date")
    if prop_type == "select":
        return not prop.get("select")
    if prop_type == "status":
        return not prop.get("status")
    if prop_type == "multi_select":
        return not prop.get("multi_select")
    if prop_type == "checkbox":
        return False
    return False


def first_property_of_type(properties: dict[str, Any], notion_type: str) -> str | None:
    for name, config in properties.items():
        if config.get("type") == notion_type:
            return name
    return None


def first_data_source_id(database: dict[str, Any]) -> str | None:
    data_sources = database.get("data_sources", [])
    if not data_sources:
        return None
    first = data_sources[0]
    if isinstance(first, dict):
        return first.get("id")
    return None


def add_property(
    payload: dict[str, Any],
    db_properties: dict[str, Any],
    name: str,
    expected_type: str,
    value: Any,
) -> None:
    if value in (None, "", []):
        return
    if db_properties and db_properties.get(name, {}).get("type") != expected_type:
        return
    if expected_type == "url":
        payload[name] = {"url": str(value)}
    elif expected_type == "rich_text":
        payload[name] = {"rich_text": [{"text": {"content": str(value)[:2000]}}]}
    elif expected_type == "select":
        payload[name] = {"select": {"name": str(value)[:100]}}
    elif expected_type == "status":
        option_name = option_value(db_properties, name, "status", str(value), fallback_to_first=True)
        if option_name:
            payload[name] = {"status": {"name": option_name}}
    elif expected_type == "date":
        payload[name] = {"date": {"start": value.isoformat()}}
    elif expected_type == "multi_select":
        payload[name] = {"multi_select": [{"name": str(keyword)[:100]} for keyword in value[:10]]}


def option_value(
    db_properties: dict[str, Any],
    property_name: str,
    expected_type: str,
    requested: str,
    fallback_to_first: bool = False,
) -> str | None:
    config = db_properties.get(property_name, {}).get(expected_type, {})
    options = config.get("options", [])
    option_names = [option.get("name") for option in options if option.get("name")]
    if not option_names:
        return requested[:100]
    if requested in option_names:
        return requested
    if fallback_to_first:
        return option_names[0]
    return None


def build_notes(item: ResearchOpportunity) -> str:
    parts = [
        f"출처: {item.source_name}",
        f"신뢰도: {item.confidence:.2f}",
    ]
    if item.notes:
        parts.append(f"검토: {item.notes}")
    if item.keywords:
        parts.append(f"키워드: {', '.join(item.keywords)}")
    if item.rejection_reason:
        parts.append(f"제외 사유: {item.rejection_reason}")
    return "\n".join(parts)


def page_children(item: ResearchOpportunity) -> list[dict[str, Any]]:
    facts = [
        ("출처", item.source_name),
        ("부처", item.ministry),
        ("공고기관", item.institution or item.agency),
        ("프로그램", item.program),
        ("접수일", format_date(item.application_start)),
        ("게시일", format_date(item.published_at)),
        ("마감일", format_date(item.deadline)),
        ("예산", item.budget),
        ("연구기간", item.research_period),
        ("상태", item.status),
        ("중요도", item.importance),
        ("신뢰도", f"{item.confidence:.2f}"),
        ("키워드", ", ".join(item.keywords) if item.keywords else None),
    ]
    children: list[dict[str, Any]] = [
        paragraph("요약", bold=True),
        paragraph(item.summary or "요약 정보 없음"),
        paragraph("핵심 정보", bold=True),
    ]
    for label, value in facts:
        if value:
            children.append(paragraph(f"{label}: {value}"))
    children.extend(
        [
            paragraph("원문", bold=True),
            bookmark(item.url),
        ]
    )
    return children


def paragraph(text: str, bold: bool = False) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "paragraph",
        "paragraph": {
            "rich_text": [
                {
                    "type": "text",
                    "text": {"content": text[:2000]},
                    "annotations": {"bold": bold},
                }
            ]
        },
    }


def bookmark(url: str) -> dict[str, Any]:
    return {"object": "block", "type": "bookmark", "bookmark": {"url": url}}


def format_date(value: date | None) -> str | None:
    return value.isoformat() if value else None
