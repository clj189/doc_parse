"""内容探针：在版面分析阶段逐页/逐元素判定 content_class（DEVELOPMENT_PLAN §23）。

设计原则（cheap-first，成本降级）：
- 先跑**零成本信号**（文本层字符数、矢量图/图片计数），仅在必要时再升级
  OCR / VLM 等高成本模型。这与 Unstructured ``strategy="auto"`` 的决策树同构。
- 探针只负责**判定内容类型**，不做切分/索引；判定结果（content_class）由
  STRATEGY_REGISTRY 路由到对应 chunker/indexer。

§23.9.2 落地范围：PDF 的 **TEXT vs SCANNED** 廉价探针（PyMuPDF 已具备，零新依赖）。
表格（TABLE_HEAVY）/ 图纸（DRAWING）探针在 §23.9.3 / §23.9.5 接入，调用方签名不变。
"""

from __future__ import annotations

import re
from collections import Counter

import fitz

from parser.content_class import ContentClass


def _pdf_text_layer_usable(text: str) -> bool:
    """图纸/CAD 导出 PDF 常有「字符数够但碎成单字行」的伪文本层，不宜当 TEXT。"""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if len(lines) >= 8:
        short_lines = sum(1 for ln in lines if len(ln) <= 2)
        if short_lines / len(lines) >= 0.55:
            return False
    tokens = re.findall(r"\S+", text or "")
    if len(tokens) >= 12:
        short_tok = sum(1 for t in tokens if len(t) <= 2)
        if short_tok / len(tokens) >= 0.65:
            return False
    return True


def probe_pdf_page(
    page: fitz.Page,
    *,
    min_text_chars: int = 30,
) -> ContentClass:
    """判定单页 PDF 的 content_class（§23.9.2：TEXT vs SCANNED）。

    廉价信号：
    - 提取文本字符数 >= ``min_text_chars`` 且文本层质量可用 → TEXT
    - 否则 → SCANNED（无文本层，或图纸伪文本层；有 OCR 时整页识别）

    ``min_text_chars`` 与 PDFLoader 的 ``OCR_MIN_CHARS`` 同源，保证"探针判定"
    与"是否触发 OCR"阈值一致。后续扩展（TABLE_HEAVY/DRAWING）将在此函数内
    增加矢量/表格信号分支，调用方无需改动。
    """
    text = (page.get_text("text") or "").strip()
    if len(text) >= min_text_chars and _pdf_text_layer_usable(text):
        return ContentClass.TEXT
    return ContentClass.SCANNED


def probe_pdf(
    path: str,
    *,
    min_text_chars: int = 30,
) -> list[tuple[int, ContentClass]]:
    """整份 PDF：逐页探针，返回 ``[(page_no(1起), content_class), ...]``。

    用于调试 / 混合文档预览，不与具体 loader 绑定。
    """
    result: list[tuple[int, ContentClass]] = []
    with fitz.open(path) as pdf:
        for i, page in enumerate(pdf):
            result.append(
                (i + 1, probe_pdf_page(page, min_text_chars=min_text_chars))
            )
    return result


# --------------------------------------------------------------------------- #
# 表格探针 / 抽取（§23.9.3，cheap-first：PyMuPDF find_tables，零新依赖）
# --------------------------------------------------------------------------- #
def extract_page_tables_markdown(
    page: fitz.Page,
    *,
    max_tables: int = 20,
) -> list[str]:
    """抽取单页表格为 Markdown（PyMuPDF 内置，CPU 可跑）。

    仅当页面存在可识别矢量表格线/单元格时返回内容；无表格页返回空 list。
    失败（版本差异/异常）一律降级为空，绝不影响文本路径。
    """
    try:
        finder = page.find_tables()
    except Exception:  # noqa: BLE001
        return []
    tables = getattr(finder, "tables", None) or []
    out: list[str] = []
    for idx, tbl in enumerate(tables):
        if idx >= max_tables:
            break
        try:
            to_md = getattr(tbl, "to_markdown", None)
            if callable(to_md):
                text = to_md()  # PyMuPDF >=1.23: Table.to_markdown()
            else:
                # 旧版本：extract() 返回 TableExtractor / 单元格二维 list
                extracted = tbl.extract()
                md = getattr(extracted, "to_markdown", None)
                text = md() if callable(md) else _cells_to_markdown(extracted)
        except Exception:  # noqa: BLE001
            continue
        if text and text.strip():
            out.append(text.strip())
    return out


def _cells_to_markdown(cells: object) -> str:
    """把 extract() 返回的单元格二维序列转 Markdown 表格（兜底）。"""
    if not isinstance(cells, (list, tuple)):
        return str(cells)
    rows: list[str] = []
    for r in cells:
        if not isinstance(r, (list, tuple)):
            r = [r]
        cells_row = [str(c).replace("\n", " ").strip() for c in r]
        rows.append("| " + " | ".join(cells_row) + " |")
    if not rows:
        return ""
    ncol = max((row.count("|") - 1) for row in rows) if rows else 1
    sep = "| " + " | ".join(["---"] * ncol) + " |"
    return "\n".join([rows[0], sep] + rows[1:])


def page_has_tables(page: fitz.Page, *, max_tables: int = 1) -> bool:
    """廉价判断：该页是否含至少一个表格（供探针/调试）。"""
    return bool(extract_page_tables_markdown(page, max_tables=max_tables))


# --------------------------------------------------------------------------- #
# 论文切分版面提取（§23.11.1 双栏重排 + §23.11.2 章节切分）
# 纯 PyMuPDF 启发式，零新依赖、CPU 可跑（对照 MinerU 两阶段 / RAGFlow Paper 模板
# 的廉价替代；重型视觉模型作为未来可选升级）。
# --------------------------------------------------------------------------- #
HEADING_FONT_RATIO = 1.18   # 字号比兜底：无编号正文块 ≥ 此值且文本短 → 视为标题
HEADING_MAX_CHARS = 200     # 标题文本长度上限（超过更像正文段落）
HEADING_MIN_CHARS = 3       # 标题文本长度下限（过滤页码 / 单字符公式碎片）
HEADING_L1_RATIO = 1.60     # 层级1 字号比例阈值
HEADING_L2_RATIO = 1.30     # 层级2 字号比例阈值

# 编号章节（数字 1. / 1.1 / 1.1.1 或字母 A. / B.1）：层级由编号段数定，最可靠信号
SECTION_RE = re.compile(r"^\s*((?:\d+|[A-Z])(?:\.\d+)*)\.?\s+[A-Za-z\u4e00-\u9fff]")
# 无编号常见节标题关键词（仅短行匹配，避免正文误命中）
SECTION_KEYWORDS = {
    "abstract", "references", "appendix", "acknowledg", "bibliography",
}


def extract_page_blocks(page: fitz.Page) -> list[dict]:
    """单页 → 按阅读顺序（双栏重排）的文本块列表（§23.11.1）。

    每块：``{"text", "bbox": (x0,y0,x1,y1), "font_size": float, "page": int}``。

    - 用 ``get_text("dict")`` 取文本块 + 字号（供标题判定）；
    - **双栏重排**：按块 x 中心是否跨中线分栏，栏内按 y 升序（再 x 升序）
      拼接，修正朴素 ``get_text("text")`` 的「左1→右1→左2」交错乱序；
    - 单栏页（所有块同侧）自然退化为按 y 排序，无副作用。
    """
    d = page.get_text("dict")
    width = page.rect.width
    mid = width / 2.0
    raw: list[dict] = []
    for blk in d.get("blocks", []):
        if blk.get("type") != 0:  # 0 = 文本块
            continue
        txt_lines: list[str] = []
        max_size = 0.0
        for line in blk.get("lines", []):
            line_text = "".join(
                s.get("text", "") for s in line.get("spans", [])
            ).strip()
            if line_text:
                txt_lines.append(line_text)
            for span in line.get("spans", []):
                sz = float(span.get("size", 0) or 0)
                max_size = max(max_size, sz)
        txt = "\n".join(txt_lines).strip()
        if not txt:
            continue
        bbox = blk.get("bbox", (0.0, 0.0, 0.0, 0.0))
        raw.append(
            {
                "text": txt,
                "bbox": (
                    float(bbox[0]),
                    float(bbox[1]),
                    float(bbox[2]),
                    float(bbox[3]),
                ),
                "font_size": max_size,
                "page": page.number + 1,
            }
        )

    left = [b for b in raw if (b["bbox"][0] + b["bbox"][2]) / 2.0 < mid]
    right = [b for b in raw if (b["bbox"][0] + b["bbox"][2]) / 2.0 >= mid]
    left.sort(key=lambda b: (b["bbox"][1], b["bbox"][0]))
    right.sort(key=lambda b: (b["bbox"][1], b["bbox"][0]))
    return left + right


def estimate_body_font_size(blocks: list[dict]) -> float:
    """正文字号基准：块字号的**众数（主峰）**，过滤下标/页码等极小孤值。

    原理：论文正文通常占页面多数块，其字号是出现频率最高者；标题/下标/
    页码是少数，不污染众数。相对「最小值」更稳健——最小值易被公式下标
    (3~8pt) 或页码压低，导致正文 ratio 虚高、正文块被误判为标题（真实论文
    端到端验证暴露的问题）。

    回退：若众数占比过低（页面无主导字号，如公式密集少正文页），跳过最小
    15% 噪声后取最小值，避免被极小字号带偏。
    """
    sizes = [b["font_size"] for b in blocks if b["font_size"] > 0]
    if not sizes:
        return 0.0
    rounded = [round(s * 2) / 2 for s in sizes]  # 0.5 粒度聚合
    cnt = Counter(rounded)
    mode_size, freq = cnt.most_common(1)[0]
    if freq < max(2, int(len(sizes) * 0.25)):
        s_sorted = sorted(sizes)
        # 跳过最小 ~15% 噪声；块数很少时勿越界（table-only 页等）
        if len(s_sorted) == 1:
            return float(s_sorted[0])
        cutoff = min(len(s_sorted) - 1, max(0, int(len(s_sorted) * 0.15)))
        return float(s_sorted[cutoff])
    return float(mode_size)


def classify_heading(block: dict, body_size: float) -> int:
    """块是否为标题；返回层级（1/2/3），非标题返回 0（§23.11.2）。

    多信号融合（对照 MinerU / RAGFlow「版面 + 文本结构」结合）：
    1. **长度下限**：纯数字 / 超短（页码、公式碎片 ``x``）→ 非标题；
    2. **编号章节**：``1.`` / ``1.1`` / ``A.`` 等正则，层级由编号段数定
       （1 段→L1，2 段→L2，3 段→L3），不依赖字号（最稳，扛住真实论文
       标题与正文仅差 1.2 倍字号的场景）；
    3. **关键词节标题**：Abstract / References / Appendix 等无编号短标题 → L1；
    4. **字号比兜底**：无编号且非关键词时，字号明显大于正文基准
       （ratio ≥ ``HEADING_FONT_RATIO``）且文本较短 → 标题，层级按字号比例分档。
    """
    text = (block.get("text") or "").strip()
    if not text:
        return 0
    # 1) 长度下限：过滤页码（纯数字）与单字符公式碎片
    if len(text) < HEADING_MIN_CHARS or text.isdigit():
        return 0
    # 2) 编号章节标题：层级由编号段数决定（最可靠信号）
    m = SECTION_RE.match(text)
    if m:
        depth = m.group(1).count(".") + 1
        return min(depth, 3)
    # 3) 无编号关键词节标题（如 Abstract / References）
    if len(text) <= 60:
        low = text.lower()
        for kw in SECTION_KEYWORDS:
            if low.startswith(kw):
                return 1
    # 4) 字号比兜底（仅当正文基准可信）
    if body_size <= 0:
        return 0
    ratio = block["font_size"] / body_size
    if ratio >= HEADING_FONT_RATIO and len(text) <= HEADING_MAX_CHARS:
        if ratio >= HEADING_L1_RATIO:
            return 1
        if ratio >= HEADING_L2_RATIO:
            return 2
        return 3
    return 0
