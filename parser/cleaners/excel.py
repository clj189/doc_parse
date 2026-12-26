"""Excel 清洗：单元格行文本空白收尾；丢掉清洗后为空的行。"""

from __future__ import annotations

from parser.base import Document
from parser.cleaners.common import finalize_text, map_contents


def _clean_one(text: str) -> str:
    # 行模型：不做激进空行压缩，只收尾空白与不可见字符
    return finalize_text(text, collapse_blanks=True)


def clean(docs: list[Document]) -> list[Document]:
    return map_contents(docs, _clean_one)
