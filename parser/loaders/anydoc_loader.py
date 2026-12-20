"""AnyDocLoader：补齐 rag_flow 摄入层「完全不支持」的办公文档格式。

背景：调研 Firecrawl/anydoc（Rust 写的「任意文档 → Markdown」库）后，
发现其「按字节嗅探真实格式、统一转 Markdown」的思路值得借鉴，但：
- anydoc 官方 wheel 仅提供 <3.11 的版本，本机 conda 是 Python 3.12，**装不上**；
- 且 anydoc 对 PDF 会丢失版面/章节/OCR 元数据，反而比 rag_flow 现有 PDFLoader 弱。

因此本类用**原生纯 Python 库**实现同一目标（名字沿用 anydoc 的命名），
覆盖吸入层白名单里缺失的格式：PPTX / EPUB / ODT / ODS / ODP / RTF。
PDF/DOCX/XLSX 仍走各自更强的现有 Loader（见 format_sniffer.FORMAT_TO_LOADER）。

分派方式：优先用构造时传入的 ``format_hint``，否则自检文件字节（sniff_format）。
这样无论从 format_sniffer 路由进来，还是被直接按后缀实例化，都能正确解析。

不支持的格式（旧版 OLE 的 .doc/.xls/.ppt、未知 ZIP 等）给出**清晰报错**，
提示用 LibreOffice 转成新版格式，而非静默失败。
"""

from __future__ import annotations

import logging
from pathlib import Path

from parser.base import BaseLoader, Document
from parser.format_sniffer import sniff_format

logger = logging.getLogger(__name__)


class AnyDocLoader(BaseLoader):
    """补齐缺失办公格式的 Loader（原生实现，不依赖 anydoc）。"""

    def __init__(self, format_hint: str | None = None):
        # format_hint 由 format_sniffer 路由时传入（pptx/epub/odt/...）；
        # 为 None 时自检文件字节。
        self.format_hint = format_hint

    # ------------------------------------------------------------------ #
    # 公共入口
    # ------------------------------------------------------------------ #
    def load(self, source: str) -> list[Document]:
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"anydoc file not found: {source}")

        data = path.read_bytes()
        fmt = self.format_hint or sniff_format(data)
        if not fmt:
            raise ValueError(
                f"AnyDocLoader 无法识别文件真实格式（已嗅探仍未知）: {path.name}"
            )

        try:
            if fmt == "pptx":
                return self._load_pptx(path)
            if fmt == "epub":
                return self._load_epub(path)
            if fmt in ("odt", "ods", "odp"):
                return self._load_odf(path, fmt)
            if fmt == "rtf":
                return self._load_rtf(data, path)
            if fmt == "ole":
                raise ValueError(
                    "检测到旧版 OLE 文档（.doc/.xls/.ppt 等二进制格式）。\n"
                    "本摄入层暂不支持，请用 LibreOffice / WPS 将其转换为 "
                    "docx / xlsx / pptx 后重新上传。"
                )
        except ValueError:
            raise
        except Exception as exc:
            logger.exception("AnyDocLoader 解析 %s (fmt=%s) 失败", path.name, fmt)
            raise ValueError(f"AnyDocLoader 解析 {path.name} 失败: {exc}") from exc

        raise ValueError(
            f"AnyDocLoader 不支持的格式: {fmt}（文件 {path.name}）。\n"
            "支持的缺失格式：pptx / epub / odt / ods / odp / rtf。"
        )

    # ------------------------------------------------------------------ #
    # PPTX（python-pptx）— §25.18：备注 + 图 caption + 每页一 Document
    # ------------------------------------------------------------------ #
    def _load_pptx(self, path: Path) -> list[Document]:
        from pptx import Presentation

        prs = Presentation(str(path))
        docs: list[Document] = []
        for idx, slide in enumerate(prs.slides, 1):
            lines: list[str] = []
            had_generated_caption = False
            for shape in _iter_pptx_shapes(slide.shapes):
                if getattr(shape, "has_text_frame", False):
                    text = (shape.text_frame.text or "").strip()
                    if text:
                        lines.append(text)
                if getattr(shape, "has_table", False):
                    tbl = shape.table
                    for row in tbl.rows:
                        cells = [c.text.strip() for c in row.cells]
                        line = " | ".join(c for c in cells if c)
                        if line:
                            lines.append(line)
                caption, generated = _pptx_picture_caption(shape)
                if caption is not None:
                    lines.append(f"【图：{caption}】" if caption else "【图】")
                    if generated:
                        had_generated_caption = True

            notes = _pptx_slide_notes(slide)
            if notes:
                lines.append(f"> 备注：{notes}")

            if not lines:
                # 全空页（无字/表/图/备注）仍丢弃；纯图页靠【图】占位已非空
                continue

            body = f"## 幻灯片 {idx}\n" + "\n".join(lines)
            meta: dict = {
                "source": str(path),
                "doc_type": "pptx",
                "slide_index": idx,
            }
            if had_generated_caption:
                meta["is_generated_caption"] = True
            docs.append(Document(content=body, metadata=meta))
        return docs

    # ------------------------------------------------------------------ #
    # EPUB（ebooklib + bs4）
    # ------------------------------------------------------------------ #
    def _load_epub(self, path: Path) -> list[Document]:
        import ebooklib
        from ebooklib import epub

        book = epub.read_epub(str(path))
        parts: list[str] = []
        for item in book.get_items_of_type(ebooklib.ITEM_DOCUMENT):
            html = (item.get_content() or b"").decode("utf-8", "ignore")
            text = _html_to_text(html)
            if text.strip():
                parts.append(text.strip())

        body = "\n\n".join(parts).strip()
        if not body:
            return []
        return [
            Document(content=body, metadata={"source": str(path), "doc_type": "epub"})
        ]

    # ------------------------------------------------------------------ #
    # ODF：ODT / ODS / ODP（zipfile + lxml，零新依赖）
    # ------------------------------------------------------------------ #
    def _load_odf(self, path: Path, fmt: str) -> list[Document]:
        import zipfile

        import lxml.etree as ET

        # ODF 内部文本均存放在 content.xml（路径因类型而异）
        target = {
            "odt": "content.xml",
            "ods": "xl/content.xml",
            "odp": "presentation/content.xml",
        }.get(fmt, "content.xml")

        with zipfile.ZipFile(str(path)) as zf:
            xml = zf.read(target)

        root = ET.fromstring(xml)
        # 抽取所有带非空文本的节点（段落/标题/单元格），保持文档顺序
        texts = [
            (t.text or "").strip()
            for t in root.iter()
            if t.text and (t.text or "").strip()
        ]
        body = "\n\n".join(texts).strip()
        if not body:
            return []
        return [
            Document(content=body, metadata={"source": str(path), "doc_type": fmt})
        ]

    # ------------------------------------------------------------------ #
    # RTF（striprtf 还原纯文本）
    # ------------------------------------------------------------------ #
    def _load_rtf(self, data: bytes, path: Path) -> list[Document]:
        from striprtf.striprtf import rtf_to_text

        text = rtf_to_text(data.decode("utf-8", "ignore"))
        body = (text or "").strip()
        if not body:
            return []
        return [
            Document(content=body, metadata={"source": str(path), "doc_type": "rtf"})
        ]


# --------------------------------------------------------------------------- #
# PPTX helpers（§25.18）
# --------------------------------------------------------------------------- #
def _iter_pptx_shapes(shapes):
    """扁平遍历形状，含 GROUP 内嵌套（以便抽到组内图片）。"""
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    for shape in shapes:
        yield shape
        try:
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                yield from _iter_pptx_shapes(shape.shapes)
        except Exception:
            continue


def _pptx_slide_notes(slide) -> str:
    """演讲者备注；无备注页返回空串。"""
    try:
        if not getattr(slide, "has_notes_slide", False):
            return ""
        notes_slide = slide.notes_slide
        frame = getattr(notes_slide, "notes_text_frame", None)
        if frame is None:
            return ""
        return (frame.text or "").strip()
    except Exception as exc:
        logger.warning("pptx notes skipped: %s", exc)
        return ""


def _pptx_picture_caption(shape) -> tuple[str | None, bool]:
    """若 shape 是图片，返回 (caption, is_generated)；非图片返回 (None, False)。

    caption 空串表示有图但 OCR/VLM 均未产出，调用方写 ``【图】`` 占位以免整页丢弃。
    is_generated=True 表示 OCR 或 VLM 实际产出了文本（源忠实：标 is_generated_caption）。
    """
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    try:
        if shape.shape_type != MSO_SHAPE_TYPE.PICTURE:
            return None, False
    except Exception:
        return None, False

    try:
        image = shape.image
        blob = image.blob
        content_type = getattr(image, "content_type", None) or "image/png"
    except Exception as exc:
        logger.warning("pptx picture blob skipped: %s", exc)
        return "", False

    if not blob:
        return "", False

    # 开关关：仍占位，不调模型
    try:
        from config import get_settings

        if not bool(getattr(get_settings(), "pptx_image_caption", True)):
            return "", False
    except Exception:
        pass

    # ① OCR 取图内文字
    try:
        from parser.ocr import ocr_image_bytes

        ocr_text = (ocr_image_bytes(blob) or "").strip()
        if ocr_text:
            return ocr_text[:500], True
    except Exception as exc:
        logger.warning("pptx picture OCR skipped: %s", exc)

    # ② OCR 空 → VLM 短描述（流程图/架构图）
    try:
        from parser.vlm_client import vlm_caption_short

        cap = (vlm_caption_short(blob, content_type=content_type) or "").strip()
        if cap:
            return cap[:200], True
    except Exception as exc:
        logger.warning("pptx picture VLM caption skipped: %s", exc)

    return "", False


# --------------------------------------------------------------------------- #
# HTML → 纯文本（epub 内部是 XHTML）
# --------------------------------------------------------------------------- #
def _html_to_text(html: str) -> str:
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        # 去掉脚本/样式噪声
        for tag in soup(["script", "style"]):
            tag.decompose()
        text = soup.get_text(separator="\n")
    except Exception:
        import re

        text = re.sub(r"<[^>]+>", " ", html)
    # 折叠多余空行/空格
    lines = [ln.strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()
