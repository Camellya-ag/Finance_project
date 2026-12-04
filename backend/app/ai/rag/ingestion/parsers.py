"""文档解析与按内容判断文件类型（FR-101、FR-103，API 2.4）。

只收 txt、md、docx。类型按内容判断：
- docx 是 zip 容器，且含 word/document.xml；
- 文本文件不能含 NUL 字节，且能按 UTF-8（带 BOM 也行）或 GB18030 解码；
- 其他（PDF、可执行文件、别的 zip 等）一律拒绝。
扩展名只用来区分 txt 与 md，并且必须与内容一致：.docx 但内容是文本、.txt 但内容是 docx 都拒绝。
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from typing import Literal

from app.core.storage.naming import original_basename

DocFormat = Literal["txt", "md", "docx"]

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
_MAX_DOCX_UNCOMPRESSED = 100 * 1024 * 1024  # 防 zip 炸弹


class UnsupportedDocument(ValueError):
    """文件类型不支持或内容无法解析。message 可直接返回给调用方。"""


@dataclass(frozen=True)
class ParsedDocument:
    format: DocFormat
    text: str  # 统一成"标题行以 # 开头"的纯文本，后续切片按它处理


def _ext(filename: str | None) -> str:
    base = original_basename(filename)
    return base.rsplit(".", 1)[-1].lower() if "." in base else ""


def _sniff_docx(data: bytes) -> bool:
    if not data.startswith(b"PK"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
            if "word/document.xml" not in names or "[Content_Types].xml" not in names:
                return False
            if sum(i.file_size for i in zf.infolist()) > _MAX_DOCX_UNCOMPRESSED:
                raise UnsupportedDocument("docx 解压后过大")
    except zipfile.BadZipFile:
        return False
    return True


def _decode_text(data: bytes) -> str | None:
    if b"\x00" in data:
        return None
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def detect_format(filename: str | None, data: bytes) -> DocFormat:
    ext = _ext(filename)
    if _sniff_docx(data):
        if ext != "docx":
            raise UnsupportedDocument("文件扩展名与内容不一致")
        return "docx"
    if ext == "docx":
        raise UnsupportedDocument("文件内容不是有效的 docx")
    if ext not in ("txt", "md", "markdown"):
        raise UnsupportedDocument("只支持 txt、md、docx 文件")
    if _decode_text(data) is None:
        raise UnsupportedDocument("文件内容不是文本，或编码无法识别")
    return "md" if ext in ("md", "markdown") else "txt"


def _normalize(text: str) -> str:
    return re.sub(r"\r\n?", "\n", text).strip()


def _table_to_text(table) -> str:
    rows = []
    for row in table.rows:
        cells = [c.text.replace("\n", " ").strip() for c in row.cells]
        rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows)


def _parse_docx(data: bytes) -> str:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    try:
        doc = Document(io.BytesIO(data))
    except Exception:
        raise UnsupportedDocument("docx 文件无法解析") from None
    parts: list[str] = []
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            para = Paragraph(child, doc)
            text = para.text.strip()
            if not text:
                continue
            style = (para.style.name if para.style is not None else "") or ""
            m = re.match(r"(?:Heading|标题)\s*(\d)", style)
            if style == "Title":
                parts.append(f"# {text}")
            elif m:
                parts.append(f"{'#' * min(int(m.group(1)), 6)} {text}")
            else:
                parts.append(text)
        elif tag == "tbl":
            parts.append(_table_to_text(Table(child, doc)))
    return "\n\n".join(parts)


def parse_document(filename: str | None, data: bytes) -> ParsedDocument:
    fmt = detect_format(filename, data)
    if fmt == "docx":
        text = _parse_docx(data)
    else:
        text = _decode_text(data) or ""
    text = _normalize(text)
    if not text:
        raise UnsupportedDocument("文件内容为空")
    return ParsedDocument(format=fmt, text=text)
