"""字节级格式嗅探：按文件真实字节（而非后缀名）判定文档格式。

为什么需要它（借鉴 Firecrawl/anydoc 的 ``to_markdown`` 哲学）：
- 用户常把文件改名（如把 ``real.pptx`` 存成 ``资料.pdf``），按后缀分派会误路由或拒收；
- 按字节头嗅探能还原真实格式，避免「后缀错乱 → 解析失败 / 拒收」。

设计原则（零新依赖、纯标准库）：
- 先看前导魔数（PDF / ZIP / OLE-CFB / RTF / XML / HTML）；
- ZIP 家族再读内部 ``namelist()`` 细分 OOXML(docx/xlsx/pptx) 与 ODF(odt/ods/odp) 与 EPUB；
- ODF/EPUB 的 ``mimetype`` 入口是其权威标识（与 anydoc 同样做法）；
- 输出**规范化格式 key**（pdf/docx/xlsx/pptx/epub/odt/ods/odp/rtf/...），
  再由 ``FORMAT_TO_LOADER`` 映射到具体 Loader，分派逻辑与嗅探解耦。
"""

from __future__ import annotations

import io
import zipfile

# --------------------------------------------------------------------------- #
# 魔数常量
# --------------------------------------------------------------------------- #
_PDF_MAGIC = b"%PDF"
_ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")  # local/empty/spanned
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # Compound File Binary (旧 Office)
_RTF_MAGIC = b"{\\rtf"  # 旧版 rtf 也常带版本号 {\\rtf1
_HTML_MAGIC_1 = b"<!DOCTYPE html"
_HTML_MAGIC_2 = b"<html"


def _looks_like_zip(data: bytes) -> bool:
    return any(data.startswith(m) for m in _ZIP_MAGICS)


def _sniff_zip_subtype(data: bytes) -> str:
    """ZIP 家族细分：EPUB / ODF(odt/ods/odp) / OOXML(docx/xlsx/pptx) / 通用 zip。

    与 anydoc 一致：优先用 ``mimetype`` 入口判定 ODF/EPUB，再按目录结构判定 OOXML。
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception:
        return "zip"
    try:
        names = set(zf.namelist())
    except Exception:
        return "zip"

    # 1) ODF / EPUB 以 ``mimetype`` 文件为权威标识
    if "mimetype" in names:
        try:
            mt = (zf.read("mimetype") or b"").decode("utf-8", "ignore").strip()
        except Exception:
            mt = ""
        if mt == "application/epub+zip":
            return "epub"
        if mt.startswith("application/vnd.oasis.opendocument.text"):
            return "odt"
        if mt.startswith("application/vnd.oasis.opendocument.spreadsheet"):
            return "ods"
        if mt.startswith("application/vnd.oasis.opendocument.presentation"):
            return "odp"

    # 2) OOXML 按目录结构判定（docx/xlsx/pptx 均可能含 xlsx 的 xl/，故顺序很关键）
    has_ppt = any(n.startswith("ppt/") for n in names)
    has_xl = any(n.startswith("xl/") for n in names)
    has_word = any(n.startswith("word/") for n in names)
    if has_ppt:
        return "pptx"
    if has_xl:
        return "xlsx"  # 同时覆盖 .xlsm
    if has_word:
        return "docx"
    return "zip"  # 其它 ZIP（如 jar/apk/zip 压缩包），不作为文档处理


def sniff_format(data: bytes) -> str | None:
    """按字节判定文档的规范化格式 key；无法识别返回 ``None``。

    ``data`` 传完整文件字节即可（ZIP 细分需要读内部条目名，故建议传全量）。
    """
    if not data:
        return None
    # 去前导空白（部分文件头部有 BOM/空行）
    head = data.lstrip()[:64]
    if head.startswith(_PDF_MAGIC):
        return "pdf"
    if _looks_like_zip(data):
        return _sniff_zip_subtype(data)
    if data.startswith(_OLE_MAGIC):
        # 旧版 .doc/.xls/.ppt 均为 OLE，无法仅凭魔数区分具体类型
        return "ole"
    if head.startswith(_RTF_MAGIC):
        return "rtf"
    if head.startswith(b"<?xml"):
        return "xml"
    if head[:20].lower().startswith(_HTML_MAGIC_1.lower()) or head.lower().startswith(
        _HTML_MAGIC_2
    ):
        return "html"
    return None


# --------------------------------------------------------------------------- #
# 嗅探格式 → Loader 映射
# --------------------------------------------------------------------------- #
# 关键约束：pdf/docx/xlsx 走现有**强** Loader（PDF 双栏重排/章节/OCR、Word/Excel
# 已优化），**绝不**路由到 AnyDocLoader（避免 anydoc 那种「丢失版面/章节」退化）。
# 只有「现有摄入层完全不支持」的格式（pptx/epub/odt/ods/odp/rtf）才交给 AnyDocLoader。
FORMAT_TO_LOADER: dict[str, tuple[str, str] | None] = {
    # 现有强 Loader
    "pdf": ("parser.loaders.pdf", "PDFLoader"),
    "docx": ("parser.loaders.word", "WordLoader"),
    "xlsx": ("parser.loaders.excel", "ExcelLoader"),
    "xlsm": ("parser.loaders.excel", "ExcelLoader"),
    # 缺失格式 → 原生 AnyDocLoader 补齐
    "pptx": ("parser.loaders.anydoc_loader", "AnyDocLoader"),
    "epub": ("parser.loaders.anydoc_loader", "AnyDocLoader"),
    "odt": ("parser.loaders.anydoc_loader", "AnyDocLoader"),
    "ods": ("parser.loaders.anydoc_loader", "AnyDocLoader"),
    "odp": ("parser.loaders.anydoc_loader", "AnyDocLoader"),
    "rtf": ("parser.loaders.anydoc_loader", "AnyDocLoader"),
    # 文本类（误命名兜底）
    "csv": ("parser.loaders.csv_loader", "CSVLoader"),
    "txt": ("parser.loaders.txt", "TextLoader"),
    "md": ("parser.loaders.md", "MarkdownLoader"),
    "markdown": ("parser.loaders.md", "MarkdownLoader"),
    "html": ("parser.loaders.md", "MarkdownLoader"),
    # 图片类（误命名兜底）
    "png": ("parser.loaders.image", "ImageLoader"),
    "jpg": ("parser.loaders.image", "ImageLoader"),
    "jpeg": ("parser.loaders.image", "ImageLoader"),
    "webp": ("parser.loaders.image", "ImageLoader"),
    "bmp": ("parser.loaders.image", "ImageLoader"),
    "tif": ("parser.loaders.image", "ImageLoader"),
    "tiff": ("parser.loaders.image", "ImageLoader"),
    # 无法作为文档解析的
    "zip": None,  # 通用压缩包
    "ole": ("parser.loaders.anydoc_loader", "AnyDocLoader"),  # 旧版 Office → 清晰报错
    "xml": None,
}


def is_supported_format(fmt: str | None) -> bool:
    """该嗅探格式是否有可路由的 Loader（None 表示不支持）。"""
    if not fmt:
        return False
    target = FORMAT_TO_LOADER.get(fmt)
    return target is not None
