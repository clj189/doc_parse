"""PPT Loader：``.pptx`` / ``.ppt`` → 每页（或每段文本）一个 Document。"""

from __future__ import annotations

import logging
from pathlib import Path

from parser.base import BaseLoader, Document

logger = logging.getLogger(__name__)


class PptLoader(BaseLoader):
    """演示文稿统一入口：pptx 走 python-pptx；ppt 走 ppt2txt。"""

    def load(self, source: str) -> list[Document]:
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"ppt file not found: {source}")

        suf = path.suffix.lower()
        # 旧版 OLE 可能被误标成 .pptx，按魔数优先走 ppt2txt
        if suf == ".ppt" or _is_ole(path):
            return _load_ppt(path)
        if suf in {".pptx", ".pptm"}:
            return _load_pptx(path)
        raise ValueError(f"unsupported ppt type: {suf}")


def _is_ole(path: Path) -> bool:
    try:
        return path.read_bytes()[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    except OSError:
        return False


def _load_pptx(path: Path) -> list[Document]:
    """python-pptx：备注 + 图 caption + 每页一 Document。"""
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
            continue

        body = f"## 幻灯片 {idx}\n" + "\n".join(lines)
        meta: dict = {
            "source": str(path),
            "doc_type": "pptx",
            "ppt_format": "pptx",
            "slide_index": idx,
        }
        if had_generated_caption:
            meta["is_generated_caption"] = True
        docs.append(Document(content=body, metadata=meta))
    return docs


def _load_ppt(path: Path) -> list[Document]:
    """旧版 .ppt（OLE）：ppt2txt 抽可读文本。"""
    try:
        import ppt2txt
    except ImportError as exc:
        raise ValueError("解析 .ppt 需要安装 ppt2txt：pip install ppt2txt") from exc

    try:
        parsed = ppt2txt.process(str(path))
    except Exception as exc:  # noqa: BLE001
        logger.exception("legacy .ppt parse failed path=%s", path.name)
        raise ValueError(f"解析 .ppt 失败: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ValueError(f"解析 .ppt 返回异常: {type(parsed)}")

    content = parsed.get("content") or {}
    if not isinstance(content, dict):
        content = {}

    docs: list[Document] = []

    def _sort_key(k: object) -> tuple:
        try:
            return (0, int(k))
        except (TypeError, ValueError):
            return (1, str(k))

    for i, key in enumerate(sorted(content.keys(), key=_sort_key), 1):
        text = str(content.get(key) or "").strip()
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not text:
            continue
        docs.append(
            Document(
                content=f"## 幻灯片片段 {i}\n{text}",
                metadata={
                    "source": str(path),
                    "doc_type": "ppt",
                    "ppt_format": "ppt",
                    "slide_index": i,
                },
            )
        )

    if docs:
        return docs

    fallback = str(parsed.get("text") or "").strip()
    if fallback:
        return [
            Document(
                content=fallback,
                metadata={
                    "source": str(path),
                    "doc_type": "ppt",
                    "ppt_format": "ppt",
                },
            )
        ]
    return []


def _iter_pptx_shapes(shapes):
    """扁平遍历形状，含 GROUP 内嵌套。"""
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    for shape in shapes:
        yield shape
        try:
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                yield from _iter_pptx_shapes(shape.shapes)
        except Exception:
            continue


def _pptx_slide_notes(slide) -> str:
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
    """若 shape 是图片，返回 (caption, is_generated)；非图片返回 (None, False)。"""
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

    try:
        from config import get_settings

        if not bool(getattr(get_settings(), "pptx_image_caption", True)):
            return "", False
    except Exception:
        pass

    try:
        from parser.ocr import ocr_image_bytes

        ocr_text = (ocr_image_bytes(blob) or "").strip()
        if ocr_text:
            return ocr_text[:500], True
    except Exception as exc:
        logger.warning("pptx picture OCR skipped: %s", exc)

    try:
        from parser.vlm_client import vlm_caption_short

        cap = (vlm_caption_short(blob, content_type=content_type) or "").strip()
        if cap:
            return cap[:200], True
    except Exception as exc:
        logger.warning("pptx picture VLM caption skipped: %s", exc)

    return "", False
