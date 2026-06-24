from __future__ import annotations

from pathlib import Path

import yaml

from rnd_agents.models import SourceConfig


def load_sources(path: Path, include_optional: bool = False) -> list[SourceConfig]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    sources = [SourceConfig.model_validate(item) for item in payload.get("sources", [])]
    return [
        source
        for source in sources
        if source.enabled and (include_optional or source.kind.value != "optional")
    ]
