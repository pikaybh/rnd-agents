from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    openai_api_key: str | None = Field(default=None, alias="OPENAI_API_KEY")
    openai_model: str = Field(default="gpt-4.1-mini", alias="OPENAI_MODEL")

    notion_token: str | None = Field(default=None, alias="NOTION_TOKEN")
    notion_database_id: str | None = Field(default=None, alias="NOTION_DATABASE_ID")
    notion_title_property: str = Field(default="Name", alias="NOTION_TITLE_PROPERTY")
    notion_url_property: str = Field(default="URL", alias="NOTION_URL_PROPERTY")
    notion_source_property: str = Field(default="Source", alias="NOTION_SOURCE_PROPERTY")
    notion_status_property: str = Field(default="Status", alias="NOTION_STATUS_PROPERTY")
    notion_status_value: str = Field(default="New", alias="NOTION_STATUS_VALUE")
    notion_ministry_property: str = Field(default="부처명", alias="NOTION_MINISTRY_PROPERTY")
    notion_institution_property: str = Field(default="공고기관명", alias="NOTION_INSTITUTION_PROPERTY")
    notion_budget_property: str = Field(default="공고금액(원/년)", alias="NOTION_BUDGET_PROPERTY")
    notion_application_start_property: str = Field(
        default="접수일",
        alias="NOTION_APPLICATION_START_PROPERTY",
    )
    notion_deadline_property: str = Field(default="마감일", alias="NOTION_DEADLINE_PROPERTY")
    notion_published_property: str = Field(default="공고일", alias="NOTION_PUBLISHED_PROPERTY")
    notion_research_period_property: str = Field(default="연구기간", alias="NOTION_RESEARCH_PERIOD_PROPERTY")
    notion_importance_property: str = Field(default="중요도", alias="NOTION_IMPORTANCE_PROPERTY")

    sources_path: Path = Field(default=Path("config/sources.yml"), alias="SOURCES_PATH")
    cache_path: Path = Field(default=Path(".cache/rnd-agents.sqlite3"), alias="CACHE_PATH")
    log_dir: Path = Field(default=Path("logs"), alias="LOG_DIR")

    duplicate_threshold: int = Field(default=88, alias="DUPLICATE_THRESHOLD")
    request_timeout_seconds: float = Field(default=30.0, alias="REQUEST_TIMEOUT_SECONDS")
    concurrency: int = Field(default=4, alias="CONCURRENCY")
    extraction_timeout_seconds: float = Field(default=60.0, alias="EXTRACTION_TIMEOUT_SECONDS")
