from __future__ import annotations

import asyncio
import logging
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from rnd_agents.logging_config import setup_logging
from rnd_agents.settings import Settings
from rnd_agents.source_loader import load_sources
from rnd_agents.workflow import run_workflow

app = typer.Typer(help="R&D 공고 수집, Notion 중복 확인, 신규 연구과제 저장 워크플로우")
console = Console()
logger = logging.getLogger(__name__)


@app.command()
def sources(
    include_optional: Annotated[
        bool,
        typer.Option("--include-optional", help="Optional 소스까지 표시"),
    ] = False,
) -> None:
    settings = Settings()
    table = Table(title="Configured R&D Sources")
    table.add_column("ID")
    table.add_column("Name")
    table.add_column("Kind")
    table.add_column("URL")
    for source in load_sources(settings.sources_path, include_optional=include_optional):
        table.add_row(source.id, source.name, source.kind.value, str(source.url))
    console.print(table)


@app.command()
def run(
    include_optional: Annotated[
        bool,
        typer.Option("--include-optional", help="Optional 소스까지 조회"),
    ] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Notion에 쓰지 않고 결과만 출력")] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="콘솔에도 상세 로그 출력")] = False,
) -> None:
    settings = Settings()
    log_path = setup_logging(settings.log_dir, verbose=verbose)
    logger.info("Log file: %s", log_path)
    logger.info("Starting workflow dry_run=%s include_optional=%s", dry_run, include_optional)
    state = asyncio.run(run_workflow(settings, include_optional=include_optional, dry_run=dry_run))
    report = state.get("report")
    if report is None:
        raise RuntimeError("Workflow finished without a report")

    table = Table(title="R&D Agent Workflow Report")
    table.add_column("Metric")
    table.add_column("Value", justify="right")
    table.add_row("Scanned sources", str(report.scanned_sources))
    table.add_row("Raw listings", str(report.raw_items))
    table.add_row("Extracted opportunities", str(report.extracted_items))
    table.add_row("Duplicates skipped", str(report.duplicates))
    table.add_row("Created Notion pages", str(report.created_pages))
    table.add_row("Updated Notion pages", str(report.updated_pages))
    table.add_row("Log file", str(log_path))
    console.print(table)

    new_items = [decision.opportunity for decision in state.get("decisions", []) if not decision.is_duplicate]
    if new_items:
        item_table = Table(title="New Research Candidates")
        item_table.add_column("Source", max_width=18)
        item_table.add_column("Title", max_width=80)
        item_table.add_column("URL", max_width=80)
        for item in new_items[:30]:
            item_table.add_row(item.source_name, item.title, item.url)
        console.print(item_table)

    if report.errors:
        console.print("[bold red]Errors[/bold red]")
        for error in report.errors:
            console.print(f"- {error}")
