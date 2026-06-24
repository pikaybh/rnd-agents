from pathlib import Path

from rnd_agents.source_loader import load_sources


def test_load_required_sources() -> None:
    sources = load_sources(Path("config/sources.yml"))

    assert len(sources) >= 6
    assert all(source.kind.value == "required" for source in sources)


def test_load_optional_sources() -> None:
    sources = load_sources(Path("config/sources.yml"), include_optional=True)

    assert any(source.kind.value == "optional" for source in sources)
