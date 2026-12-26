"""按真实字节嗅探 + 后缀分派到 ParseCategory，再落到独立 Loader。

HTTP 入口不拆；内部分类是后续「每类不同处理逻辑」的单一分发点。
只路由项目明确支持的类型，其余直接拒绝。
"""

from __future__ import annotations

import importlib
from enum import Enum
from pathlib import Path

from parser.base import BaseLoader
from parser.format_sniffer import FORMAT_TO_CATEGORY, sniff_format


class ParseCategory(str, Enum):
    """解析类别：一类一条处理路径（仅白名单内类型）。"""

    PASSTHROUGH = "passthrough"  # txt/md/csv/html — 免解析，整篇直出
    PDF = "pdf"
    WORD = "word"
    EXCEL = "excel"
    PPT = "ppt"
    IMAGE = "image"
    WEB = "web"
    CAD = "cad"  # 暂未开放


# 白名单后缀 → 类别
_SUFFIX_CATEGORY: dict[str, ParseCategory] = {
    ".txt": ParseCategory.PASSTHROUGH,
    ".md": ParseCategory.PASSTHROUGH,
    ".markdown": ParseCategory.PASSTHROUGH,
    ".csv": ParseCategory.PASSTHROUGH,
    ".html": ParseCategory.PASSTHROUGH,
    ".htm": ParseCategory.PASSTHROUGH,
    ".pdf": ParseCategory.PDF,
    ".doc": ParseCategory.WORD,
    ".docx": ParseCategory.WORD,
    ".xls": ParseCategory.EXCEL,
    ".xlsx": ParseCategory.EXCEL,
    ".xlsm": ParseCategory.EXCEL,
    ".ppt": ParseCategory.PPT,
    ".pptx": ParseCategory.PPT,
    ".png": ParseCategory.IMAGE,
    ".jpg": ParseCategory.IMAGE,
    ".jpeg": ParseCategory.IMAGE,
    ".dxf": ParseCategory.CAD,
    ".dwg": ParseCategory.CAD,
}

SUPPORTED_SUFFIXES: frozenset[str] = frozenset(
    s for s, c in _SUFFIX_CATEGORY.items() if c is not ParseCategory.CAD
)

# 类别 → Loader（web 由 run_job 按 URL 直接走）
CATEGORY_TO_LOADER: dict[ParseCategory, tuple[str, str]] = {
    ParseCategory.PASSTHROUGH: ("parser.loaders.plain", "PlainTextLoader"),
    ParseCategory.PDF: ("parser.loaders.pdf", "PDFLoader"),
    ParseCategory.WORD: ("parser.loaders.word", "WordLoader"),
    ParseCategory.EXCEL: ("parser.loaders.excel", "ExcelLoader"),
    ParseCategory.PPT: ("parser.loaders.ppt", "PptLoader"),
    ParseCategory.IMAGE: ("parser.loaders.image", "ImageLoader"),
    ParseCategory.WEB: ("parser.loaders.web", "WebLoader"),
}


def _import_loader(module_name: str, class_name: str) -> type[BaseLoader]:
    mod = importlib.import_module(module_name)
    return getattr(mod, class_name)


def resolve_category(path: Path, suffix: str) -> ParseCategory:
    """嗅探优先，失败再按后缀；不在白名单内则拒绝。"""
    suf = (suffix or "").lower()
    if suf in {".dxf", ".dwg"}:
        return ParseCategory.CAD
    try:
        # ZIP 中央目录在文件尾，截断会导致 OOXML 误判为通用 zip 并被拒
        data = Path(path).read_bytes()
    except Exception:  # noqa: BLE001
        data = b""
    fmt = sniff_format(data) if data else None
    # 旧版 OLE（.doc/.xls/.ppt 魔数相同）靠后缀区分；兼容误标成新后缀
    if fmt == "ole":
        if suf in {".doc", ".docx"}:
            return ParseCategory.WORD
        if suf in {".xls", ".xlsx", ".xlsm"}:
            return ParseCategory.EXCEL
        if suf in {".ppt", ".pptx"}:
            return ParseCategory.PPT
        raise ValueError(
            f"旧版 OLE 文档仅支持 .doc / .xls / .ppt，不支持: {suf or 'ole'}"
        )
    if fmt is not None and fmt in FORMAT_TO_CATEGORY:
        key = FORMAT_TO_CATEGORY[fmt]
        if key is not None:
            try:
                return ParseCategory(key)
            except ValueError as exc:
                raise ValueError(f"不支持的文件类型: {fmt}") from exc
        # 通用 zip：可能是截断/损坏误报；白名单后缀时回退后缀分派
        if fmt == "zip" and suf in _SUFFIX_CATEGORY:
            cat = _SUFFIX_CATEGORY[suf]
            if cat is not ParseCategory.CAD:
                return cat
        raise ValueError(f"不支持的文件类型: {fmt}")
    if suf in _SUFFIX_CATEGORY:
        return _SUFFIX_CATEGORY[suf]
    raise ValueError(f"不支持的文件类型: {suf or '(无后缀)'}")


def loader_for(category: ParseCategory) -> type[BaseLoader]:
    """按类别取 Loader 类；CAD 拒绝。"""
    if category is ParseCategory.CAD:
        raise ValueError("CAD（.dxf / .dwg）暂未开放")
    spec = CATEGORY_TO_LOADER.get(category)
    if spec is None:
        raise ValueError(f"无可用 Loader 的解析类别: {category}")
    return _import_loader(*spec)

