"""PDF 清洗：空白收尾 + 去纯页码块 + 压连续重复行（页眉页脚常见）。"""

from __future__ import annotations

import re

from parser.base import Document
from parser.cleaners.common import finalize_text, map_contents

_PAGE_NUM_RE = re.compile(
    r"^(?:"
    r"[-–—]?\s*\d{1,4}\s*[-–—]?"  # 12 / -12-
    r"|第\s*\d{1,4}\s*页"
    r"|page\s*\d{1,4}(?:\s*/\s*\d{1,4})?"
    r")$",
    re.IGNORECASE,
)


def _dedupe_consecutive_lines(text: str) -> str:
    lines = text.split("\n")
    out: list[str] = []
    prev: str | None = None
    for ln in lines:
        key = ln.strip()
        if key and key == prev:
            continue
        out.append(ln)
        prev = key if key else None
    return "\n".join(out)


def _drop_page_number_only(text: str) -> str:
    lines = text.split("\n")
    kept = [ln for ln in lines if not _PAGE_NUM_RE.match(ln.strip())]
    return "\n".join(kept)


def _clean_one(text: str) -> str:
    t = finalize_text(text)
    t = _drop_page_number_only(t)
    t = _dedupe_consecutive_lines(t)
    return finalize_text(t)


def clean(docs: list[Document]) -> list[Document]:
    docs = map_contents(docs, _clean_one)
    # 整篇只剩页码之类时已在 map 中丢弃；再丢极短噪声块（非标题）
    out: list[Document] = []
    for d in docs:
        text = (d.content or "").strip()
        meta = d.metadata or {}
        if meta.get("is_heading"):
            out.append(d)
            continue
        if len(text) < 2:
            continue
        out.append(d)
    return out
