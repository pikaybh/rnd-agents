from __future__ import annotations

import asyncio
import logging
import re
import shutil
import subprocess
import tempfile
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

import httpx
import olefile
from bs4 import BeautifulSoup
from docx import Document
from openpyxl import load_workbook
from pypdf import PdfReader

SUPPORTED_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".doc",
    ".xlsx",
    ".xls",
    ".pptx",
    ".ppt",
    ".hwp",
    ".hwpx",
    ".txt",
    ".zip",
}
NTIS_DOWNLOAD_PATTERN = re.compile(r"fn_fileDownload\('(?P<wf>[^']+)',\s*'(?P<ro>[^']+)'\)")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AttachmentText:
    url: str
    filename: str
    text: str
    error: str | None = None


def discover_attachment_urls(page_url: str, html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    urls: list[str] = []
    seen: set[str] = set()
    candidates: list[tuple[int, str]] = []
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href", "")).strip()
        label = anchor.get_text(" ", strip=True)
        onclick = str(anchor.get("onclick", ""))
        candidate = normalize_attachment_url(page_url, href, onclick, label)
        if not looks_like_attachment(candidate, label):
            continue
        if low_value_attachment(label, candidate):
            continue
        if candidate in seen:
            continue
        seen.add(candidate)
        candidates.append((attachment_priority(label, candidate), candidate))
    candidates.sort(key=lambda item: item[0], reverse=True)
    urls = [candidate for _, candidate in candidates]
    return urls[:4]


def normalize_attachment_url(page_url: str, href: str, onclick: str, label: str) -> str:
    candidate = urljoin(page_url, href)
    ntis_match = NTIS_DOWNLOAD_PATTERN.search(onclick)
    if ntis_match:
        separator = "&" if "?" in candidate else "?"
        return (
            f"{candidate}{separator}wfUid={ntis_match.group('wf')}"
            f"&roTextUid={ntis_match.group('ro')}&filename={label}"
        )
    return candidate


async def fetch_attachment_texts(
    page_url: str,
    html: str,
    timeout: float,
) -> list[AttachmentText]:
    urls = discover_attachment_urls(page_url, html)
    if not urls:
        logger.debug("No attachments discovered page=%s", page_url)
        return []
    logger.info("Discovered %d attachment(s) page=%s", len(urls), page_url)
    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout) as client:
        return await asyncio.gather(*(fetch_attachment_text(client, url) for url in urls))


async def fetch_attachment_text(client: httpx.AsyncClient, url: str) -> AttachmentText:
    filename = filename_from_url(url)
    try:
        logger.info("Downloading attachment filename=%s url=%s", filename, url)
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "KHTML, like Gecko) Chrome/126.0 Safari/537.36"
            ),
            "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.7,en;q=0.6",
        }
        parsed = urlparse(url)
        query = dict(pair.split("=", 1) for pair in parsed.query.split("&") if "=" in pair)
        if "wfUid" in query and "roTextUid" in query:
            clean_url = url.split("?", 1)[0]
            response = await client.post(
                clean_url,
                data={"wfUid": query["wfUid"], "roTextUid": query["roTextUid"]},
                headers=headers,
            )
        else:
            response = await client.get(url, headers=headers)
        response.raise_for_status()
        content_type = response.headers.get("content-type", "")
        suffix = extension_for(filename, content_type)
        text = parse_bytes(response.content, suffix, filename)
        logger.info("Parsed attachment filename=%s suffix=%s chars=%d", filename, suffix, len(text))
        return AttachmentText(url=url, filename=filename, text=text)
    except Exception as exc:  # noqa: BLE001 - caller surfaces extraction gaps.
        logger.exception("Attachment parse failed filename=%s url=%s", filename, url)
        return AttachmentText(url=url, filename=filename, text="", error=str(exc))


def looks_like_attachment(url: str, label: str) -> bool:
    lower_url = unquote(urlparse(url).path).lower()
    lower_label = label.lower()
    if any(lower_url.endswith(ext) for ext in SUPPORTED_EXTENSIONS):
        return True
    return any(ext in lower_label for ext in SUPPORTED_EXTENSIONS) or any(
        token in lower_label for token in ("첨부", "다운로드", "붙임", "공고문", "사업안내")
    )


def attachment_priority(label: str, url: str) -> int:
    text = f"{label} {unquote(url)}".lower()
    score = 0
    for token in ("공고문", "선정계획", "신규과제", "사업안내", "공모", "공고"):
        if token in text:
            score += 10
    if text.endswith(".pdf"):
        score += 5
    if text.endswith((".hwp", ".hwpx", ".docx")):
        score += 4
    if text.endswith(".zip"):
        score -= 4
    return score


def low_value_attachment(label: str, url: str) -> bool:
    text = f"{label} {unquote(url)}".lower()
    low_value_tokens = ("서식", "별첨", "매뉴얼", "참고자료", "관련서", "규정", "faq")
    high_value_tokens = ("공고문", "선정계획", "사업안내", "신규과제")
    if "붙임" in text and any(token in text for token in low_value_tokens):
        return True
    return any(token in text for token in low_value_tokens) and not any(
        token in text for token in high_value_tokens
    )


def filename_from_url(url: str) -> str:
    parsed = urlparse(url)
    query = dict(pair.split("=", 1) for pair in parsed.query.split("&") if "=" in pair)
    if query.get("filename"):
        return unquote(query["filename"])
    path = unquote(parsed.path)
    name = Path(path).name
    return name or "attachment"


def extension_for(filename: str, content_type: str) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix:
        return suffix
    content_type = content_type.lower()
    if "pdf" in content_type:
        return ".pdf"
    if "spreadsheet" in content_type or "excel" in content_type:
        return ".xlsx"
    if "word" in content_type:
        return ".docx"
    if "hwp" in content_type:
        return ".hwp"
    return ".bin"


def parse_bytes(content: bytes, suffix: str, filename: str) -> str:
    with tempfile.TemporaryDirectory() as temp_dir:
        path = Path(temp_dir) / sanitize_filename(filename, suffix)
        path.write_bytes(content)
        if suffix == ".pdf":
            return parse_pdf(path)
        if suffix == ".docx":
            return parse_docx(path)
        if suffix == ".xlsx":
            return parse_xlsx(path)
        if suffix == ".hwpx":
            return parse_hwpx(path)
        if suffix == ".hwp":
            return parse_hwp(path)
        if suffix == ".txt":
            return decode_text(content)
        if suffix == ".zip":
            return parse_zip(path)
        if suffix in {".doc", ".xls", ".ppt", ".pptx"}:
            return parse_with_libreoffice(path)
        return parse_with_libreoffice(path)


def sanitize_filename(filename: str, suffix: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_.가-힣-]+", "_", Path(filename).stem)[:120] or "attachment"
    return f"{stem}{suffix}"


def parse_pdf(path: Path) -> str:
    if shutil.which("pdftotext"):
        result = subprocess.run(
            ["pdftotext", "-layout", str(path), "-"],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.stdout.strip():
            return normalize_text(result.stdout)
    reader = PdfReader(str(path))
    return normalize_text("\n".join(page.extract_text() or "" for page in reader.pages))


def parse_docx(path: Path) -> str:
    document = Document(str(path))
    parts = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            parts.append(" | ".join(cell.text for cell in row.cells))
    return normalize_text("\n".join(parts))


def parse_xlsx(path: Path) -> str:
    workbook = load_workbook(path, read_only=True, data_only=True)
    rows: list[str] = []
    for sheet in workbook.worksheets:
        rows.append(f"[Sheet: {sheet.title}]")
        for row in sheet.iter_rows(values_only=True):
            values = [str(value) for value in row if value not in (None, "")]
            if values:
                rows.append(" | ".join(values))
    return normalize_text("\n".join(rows))


def parse_hwpx(path: Path) -> str:
    parts: list[str] = []
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if not name.lower().endswith(".xml"):
                continue
            xml = archive.read(name).decode("utf-8", errors="ignore")
            text = re.sub(r"<[^>]+>", " ", xml)
            if text.strip():
                parts.append(text)
    return normalize_text("\n".join(parts))


def parse_zip(path: Path) -> str:
    parts: list[str] = []
    with tempfile.TemporaryDirectory() as temp_dir:
        temp_path = Path(temp_dir)
        with zipfile.ZipFile(path) as archive:
            parsed_count = 0
            for info in archive.infolist():
                if info.is_dir():
                    continue
                if parsed_count >= 5:
                    break
                if low_value_attachment(info.filename, info.filename):
                    continue
                suffix = Path(info.filename).suffix.lower()
                if suffix not in SUPPORTED_EXTENSIONS or suffix == ".zip":
                    continue
                target = temp_path / sanitize_filename(Path(info.filename).name, suffix)
                target.write_bytes(archive.read(info))
                try:
                    text = parse_file_path(target, suffix)
                except Exception:
                    text = ""
                if text:
                    parts.append(f"[ZIP 내부 파일: {info.filename}]\n{text}")
                    parsed_count += 1
    return normalize_text("\n\n".join(parts))


def parse_file_path(path: Path, suffix: str) -> str:
    if suffix == ".pdf":
        return parse_pdf(path)
    if suffix == ".docx":
        return parse_docx(path)
    if suffix == ".xlsx":
        return parse_xlsx(path)
    if suffix == ".hwpx":
        return parse_hwpx(path)
    if suffix == ".hwp":
        return parse_hwp(path)
    if suffix == ".txt":
        return decode_text(path.read_bytes())
    return parse_with_libreoffice(path)


def parse_hwp(path: Path) -> str:
    libreoffice_text = parse_with_libreoffice(path)
    if libreoffice_text.strip():
        return libreoffice_text
    if not olefile.isOleFile(str(path)):
        return ""
    ole = olefile.OleFileIO(str(path))
    parts: list[str] = []
    for stream_name in ole.listdir():
        joined = "/".join(stream_name)
        if not joined.startswith("BodyText/Section"):
            continue
        data = ole.openstream(stream_name).read()
        try:
            data = zlib.decompress(data, -15)
        except zlib.error:
            pass
        parts.append(data.decode("utf-16le", errors="ignore"))
    return normalize_text("\n".join(parts))


def parse_with_libreoffice(path: Path) -> str:
    if not shutil.which("soffice"):
        return ""
    with tempfile.TemporaryDirectory() as out_dir:
        result = subprocess.run(
            [
                "soffice",
                "--headless",
                "--convert-to",
                "txt:Text",
                "--outdir",
                out_dir,
                str(path),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if result.returncode != 0:
            return ""
        txt_files = list(Path(out_dir).glob("*.txt"))
        if not txt_files:
            return ""
        return normalize_text(txt_files[0].read_text(encoding="utf-8", errors="ignore"))


def decode_text(content: bytes) -> str:
    for encoding in ("utf-8", "cp949", "euc-kr"):
        try:
            return normalize_text(content.decode(encoding))
        except UnicodeDecodeError:
            continue
    return normalize_text(content.decode("utf-8", errors="ignore"))


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()
