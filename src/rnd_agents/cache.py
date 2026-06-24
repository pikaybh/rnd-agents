from __future__ import annotations

import sqlite3
from pathlib import Path

from rnd_agents.models import ResearchOpportunity


class LocalCache:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)

    def _init(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                create table if not exists discoveries (
                    fingerprint text primary key,
                    title text not null,
                    url text not null,
                    source_id text not null,
                    notion_page_id text,
                    created_at text default current_timestamp
                )
                """
            )

    def has(self, fingerprint: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "select 1 from discoveries where fingerprint = ? limit 1",
                (fingerprint,),
            ).fetchone()
        return row is not None

    def remember(self, item: ResearchOpportunity, notion_page_id: str | None = None) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                insert or replace into discoveries (fingerprint, title, url, source_id, notion_page_id)
                values (?, ?, ?, ?, ?)
                """,
                (item.fingerprint, item.title, item.url, item.source_id, notion_page_id),
            )
