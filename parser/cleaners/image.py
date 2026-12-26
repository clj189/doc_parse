"""图片 OCR 清洗：不可见字符、多余空白；轻度 Unicode 规范化便于检索。"""

from __future__ import annotations

from parser.base import Document
from parser.cleaners.common import finalize_text, map_contents, normalize_unicode


def _clean_one(text: str) -> str:
    t = normalize_unicode(text)
    return finalize_text(t)


def clean(docs: list[Document]) -> list[Document]:
    return map_contents(docs, _clean_one)
