"""Excel Loader：``.xlsx`` / ``.xlsm`` / ``.xls`` → 每行一个 Document。"""

from __future__ import annotations

import logging
from pathlib import Path

from parser.base import BaseLoader, Document

logger = logging.getLogger(__name__)


class ExcelLoader(BaseLoader):
    """首行作表头；每行拼成「列名:值」，metadata 含 sheet / row。"""

    def __init__(self, read_only: bool = True) -> None:
        self.read_only = read_only

    def load(self, source: str) -> list[Document]:
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"excel file not found: {source}")

        # 旧版 OLE 可能被误标成 .xlsx，按魔数优先走 xlrd
        if path.suffix.lower() == ".xls" or _is_ole(path):
            return _load_xls(path)
        return _load_openpyxl(path, read_only=self.read_only)


def _is_ole(path: Path) -> bool:
    try:
        return path.read_bytes()[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    except OSError:
        return False


def _load_openpyxl(path: Path, *, read_only: bool) -> list[Document]:
    from openpyxl import load_workbook

    wb = load_workbook(filename=str(path), read_only=read_only, data_only=True)
    docs: list[Document] = []
    try:
        for sheet in wb.worksheets:
            rows = list(sheet.iter_rows(values_only=True))
            docs.extend(
                _rows_to_docs(
                    path,
                    sheet_title=sheet.title,
                    rows=rows,
                    excel_format="xlsx",
                )
            )
    finally:
        wb.close()
    return docs


def _load_xls(path: Path) -> list[Document]:
    """旧版 .xls（BIFF）：xlrd 读表，行模型与 xlsx 一致。"""
    try:
        import xlrd
    except ImportError as exc:
        raise ValueError("解析 .xls 需要安装 xlrd：pip install xlrd") from exc

    try:
        book = xlrd.open_workbook(str(path))
    except Exception as exc:  # noqa: BLE001
        logger.exception("legacy .xls parse failed path=%s", path.name)
        raise ValueError(f"解析 .xls 失败: {exc}") from exc

    docs: list[Document] = []
    for sheet in book.sheets():
        rows: list[tuple] = []
        for r in range(sheet.nrows):
            rows.append(tuple(sheet.cell_value(r, c) for c in range(sheet.ncols)))
        docs.extend(
            _rows_to_docs(
                path,
                sheet_title=sheet.name,
                rows=rows,
                excel_format="xls",
            )
        )
    return docs


def _rows_to_docs(
    path: Path,
    *,
    sheet_title: str,
    rows: list,
    excel_format: str,
) -> list[Document]:
    if not rows:
        return []
    headers = [_stringify(h) or f"col{i}" for i, h in enumerate(rows[0])]
    docs: list[Document] = []
    for row_idx, row in enumerate(rows[1:], start=2):  # Excel 行号：1 为表头
        values = list(row) if row is not None else []
        while len(values) < len(headers):
            values.append(None)
        text = "，".join(
            f"{h}：{_stringify(v)}"
            for h, v in zip(headers, values)
            if v is not None and str(v).strip() != ""
        ).strip()
        if not text:
            continue
        docs.append(
            Document(
                content=text,
                metadata={
                    "source": str(path),
                    "doc_type": "excel",
                    "excel_format": excel_format,
                    "content_class": "table_heavy",
                    "sheet": sheet_title,
                    "row": row_idx,
                    "table_enriched": True,
                    "embed_text": text,
                },
            )
        )
    return docs


def _stringify(value) -> str:
    if value is None:
        return ""
    return str(value).strip()
