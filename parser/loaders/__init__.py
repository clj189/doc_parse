"""各格式 Loader：读入源文件 / URL → Document 列表。

使用 ``__getattr__`` 懒加载，避免 ``import parser.loaders`` 时一并拉起
pymupdf / openpyxl / pandas / trafilatura。
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "AnyDocLoader",
    "CSVLoader",
    "CadLoader",
    "ExcelLoader",
    "ImageLoader",
    "MarkdownLoader",
    "PDFLoader",
    "TextLoader",
    "WebLoader",
    "WordLoader",
]

_LAZY: dict[str, tuple[str, str]] = {
    "TextLoader": ("parser.loaders.txt", "TextLoader"),
    "MarkdownLoader": ("parser.loaders.md", "MarkdownLoader"),
    "WebLoader": ("parser.loaders.web", "WebLoader"),
    "PDFLoader": ("parser.loaders.pdf", "PDFLoader"),
    "WordLoader": ("parser.loaders.word", "WordLoader"),
    "ExcelLoader": ("parser.loaders.excel", "ExcelLoader"),
    "ImageLoader": ("parser.loaders.image", "ImageLoader"),
    "CadLoader": ("parser.loaders.cad", "CadLoader"),
    "CSVLoader": ("parser.loaders.csv_loader", "CSVLoader"),
    "AnyDocLoader": ("parser.loaders.anydoc_loader", "AnyDocLoader"),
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
