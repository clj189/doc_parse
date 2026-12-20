"""按真实字节嗅探 + 后缀分派 Loader。"""

from __future__ import annotations

import importlib
from pathlib import Path

from parser.base import BaseLoader
from parser.format_sniffer import FORMAT_TO_LOADER, sniff_format

_SUFFIX_MODULE: dict[str, tuple[str, str]] = {
    ".txt": ("parser.loaders.txt", "TextLoader"),
    ".md": ("parser.loaders.md", "MarkdownLoader"),
    ".markdown": ("parser.loaders.md", "MarkdownLoader"),
    ".csv": ("parser.loaders.csv_loader", "CSVLoader"),
    ".pdf": ("parser.loaders.pdf", "PDFLoader"),
    ".docx": ("parser.loaders.word", "WordLoader"),
    ".xlsx": ("parser.loaders.excel", "ExcelLoader"),
    ".xlsm": ("parser.loaders.excel", "ExcelLoader"),
    ".pptx": ("parser.loaders.anydoc_loader", "AnyDocLoader"),
    ".epub": ("parser.loaders.anydoc_loader", "AnyDocLoader"),
    ".odt": ("parser.loaders.anydoc_loader", "AnyDocLoader"),
    ".ods": ("parser.loaders.anydoc_loader", "AnyDocLoader"),
    ".odp": ("parser.loaders.anydoc_loader", "AnyDocLoader"),
    ".rtf": ("parser.loaders.anydoc_loader", "AnyDocLoader"),
    ".png": ("parser.loaders.image", "ImageLoader"),
    ".jpg": ("parser.loaders.image", "ImageLoader"),
    ".jpeg": ("parser.loaders.image", "ImageLoader"),
    ".webp": ("parser.loaders.image", "ImageLoader"),
    ".bmp": ("parser.loaders.image", "ImageLoader"),
    ".tif": ("parser.loaders.image", "ImageLoader"),
    ".tiff": ("parser.loaders.image", "ImageLoader"),
    # CAD（.dxf / .dwg）暂未开放，见 resolve_loader
}

_CAD_SUFFIXES = {".dxf", ".dwg"}


def _import_loader(module_name: str, class_name: str) -> type[BaseLoader]:
    mod = importlib.import_module(module_name)
    return getattr(mod, class_name)


def resolve_loader(path: Path, suffix: str) -> type[BaseLoader]:
    suf = (suffix or "").lower()
    if suf in _CAD_SUFFIXES:
        raise ValueError("CAD（.dxf / .dwg）暂未开放")
    try:
        data = Path(path).read_bytes()[:1_000_000]
    except Exception:  # noqa: BLE001
        data = b""
    fmt = sniff_format(data) if data else None
    if fmt and fmt in FORMAT_TO_LOADER and FORMAT_TO_LOADER.get(fmt) is not None:
        module_name, class_name = FORMAT_TO_LOADER[fmt]  # type: ignore[misc]
        return _import_loader(module_name, class_name)
    spec = _SUFFIX_MODULE.get(suf)
    if spec is None:
        raise ValueError(f"不支持的文件类型: {suf or '(无后缀)'}")
    return _import_loader(*spec)
