"""解析后清洗：按 ParseCategory 分派到各类型 cleaner。

流水线：Loader 抽取 → ``clean_documents(category, docs)`` → 写结果。
通用收尾在 ``common``；各类型在对应模块里做专项逻辑。
"""

from __future__ import annotations

from collections.abc import Callable

from parser.base import Document
from parser.cleaners import excel, image, pdf, plain, ppt, web, word
from parser.dispatch import ParseCategory

CleanFn = Callable[[list[Document]], list[Document]]

_CATEGORY_CLEANER: dict[ParseCategory, CleanFn] = {
    ParseCategory.PASSTHROUGH: plain.clean,
    ParseCategory.PDF: pdf.clean,
    ParseCategory.WORD: word.clean,
    ParseCategory.EXCEL: excel.clean,
    ParseCategory.PPT: ppt.clean,
    ParseCategory.IMAGE: image.clean,
    ParseCategory.WEB: web.clean,
}


def clean_documents(category: ParseCategory, docs: list[Document]) -> list[Document]:
    """按类别清洗；未知类别只做 plain 级收尾。"""
    fn = _CATEGORY_CLEANER.get(category, plain.clean)
    return fn(docs or [])
