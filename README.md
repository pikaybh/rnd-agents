# R&D Agents

한국 R&D 공고 사이트를 순회해서 연구/지원사업 후보를 수집하고, Notion 데이터베이스에 이미 정리된 과제는 건너뛰고, 신규 후보만 저장하는 LLM agent workflow입니다.

## Stack

- LangGraph: `crawl -> extract -> dedupe -> write` agent workflow orchestration
- Crawl4AI + httpx/BeautifulSoup: 공고 사이트 수집 및 JS 렌더링 fallback
- LangChain OpenAI: 공고 텍스트 구조화 추출
- Notion API: 기존 과제 조회 및 신규 과제 페이지 생성
- Typer/Rich: CLI 실행 및 리포트 출력

## Setup

```bash
uv sync
cp .env.example .env
```

`.env`에 아래 값을 채웁니다.

```bash
OPENAI_API_KEY=...
NOTION_TOKEN=...
NOTION_DATABASE_ID=...
```

Notion 데이터베이스 속성명이 다르면 `NOTION_TITLE_PROPERTY`, `NOTION_URL_PROPERTY`, `NOTION_SOURCE_PROPERTY`, `NOTION_STATUS_PROPERTY`를 수정합니다.

브라우저 렌더링이 필요한 사이트까지 안정적으로 보려면 한 번 실행합니다.

```bash
uv run python -m playwright install chromium
```

## Usage

소스 목록 확인:

```bash
uv run rnd-agents sources
uv run rnd-agents sources --include-optional
```

Notion에 쓰지 않고 후보만 확인:

```bash
uv run rnd-agents run --dry-run
```

Notion에 신규 과제 저장:

```bash
uv run rnd-agents run
```

실행 로그는 기본적으로 `logs/rnd-agents-YYYYmmdd-HHMMSS.log`에 남습니다. 콘솔에도 상세 로그를 보고 싶으면:

```bash
uv run rnd-agents run --verbose
```

Optional 소스까지 포함:

```bash
uv run rnd-agents run --include-optional
```

## Workflow

1. `config/sources.yml`에서 필수/선택 R&D 공고 소스를 로드합니다.
2. 각 사이트를 HTTP로 빠르게 수집하고, 후보가 너무 적으면 Crawl4AI 브라우저 렌더링으로 재시도합니다.
3. LLM이 제목, 기관, 프로그램, 마감일, 예산, 요약, 키워드를 구조화합니다.
4. Notion DB 전체를 조회해 URL 완전일치와 제목 유사도 기준으로 기존 과제를 건너뜁니다.
5. 신규 후보만 Notion 페이지로 생성하고 로컬 SQLite cache에 fingerprint를 저장합니다.

## Notes

- `OPENAI_API_KEY`가 없으면 규칙 기반 fallback으로 동작합니다.
- `NOTION_TOKEN` 또는 `NOTION_DATABASE_ID`가 없으면 자동으로 dry-run처럼 동작합니다.
- 사이트별 세부 DOM이 바뀌면 `src/rnd_agents/crawler.py`의 파서 또는 `config/sources.yml`의 소스 설정을 조정하면 됩니다.
