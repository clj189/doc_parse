"""OCR 引擎：本地 RapidOCR（默认）或 HTTP 远程。

设计对齐 Clear：
- 本地优先 ``rapidocr_onnxruntime``（无 GPU 也可）；可选 ``rapidocr_paddle``
- ``OCR_BACKEND=http`` 时走 ``OCR_HTTP_URL``（multipart file 或 JSON base64）
- 未启用 / 依赖缺失时返回空，不阻断文本 PDF 路径
"""

from __future__ import annotations

import base64
import logging
import threading
from collections.abc import Callable

import requests
from config import runtime_settings

logger = logging.getLogger(__name__)

_engine_lock = threading.Lock()
_local_engine: object | None = None
_local_fn: Callable[[bytes], list[str]] | None = None


def _init_local() -> Callable[[bytes], list[str]]:
    global _local_engine, _local_fn
    if _local_fn is not None:
        return _local_fn

    with _engine_lock:
        if _local_fn is not None:
            return _local_fn

        def _run(image_data: bytes) -> list[str]:
            assert _local_engine is not None
            result, _ = _local_engine(image_data)  # type: ignore[operator]
            if not result:
                return []
            # RapidOCR: [[box, text, score], ...]
            lines: list[str] = []
            for item in result:
                try:
                    if isinstance(item, (list, tuple)) and len(item) >= 2:
                        text = item[1]
                        if isinstance(text, str) and text.strip():
                            lines.append(text.strip())
                except Exception:  # noqa: BLE001
                    continue
            return lines

        try:
            from rapidocr_paddle import RapidOCR  # type: ignore

            _local_engine = RapidOCR(
                det_use_cuda=True, cls_use_cuda=True, rec_use_cuda=True
            )
            logger.info("OCR backend: rapidocr_paddle (cuda if available)")
        except Exception:
            try:
                from rapidocr_onnxruntime import RapidOCR  # type: ignore

                _local_engine = RapidOCR()
                logger.info("OCR backend: rapidocr_onnxruntime")
            except Exception as exc:  # noqa: BLE001
                logger.warning("RapidOCR unavailable: %s", exc)

                def _empty(_data: bytes) -> list[str]:
                    return []

                _local_fn = _empty
                return _local_fn

        _local_fn = _run
        return _local_fn


def _http_ocr(image_data: bytes) -> list[str]:
    settings = runtime_settings()
    url = (settings.ocr_http_url or "").strip()
    if not url:
        logger.warning("OCR_BACKEND=http but OCR_HTTP_URL empty")
        return []

    headers: dict[str, str] = {}
    if settings.ocr_http_api_key:
        headers["x-Gateway-APIKey"] = settings.ocr_http_api_key
        headers["Authorization"] = f"Bearer {settings.ocr_http_api_key}"

    mode = (settings.ocr_http_mode or "multipart").strip().lower()
    try:
        if mode == "json":
            payload = {
                "key": ["image"],
                "value": [base64.b64encode(image_data).decode("ascii")],
            }
            headers.setdefault("Content-Type", "application/json")
            resp = requests.post(
                url, headers=headers, json=payload, timeout=settings.ocr_timeout_s
            )
        else:
            resp = requests.post(
                url,
                headers=headers,
                files={"file": ("page.png", image_data, "image/png")},
                timeout=settings.ocr_timeout_s,
            )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        logger.warning("HTTP OCR failed: %s", exc)
        return []

    return _parse_http_result(data)


def _parse_http_result(data: object) -> list[str]:
    """兼容常见 OCR HTTP 返回。"""
    if isinstance(data, list):
        return [str(x).strip() for x in data if str(x).strip()]
    if not isinstance(data, dict):
        return []

    # Clear remote_ocr: details[0].text
    details = data.get("details")
    if isinstance(details, list) and details:
        first = details[0]
        if isinstance(first, dict) and "text" in first:
            t = first["text"]
            if isinstance(t, list):
                return [str(x).strip() for x in t if str(x).strip()]
            if isinstance(t, str) and t.strip():
                return [t.strip()]

    # 简单 {texts: [...]} / {text: "..."}
    if isinstance(data.get("texts"), list):
        return [str(x).strip() for x in data["texts"] if str(x).strip()]
    if isinstance(data.get("text"), str) and data["text"].strip():
        return [data["text"].strip()]

    # lines
    if isinstance(data.get("lines"), list):
        return [str(x).strip() for x in data["lines"] if str(x).strip()]

    return []


def ocr_image_bytes(image_data: bytes) -> str:
    """对图片 bytes 做 OCR，返回换行拼接文本（可能为空）。"""
    settings = runtime_settings()
    if not settings.ocr_enabled:
        return ""
    if not image_data:
        return ""

    backend = (settings.ocr_backend or "rapid").strip().lower()
    try:
        if backend in {"http", "remote"}:
            lines = _http_ocr(image_data)
        elif backend == "qwen_ocr":
            lines = _qwen_ocr(image_data)
        else:
            lines = _init_local()(image_data)
    except Exception as exc:  # noqa: BLE001
        logger.warning("OCR error: %s", exc)
        return ""

    return "\n".join(lines).strip()


# --------------------------------------------------------------------------- #
# §23.13.9 阿里云专用 OCR（OpenAI 兼容 / dashscope compatible-mode）
# --------------------------------------------------------------------------- #
def _parse_openai_chat(data: object) -> list[str]:
    """解析 OpenAI 兼容 chat.completions 返回，提取 message.content 文本行。

    兼容 qwen OCR 的 JSON 包装格式：`` ```json {"text": "..."} ``` ``，
    会解包取内层 ``text`` 值；非 JSON 则按纯文本/多模态分段处理。
    """
    if not isinstance(data, dict):
        return []
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        # 部分接口把错误放在顶层 message/error
        err = data.get("error")
        if isinstance(err, dict) and err.get("message"):
            logger.warning("qwen_ocr remote error: %s", err.get("message"))
        return []
    msg = choices[0].get("message") if isinstance(choices[0], dict) else None
    content = msg.get("content") if isinstance(msg, dict) else None

    raw_text: str = ""
    if isinstance(content, str):
        raw_text = content
    elif isinstance(content, list):  # 多模态 content 取 text 段
        parts = [
            p.get("text", "")
            for p in content
            if isinstance(p, dict) and p.get("type") == "text"
        ]
        raw_text = "\n".join(p for p in parts if p)

    if not raw_text.strip():
        return []

    # qwen OCR 常返回 ```json {"text": "..."} ``` —— 解包取内层 text
    unwrapped = _unwrap_qwen_ocr_json(raw_text)
    if unwrapped is not None:
        return [ln for ln in unwrapped.splitlines() if ln.strip()]
    return [ln for ln in raw_text.splitlines() if ln.strip()]


def _unwrap_qwen_ocr_json(text: str) -> str | None:
    """若 text 为 qwen OCR 的 JSON 包装（含 ``"text"`` 键），返回内层文本；否则 None。"""
    import json
    import re

    t = text.strip()
    # 去 ```json ... ``` 围栏
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", t, re.DOTALL)
    if fence:
        t = fence.group(1).strip()
    if "{" not in t:
        return None
    try:
        obj = json.loads(t)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    # qwen OCR 可能用 text / processed_text / ocr_text 等键
    for key in ("text", "processed_text", "ocr_text", "content"):
        v = obj.get(key)
        if isinstance(v, str) and v.strip():
            return v
    return None


def _qwen_ocr(image_data: bytes) -> list[str]:
    """阿里云 qwen3.5-ocr 专用 OCR（OpenAI 兼容 chat.completions）。

    比通用 VLM 便宜且更准，作为 SCANNED 页主链路。失败返回空，不阻断文本路径。
    """
    settings = runtime_settings()
    key = (settings.ocr_api_key or "").strip()
    if not key:
        logger.warning("OCR_BACKEND=qwen_ocr but OCR_API_KEY empty")
        return []
    url = (settings.ocr_base_url or "").rstrip("/")
    if not url:
        logger.warning("OCR_BACKEND=qwen_ocr but OCR_BASE_URL empty")
        return []
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"

    model = (settings.ocr_model or "qwen3.5-ocr").strip()
    b64 = base64.b64encode(image_data).decode("ascii")
    data_uri = f"data:image/png;base64,{b64}"
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是一个高精度文档 OCR 引擎。请忠实转写图片中的全部可读内容："
                    "正文文字、表格（用 Markdown 表格）、行内/独立公式（用 LaTeX，"
                    "包裹于 $...$ 或 $$...$$）。严格保留原版面阅读顺序与标题层级，"
                    "不要编造未出现的内容，不要输出解释性文字。"
                ),
            },
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": data_uri}},
                    {
                        "type": "text",
                        "text": "请转写这张图片的全部可读内容（文字/表格/公式），"
                        "保留原版面顺序与层级，用 Markdown 输出。",
                    },
                ],
            },
        ],
        "temperature": 0.0,
        "max_tokens": 4096,
    }
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    try:
        resp = requests.post(url, headers=headers, json=payload, timeout=settings.ocr_timeout_s)
        resp.raise_for_status()
        return _parse_openai_chat(resp.json())
    except Exception as exc:
        logger.warning("qwen_ocr failed: %s", exc)
        return []


def ocr_available() -> bool:
    settings = runtime_settings()
    if not settings.ocr_enabled:
        return False
    backend = (settings.ocr_backend or "rapid").strip().lower()
    if backend in {"http", "remote"}:
        return bool((settings.ocr_http_url or "").strip())
    if backend == "qwen_ocr":
        return bool((settings.ocr_api_key or "").strip() and (settings.ocr_base_url or "").strip())
    _init_local()
    # 仅当真实引擎加载成功才算可用；依赖缺失时 _local_fn 会是永远返回 [] 的 stub，不得报 ok
    return _local_engine is not None
