"""Excel Loader：每个 sheet 的每一数据行 → 一个 Document。"""

from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from parser.base import BaseLoader, Document


class ExcelLoader(BaseLoader):
    """首行作表头；每行拼成「列名:值」，metadata 含 sheet / row。"""

    def __init__(self, read_only: bool = True) -> None:
        self.read_only = read_only

    def load(self, source: str) -> list[Document]:
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"excel file not found: {source}")

        wb = load_workbook(filename=str(path), read_only=self.read_only, data_only=True)
        docs: list[Document] = []
        try:
            for sheet in wb.worksheets:
                rows = list(sheet.iter_rows(values_only=True))
                if not rows:
                    continue
                headers = [_stringify(h) or f"col{i}" for i, h in enumerate(rows[0])]
                for row_idx, row in enumerate(rows[1:], start=2):  # Excel 行号从 1 起，1 为表头
                    values = list(row) if row is not None else []
                    # 对齐列数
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
                                "content_class": "table_heavy",  # §23.9.5：收敛到 TABLE_HEAVY 策略
                                "sheet": sheet.title,
                                "row": row_idx,
                                "table_enriched": True,  # 已是自然语言行，跳过二次富化
                                "embed_text": text,
                            },
                        )
                    )
        finally:
            wb.close()
        return docs


def _stringify(value) -> str:
    if value is None:
        return ""
    return str(value).strip()
