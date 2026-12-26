"""Word Loader：``.docx`` / ``.doc`` → 整篇一个 Document。"""

from __future__ import annotations

import logging
from pathlib import Path

from parser.base import BaseLoader, Document

logger = logging.getLogger(__name__)


class WordLoader(BaseLoader):
    """Word 统一入口：docx 走结构抽取；doc 走可读文本抽取。"""

    def load(self, source: str) -> list[Document]:
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"word file not found: {source}")

        # 旧版 OLE 可能被误标成 .docx，按魔数优先走 legacy 路径
        if path.suffix.lower() == ".doc" or _is_ole(path):
            return _load_doc(path)
        return _load_docx(path)


def _is_ole(path: Path) -> bool:
    try:
        return path.read_bytes()[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    except OSError:
        return False


def _load_docx(path: Path) -> list[Document]:
    """按文档顺序抽取段落与表格，用空行拼成整篇。"""
    from docx import Document as DocxDocument
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    docx = DocxDocument(str(path))
    parts: list[str] = []

    for block in _iter_block_items(docx):
        if isinstance(block, Paragraph):
            text = (block.text or "").strip()
            if not text:
                continue
            lvl = _heading_level(block)
            if lvl is not None:
                # 标题层级提升：用 #/## 标记 H1-H6
                parts.append(f"{'#' * max(1, min(lvl, 6))} {text}")
            else:
                parts.append(text)
        elif isinstance(block, Table):
            # 表格 → markdown，便于切分层整块保留
            md = _table_to_markdown(block)
            if md:
                parts.append(md)

    body = "\n\n".join(parts).strip()
    if not body:
        return []
    return [
        Document(
            content=body,
            metadata={
                "source": str(path),
                "doc_type": "word",
                "word_format": "docx",
            },
        )
    ]


def _load_doc(path: Path) -> list[Document]:
    """旧版 .doc（OLE）：纯 Python 抽可读文本（无版面/表格结构）。"""
    try:
        from legacy_doc import extract_text
    except ImportError as exc:
        raise ValueError(
            "解析 .doc 需要安装 legacy-doc：pip install legacy-doc"
        ) from exc

    data = path.read_bytes()
    try:
        result = extract_text(data)
    except Exception as exc:  # noqa: BLE001
        logger.exception("legacy .doc parse failed path=%s", path.name)
        raise ValueError(f"解析 .doc 失败: {exc}") from exc

    body = (getattr(result, "text", None) or str(result) or "").strip()
    body = body.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not body:
        return []
    return [
        Document(
            content=body,
            metadata={
                "source": str(path),
                "doc_type": "word",
                "word_format": "doc",
            },
        )
    ]


def _iter_block_items(parent):
    """按文档顺序产出段落与表格（借鉴 Clear iter_block_items）。"""
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    body = parent.element.body
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, parent)
        elif child.tag == qn("w:tbl"):
            yield Table(child, parent)


def _heading_level(paragraph) -> int | None:
    from docx.enum.style import WD_STYLE_TYPE

    style = paragraph.style
    if style is None:
        return None
    name = (style.name or "").lower()
    if name.startswith("heading"):
        parts = name.split()
        if len(parts) >= 2 and parts[-1].isdigit():
            return int(parts[-1])
    if style.type == WD_STYLE_TYPE.PARAGRAPH and "标题" in (style.name or ""):
        digits = "".join(ch for ch in style.name if ch.isdigit())
        if digits:
            return int(digits)
    return None


def _table_header_cells(table) -> list[str]:
    if not table.rows:
        return []
    return [_cell_text(c) or f"col{i}" for i, c in enumerate(table.rows[0].cells)]


def _table_to_markdown(table) -> str:
    """docx 表格 → markdown 管道表；空表返回空串。"""
    if not table.rows:
        return ""
    headers = _table_header_cells(table)
    if not headers:
        return ""

    lines = [
        "| " + " | ".join(_escape_cell(h) for h in headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    has_data = False
    for row in table.rows[1:]:
        values = [_escape_cell(_cell_text(c)) for c in row.cells]
        while len(values) < len(headers):
            values.append("")
        values = values[: len(headers)]
        if not any(v.strip() for v in values):
            continue
        lines.append("| " + " | ".join(values) + " |")
        has_data = True
    if not has_data:
        return ""
    return "\n".join(lines)


def _escape_cell(text: str) -> str:
    """转义会破坏管道表结构的字符（竖线、换行）。"""
    return (text or "").replace("|", "\\|").replace("\n", "<br>").strip()


def _cell_text(cell) -> str:
    return (cell.text or "").strip()
