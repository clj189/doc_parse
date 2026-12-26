"""PPT 清洗：空白收尾 + 压幻灯片内连续重复行（母版文案）。"""

from __future__ import annotations

from parser.base import Document
from parser.cleaners.common import finalize_text, map_contents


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


def _clean_one(text: str) -> str:
    t = finalize_text(text)
    t = _dedupe_consecutive_lines(t)
    return finalize_text(t)


def clean(docs: list[Document]) -> list[Document]:
    return map_contents(docs, _clean_one)
