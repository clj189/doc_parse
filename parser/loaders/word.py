"""Word Loader：整篇拼成一个 Document，交由 Splitter 做窗口切分。"""

from __future__ import annotations

from pathlib import Path

from docx import Document as DocxDocument
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from parser.base import BaseLoader, Document


class WordLoader(BaseLoader):
    """按文档顺序抽取段落与表格行，用空行拼成整篇再入库。

    不再「一段一个 Document」：短段会各自透传成碎块。表格行仍保留为文本行。
    """

    def load(self, source: str) -> list[Document]:
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"word file not found: {source}")

        docx = DocxDocument(str(path))
        parts: list[str] = []

        for block in _iter_block_items(docx):
            if isinstance(block, Paragraph):
                text = (block.text or "").strip()
                if not text:
                    continue
                lvl = _heading_level(block)
                if lvl is not None:
                    # 标题层级提升（anydoc 借鉴项③）：用 #/## 标记 H1-H6 层级，
                    # 既让递归切分器把短标题与其正文合并进同一块，又使检索结果
                    # 可见层级结构（此前标题被拍平、与正文无差别）。
                    parts.append(f"{'#' * max(1, min(lvl, 6))} {text}")
                else:
                    parts.append(text)
            elif isinstance(block, Table):
                # ⑤ 表格结构保留：输出标准 markdown 表格（表头 + 分隔行 + 数据行），
                # 而非旧的「列名:值 | 列名:值」拍平散行。
                # 拍平后表格在切分层不可识别，会被 512 字符窗口从中间截断；
                # 标准 markdown 表可被 block_extractor 认成原子块整块入库，
                # 超长时按行分片且每片重复表头，与 PDF 表格抽取口径一致。
                md = _table_to_markdown(block)
                if md:
                    parts.append(md)

        body = "\n\n".join(parts).strip()
        if not body:
            return []
        return [
            Document(
                content=body,
                metadata={"source": str(path), "doc_type": "word"},
            )
        ]


def _iter_block_items(parent: DocxDocument):
    """按文档顺序产出段落与表格（借鉴 Clear iter_block_items）。"""
    body = parent.element.body
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, parent)
        elif child.tag == qn("w:tbl"):
            yield Table(child, parent)


def _heading_level(paragraph: Paragraph) -> int | None:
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


def _table_header_cells(table: Table) -> list[str]:
    if not table.rows:
        return []
    return [_cell_text(c) or f"col{i}" for i, c in enumerate(table.rows[0].cells)]


def _table_to_markdown(table: Table) -> str:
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
        # 对齐列数：合并单元格 / 缺列时补空，保证每行管道数一致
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
