"""字节级格式嗅探：按文件真实字节（而非后缀名）判定文档格式。

用户常改后缀；嗅探还原真实格式后再映射到 ``ParseCategory``，避免误路由。
纯标准库：魔数（PDF / ZIP / OLE / RTF / XML / HTML）→ ZIP 再按内部结构细分。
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

    优先用 ``mimetype`` 判定 ODF/EPUB，再按目录结构判定 OOXML。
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

    # 2) OOXML 按目录结构判定（docx/xlsx/pptx 均可能含 xlsx 的 xl/，故顺序很重要）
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
# 嗅探格式 → ParseCategory（字符串 key，与 parser.dispatch.ParseCategory 对齐）
# --------------------------------------------------------------------------- #
# 白名单内才有类别；None = 已识别但不支持，分发层直接拒绝。
# 仅含 sniff_format 可能返回的 key；后缀白名单见 dispatch._SUFFIX_CATEGORY。
# None = 已识别但不支持。ole 在 dispatch 里按后缀放行 .doc/.xls/.ppt。
FORMAT_TO_CATEGORY: dict[str, str | None] = {
    "pdf": "pdf",
    "docx": "word",
    "xlsx": "excel",
    "pptx": "ppt",
    "html": "passthrough",
    "epub": None,
    "odt": None,
    "ods": None,
    "odp": None,
    "rtf": None,
    "zip": None,
    "xml": None,
}
