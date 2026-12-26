"""各格式 Loader：读入源文件 / URL → Document 列表。

使用 ``__getattr__`` 懒加载，避免 ``import parser.loaders`` 时一并拉起重型依赖。
CAD 在 ``parser.cad``，不经本包分发（暂未开放）。
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "ExcelLoader",
    "ImageLoader",
    "PDFLoader",
    "PlainTextLoader",
    "PptLoader",
    "WebLoader",
    "WordLoader",
]

_LAZY: dict[str, tuple[str, str]] = {
    "PlainTextLoader": ("parser.loaders.plain", "PlainTextLoader"),
    "WebLoader": ("parser.loaders.web", "WebLoader"),
    "PDFLoader": ("parser.loaders.pdf", "PDFLoader"),
    "WordLoader": ("parser.loaders.word", "WordLoader"),
    "ExcelLoader": ("parser.loaders.excel", "ExcelLoader"),
    "PptLoader": ("parser.loaders.ppt", "PptLoader"),
    "ImageLoader": ("parser.loaders.image", "ImageLoader"),
}


def __getattr__(name: str) -> Any:
    if name not in _LAZY:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr = _LAZY[name]
    import importlib

    mod = importlib.import_module(module_name)
    value = getattr(mod, attr)
    globals()[name] = value
    return value
