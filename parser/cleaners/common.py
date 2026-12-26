"""跨类型共用的轻量文本收尾（空白 / 换行 / 空文档）。"""

from __future__ import annotations

import re
import unicodedata

from parser.base import Document

# 零宽字符、BOM 等
_INVISIBLE_RE = re.compile(
    "[\ufeff\u200b\u200c\u200d\u2060\u00ad]"
)
# 行内多余空白（不含换行）
_INLINE_SPACE_RE = re.compile(r"[^\S\n]{2,}")


def normalize_newlines(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def strip_invisible(text: str) -> str:
    return _INVISIBLE_RE.sub("", text or "")


def collapse_blank_lines(text: str, *, max_gap: int = 1) -> str:
    """连续空行压缩：max_gap=1 表示段落间最多一个空行。"""
    text = normalize_newlines(text)
    if max_gap <= 0:
        return re.sub(r"\n+", "\n", text)
    # max_gap=1 → 最多 \n\n
    return re.sub(r"\n{" + str(max_gap + 2) + r",}", "\n" * (max_gap + 1), text)


def collapse_inline_spaces(text: str) -> str:
    return _INLINE_SPACE_RE.sub(" ", text or "")


def normalize_unicode(text: str) -> str:
    """NFKC：全角数字/字母等到兼容形式，便于检索。"""
    return unicodedata.normalize("NFKC", text or "")


def finalize_text(text: str, *, collapse_blanks: bool = True) -> str:
    """通用收尾：不可见字符 → 换行 → 行内空白 → 空行压缩 → strip。"""
    t = strip_invisible(text)
    t = normalize_newlines(t)
    t = collapse_inline_spaces(t)
    if collapse_blanks:
        t = collapse_blank_lines(t, max_gap=1)
    return t.strip()


def drop_empty_docs(docs: list[Document]) -> list[Document]:
    out: list[Document] = []
    for d in docs:
        if (d.content or "").strip():
            out.append(d)
    return out


def map_contents(
    docs: list[Document],
    fn,
) -> list[Document]:
    """对每个 Document.content 应用 fn，空结果丢弃。"""
    out: list[Document] = []
    for d in docs:
        text = fn(d.content or "")
        if not (text or "").strip():
            continue
        d.content = text
        out.append(d)
    return out
