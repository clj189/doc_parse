"""§23.13.9 VLM 升级链路：复杂扫描页的结构化转写。

仅在 ``vlm_for_scanned=True`` 且页面被判定为「复杂页」时启用（cheap-first：
绝大多数扫描页走便宜的 qwen_ocr 主链路，只有公式密集/表格崩坏/手写潦草/
版面诡异的少数页才升级到 VLM）。VLM 调用与 CAD 问答共用 ``config.vlm_endpoint()``，
不新增模型配置。

边界：本文件只负责「图片 → 结构化文本」的 VLM 调用与复杂度启发式，
不关心 chunk 切分（交由上层 loader / strategy_registry）。
"""

from __future__ import annotations

import base64
import logging
import re

import requests
from config import runtime_settings

logger = logging.getLogger(__name__)

# 数学/公式符号（密集出现 → 公式页，OCR 易崩，值得升级 VLM）
_MATH_SYMBOLS = set("∑∫√∂∇∏∮∞≈≠≤≥±×÷∈∉⊆⊂∪∩∀∃∈∝αβγδθλμπσφψω")
_MATH_TOKEN_RE = re.compile(r"\\\(|\\\)|\$\$|\$[^$\n]+\$|\b(frac|sqrt|sum|int|partial|begin)\b")
_SPECIAL_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9\s\.,;:!?%()\[\]{}'\"\-/]")

# 中文比例阈值：低于此且符号密度高 → 视为公式/符号密集
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def vlm_configured() -> bool:
    """VLM 是否已配置（model + key）。"""
    settings = runtime_settings()
    return settings.vlm_configured()


def vlm_transcribe(image_data: bytes, *, task: str = "page") -> str:
    """用 VLM（qwen3.8-flash / qwen3.7-flash 等多模态模型）对整页图片做结构化转写，返回 Markdown 文本。

    注意：qwen3.7-max 及其快照为纯文本旗舰，不支持图片输入，不可用于此链路。

    失败（网络/限流/空返回）一律返回空字符串，调用方须降级到 OCR 结果。
    """
    settings = runtime_settings()
    if not settings.vlm_configured():
        logger.warning("VLM not configured; skip vlm_transcribe")
        return ""
    if not image_data:
        return ""

    endpoint = settings.vlm_endpoint()
    url = (endpoint.base_url or "").rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"
    key = (endpoint.api_key or "").strip()
    if not key:
        return ""

    b64 = base64.b64encode(image_data).decode("ascii")
    data_uri = f"data:image/png;base64,{b64}"

    system_prompt = (
        "你是一名资深文档理解专家，擅长处理扫描质量差、含公式/表格/手写的复杂版面。"
        "请对这张页面做结构化转写：用 Markdown 还原标题层级、段落、有序/无序列表、"
        "表格（用 Markdown 表格语法）与公式（行内用 $...$，独立公式用 $$...$$ LaTeX）。"
        "若页面含图，给出图注与关键要素说明。严格保持原阅读顺序，不要编造内容，"
        "不要输出解释性文字，只输出转写结果。"
    )
    payload = {
        "model": endpoint.name,
        "messages": [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": data_uri}},
                    {
                        "type": "text",
                        "text": "请结构化转写这张页面（标题/段落/列表/表格/公式），用 Markdown 输出。",
                    },
                ],
            },
        ],
        "temperature": 0.2,
        "max_tokens": 4096,
    }
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    try:
        resp = requests.post(
            url, headers=headers, json=payload, timeout=settings.ocr_timeout_s * 2
        )
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            return ""
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):  # 多模态 content 取 text 段
            parts = [
                p.get("text", "")
                for p in content
                if isinstance(p, dict) and p.get("type") == "text"
            ]
            return "\n".join(p for p in parts if p).strip()
        return ""
    except Exception as exc:
        logger.warning("vlm_transcribe failed: %s", exc)
        return ""


def vlm_caption_short(
    image_data: bytes,
    *,
    content_type: str = "image/png",
    max_chars: int = 120,
) -> str:
    """短视觉描述（PPT 嵌入图 / 流程图等）；失败返回空串，调用方须降级。

    与 ``vlm_transcribe`` 共用 ``vlm_endpoint()``，提示词更短，面向 caption 而非整页转写。
    """
    settings = runtime_settings()
    if not settings.vlm_configured():
        return ""
    if not image_data:
        return ""

    endpoint = settings.vlm_endpoint()
    url = (endpoint.base_url or "").rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"
    key = (endpoint.api_key or "").strip()
    if not key:
        return ""

    mime = (content_type or "image/png").split(";")[0].strip() or "image/png"
    b64 = base64.b64encode(image_data).decode("ascii")
    data_uri = f"data:{mime};base64,{b64}"

    payload = {
        "model": endpoint.name,
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是幻灯片配图助手。用一两句中文概括图中内容（流程图/架构图/示意图等），"
                    "不超过60字；图上没有的信息不要猜测。"
                ),
            },
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": data_uri}},
                    {"type": "text", "text": "请概括这张幻灯片配图。"},
                ],
            },
        ],
        "temperature": 0.0,
        "max_tokens": 256,
    }
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    try:
        resp = requests.post(
            url, headers=headers, json=payload, timeout=settings.ocr_timeout_s
        )
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            return ""
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        text = ""
        if isinstance(content, str):
            text = content.strip()
        elif isinstance(content, list):
            parts = [
                p.get("text", "")
                for p in content
                if isinstance(p, dict) and p.get("type") == "text"
            ]
            text = "\n".join(p for p in parts if p).strip()
        return text[: max(20, int(max_chars))]
    except Exception as exc:
        logger.warning("vlm_caption_short failed: %s", exc)
        return ""


def is_complex_page(ocr_text: str) -> tuple[bool, str]:
    """根据 OCR 结果判定是否为「复杂页」，需要升级 VLM。

    信号（cheap-first 二级判定，零额外成本）：
    1. OCR 几乎没抽出字（<40 字）→ 可能是手写/图片型/严重噪点，OCR 无能为力；
    2. 数学符号密集（公式页）→ OCR 极易崩坏；
    3. 中文比例过低且特殊符号密度高 → 符号/化学式密集；
    4. 含 LaTeX 控制词/定界符（frac/sqrt/$$）→ 公式页。
    返回 (是否复杂, 原因) 便于日志与调试。
    """
    text = (ocr_text or "").strip()
    if not text:
        return True, "ocr_empty"

    n = len(text)
    # 几乎无输出（<15 字）→ OCR 基本失败，可能是手写/图片型/严重噪点，升级 VLM
    if n < 15:
        return True, "ocr_too_short"

    cjk = len(_CJK_RE.findall(text))
    cjk_ratio = cjk / max(1, n)

    math_symbol_hits = sum(1 for ch in text if ch in _MATH_SYMBOLS)
    math_token_hits = len(_MATH_TOKEN_RE.findall(text))
    special_hits = len(_SPECIAL_RE.findall(text))

    # 公式页：数学符号或 LaTeX 控制词密集
    if math_token_hits >= 2 or math_symbol_hits >= 6:
        return True, f"formula_heavy(sym={math_symbol_hits},tok={math_token_hits})"

    # 符号密集 + 中文稀少 → 化学式/符号密集页（用「特殊符占非空格比例」判定更稳健）
    non_space = n - text.count(" ")
    if cjk_ratio < 0.25 and non_space > 0 and (special_hits / non_space) >= 0.12:
        return True, f"symbol_heavy(cjk_ratio={cjk_ratio:.2f},special={special_hits})"

    return False, "plain"
