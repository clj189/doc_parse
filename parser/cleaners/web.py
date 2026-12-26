"""网页清洗：trafilatura 已去导航；此处只做空白与不可见字符收尾。"""

from __future__ import annotations

from parser.base import Document
from parser.cleaners.common import finalize_text, map_contents


def clean(docs: list[Document]) -> list[Document]:
    return map_contents(docs, finalize_text)
