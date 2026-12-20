"""PDF Loader：逐页产出 Document，并用廉价探针标记 content_class（§23.9.2）。

content_class 路由见 DEVELOPMENT_PLAN.md §23：
- 有文本层 → TEXT（原生文本，通用语义切分）
- 文本极薄/无 → SCANNED（扫描件，由注册表路由到 OCR/VLM indexer）
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import fitz
from config import runtime_settings

from parser.base import BaseLoader, Document
from parser.content_probe import (
    ContentClass,
    classify_heading,
    estimate_body_font_size,
    extract_page_blocks,
    extract_page_tables_markdown,
    probe_pdf_page,
)
from parser.ocr import ocr_image_bytes
from parser.vlm_client import (
    is_complex_page,
    vlm_configured,
    vlm_transcribe,
)

logger = logging.getLogger(__name__)


class PDFLoader(BaseLoader):
    """PDF → 块级 Document（§23.11 论文切分）。

    - TEXT 页：逐文本块产出 Document，块按**阅读顺序（双栏重排）**排列
      （§23.11.1），并跨页维护 **section stack** 给每块打章节标签
      （``section_path`` / ``section`` / ``subsection`` / ``is_heading`` /
      ``heading_level``，§23.11.2）。
    - SCANNED 页（文本层极薄）：整页 OCR 为单一 Document，content_class=scanned，
      不做块级/表格提取（无文本层）。
    - 每页另抽取表格为 TABLE_HEAVY 结构化块（§23.9.3，仅 TEXT 页）。
    - §25.20：TEXT 页数学密集块可渲图走 VLM 重建 LaTeX（``has_latex``）。

    块级粒度使 pipeline 的「短文透传 / 长块继承 metadata」天然保留章节结构，
    检索时可按 ``section`` 过滤、避免跨章节混切（对照 RAGFlow Paper / MinerU）。
    """

    def __init__(self, encoding_hint: str = "utf-8") -> None:
        self.encoding_hint = encoding_hint

    def load(self, source: str) -> list[Document]:
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"pdf file not found: {source}")

        settings = runtime_settings()
        min_chars = max(0, int(settings.ocr_min_chars))
        scale = float(settings.ocr_pdf_scale or 2.0)
        ocr_on = bool(settings.ocr_enabled)
        table_on = bool(settings.pdf_table_extraction)
        formula_on = bool(getattr(settings, "pdf_formula_vlm", True)) and vlm_configured()
        formula_cap = int(getattr(settings, "pdf_formula_max_blocks_per_page", 8) or 0)

        docs: list[Document] = []
        # §23.11.2 跨页章节栈：heading_level -> 标题文本（维护当前章节路径）
        section_stack: dict[int, str] = {}
        with fitz.open(path) as pdf:
            page_count = pdf.page_count
            for i, page in enumerate(pdf):
                cc = probe_pdf_page(page, min_text_chars=min_chars)

                # ---- SCANNED 页：整页 OCR 为单一 Document（§23.13.9 cheap-first）----
                if ocr_on and cc == ContentClass.SCANNED:
                    # 一次渲图，OCR 与 VLM 升级链路复用，避免重复 rasterize
                    mat = fitz.Matrix(scale, scale)
                    pix = page.get_pixmap(matrix=mat, alpha=False)
                    img_bytes = pix.tobytes("png")

                    raw_text = (page.get_text("text") or "").strip()
                    ocr_text = ocr_image_bytes(img_bytes)
                    meta: dict = {
                        "source": str(path),
                        "doc_type": "pdf",
                        "page": i + 1,
                        "page_count": page_count,
                        "ocr": True,
                        "content_class": ContentClass.SCANNED.value,
                    }

                    # VLM 升级链路：OCR 之后，仅复杂页升级到 VLM 整页结构化转写
                    if ocr_text and settings.vlm_for_scanned and vlm_configured():
                        complex_flag, reason = is_complex_page(ocr_text)
                        if complex_flag:
                            vlm_text = vlm_transcribe(img_bytes)
                            if vlm_text:
                                logger.info(
                                    "PDF VLM upgrade page=%s reason=%s file=%s",
                                    i + 1, reason, path.name,
                                )
                                ocr_text = vlm_text
                                meta["vlm_upgraded"] = True
                                meta["vlm_reason"] = reason

                    if ocr_text:
                        text = (
                            f"{raw_text}\n{ocr_text}".strip()
                            if raw_text
                            else ocr_text
                        )
                        logger.info(
                            "PDF OCR page=%s chars=%s vlm=%s file=%s",
                            i + 1, len(ocr_text), meta.get("vlm_upgraded", False),
                            path.name,
                        )
                        docs.append(Document(content=text, metadata=meta))
                    continue  # 扫描页无文本层，跳过块级 / 表格提取

                # ---- TEXT 页：块级提取 + 双栏重排（§23.11.1）----
                blocks = extract_page_blocks(page)
                # 跳过落在表格区域（已由下方 table_heavy 块结构化覆盖）的文本块：
                # 避免与表格块重复，并消除「18-layer」类表格短标签被误判为标题
                # （真实论文端到端验证暴露的边界，§23.11 收尾修复）。
                if table_on:
                    try:
                        _finder = page.find_tables()
                        _tbl_bboxes = [
                            fitz.Rect(t.bbox)
                            for t in getattr(_finder, "tables", []) or []
                            if getattr(t, "bbox", None)
                        ]
                    except Exception:  # noqa: BLE001
                        _tbl_bboxes = []
                    if _tbl_bboxes:
                        blocks = [
                            b
                            for b in blocks
                            if not any(
                                fitz.Rect(b["bbox"]).intersects(tb)
                                for tb in _tbl_bboxes
                            )
                        ]
                body = estimate_body_font_size(blocks)
                formula_used = 0
                for blk in blocks:
                    lvl = classify_heading(blk, body)
                    text = (blk.get("text") or "").strip()
                    meta: dict = {
                        "source": str(path),
                        "doc_type": "pdf",
                        "page": i + 1,
                        "page_count": page_count,
                        "content_class": ContentClass.TEXT.value,
                        "bbox": list(blk["bbox"]),
                        "font_size": blk["font_size"],
                    }
                    if lvl > 0:
                        # 命中标题：更新章节栈，清除更深层级（兄弟/父级切换）
                        section_stack[lvl] = text
                        for deeper in [k for k in section_stack if k > lvl]:
                            del section_stack[deeper]
                        meta["is_heading"] = True
                        meta["heading_level"] = lvl
                    # 当前章节路径作为元数据注入每个块（含标题本身）
                    if section_stack:
                        ordered_levels = sorted(section_stack)
                        ordered = [section_stack[k] for k in ordered_levels]
                        meta["section_path"] = " > ".join(ordered)
                        # section / subsection 取栈内最小两层（而非硬编码
                        # level 1/2），使「只有 level-2/3 标题」的页面也能
                        # 正确填充章节字段（鲁棒性增强，§23.11.2）。
                        meta["section"] = section_stack[ordered_levels[0]]
                        meta["subsection"] = (
                            section_stack[ordered_levels[1]]
                            if len(ordered_levels) > 1
                            else ""
                        )

                    # §25.20：数学密集块 → 裁块渲图 → VLM LaTeX（标题块跳过）
                    if (
                        formula_on
                        and formula_cap > 0
                        and formula_used < formula_cap
                        and lvl == 0
                        and text
                    ):
                        new_text, extras = enrich_formula_block(
                            page,
                            blk,
                            scale=scale,
                        )
                        if extras:
                            meta.update(extras)
                            if extras.get("has_latex"):
                                text = new_text
                                formula_used += 1

                    if text:
                        docs.append(Document(content=text, metadata=meta))

                # §23.9.3 表格块（仅 TEXT 页抽取，扫描页跳过）
                if table_on:
                    for ti, md in enumerate(extract_page_tables_markdown(page)):
                        if not md:
                            continue
                        docs.append(
                            Document(
                                content=md,
                                metadata={
                                    "source": str(path),
                                    "doc_type": "pdf",
                                    "page": i + 1,
                                    "page_count": page_count,
                                    "content_class": ContentClass.TABLE_HEAVY.value,
                                    "table_index": ti,
                                },
                            )
                        )
        return docs


def enrich_formula_block(
    page: Any,
    blk: dict,
    *,
    scale: float = 2.0,
) -> tuple[str, dict]:
    """若文本块数学密集，裁 bbox 渲图并用 VLM 重建含 LaTeX 的文本。

    返回 ``(text, extras)``：未升级时 extras 为空 dict，text 为原文；
    升级成功时 extras 含 ``formula_heavy`` / ``has_latex`` / ``vlm_reason``。
    失败一律降级保留原文（extras 可含 formula_heavy 探测标记，无 has_latex）。
    """
    raw = (blk.get("text") or "").strip()
    if not raw:
        return raw, {}

    try:
        heavy, reason = is_complex_page(raw)
    except Exception as exc:
        logger.warning("pdf formula probe skipped: %s", exc)
        return raw, {}

    # 仅公式/符号密集；ocr_empty 等对已有文本块不适用
    if not heavy or not str(reason).startswith(("formula_heavy", "symbol_heavy")):
        return raw, {}

    extras: dict = {"formula_heavy": True, "vlm_reason": reason}
    try:
        img = rasterize_block(page, blk.get("bbox"), scale=scale)
    except Exception as exc:
        logger.warning("pdf formula rasterize skipped: %s", exc)
        return raw, extras

    if not img:
        return raw, extras

    try:
        vlm_text = (vlm_transcribe(img, task="formula") or "").strip()
    except Exception as exc:
        logger.warning("pdf formula VLM skipped: %s", exc)
        return raw, extras

    if not vlm_text:
        return raw, extras

    # 源忠实：仅当产出含 LaTeX 定界或明显数学结构时替换
    if not _looks_like_latex_or_math(vlm_text):
        extras["vlm_skipped"] = "no_latex_markers"
        return raw, extras

    extras["has_latex"] = True
    return vlm_text, extras


def rasterize_block(
    page: Any,
    bbox: Any,
    *,
    scale: float = 2.0,
    pad: float = 3.0,
) -> bytes:
    """裁剪页面 bbox 为 PNG bytes；失败返回空。"""
    if not bbox:
        return b""
    try:
        rect = fitz.Rect(bbox)
    except Exception:
        return b""
    if rect.is_empty or rect.is_infinite:
        return b""
    rect = fitz.Rect(
        rect.x0 - pad,
        rect.y0 - pad,
        rect.x1 + pad,
        rect.y1 + pad,
    )
    # 夹紧到页面
    try:
        rect = rect & page.rect
    except Exception:
        pass
    if rect.is_empty:
        return b""
    mat = fitz.Matrix(max(0.5, float(scale)), max(0.5, float(scale)))
    pix = page.get_pixmap(matrix=mat, clip=rect, alpha=False)
    return pix.tobytes("png")


def _looks_like_latex_or_math(text: str) -> bool:
    t = text or ""
    if "$" in t or "\\(" in t or "\\[" in t or "\\frac" in t or "\\sum" in t:
        return True
    if "$$" in t:
        return True
    # 少量裸 Unicode 数学符号也接受（VLM 偶发不包 $）
    from parser.vlm_client import _MATH_SYMBOLS

    hits = sum(1 for ch in t if ch in _MATH_SYMBOLS)
    return hits >= 2
