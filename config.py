"""doc_parser 配置。密钥只从本目录 .env 读取。"""

from __future__ import annotations

import logging
import time
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent
logger = logging.getLogger(__name__)

# model_config 覆盖结果短缓存，避免每次 OCR/VLM 都打库
_RUNTIME_TTL_S = 30.0
_runtime_cache: tuple[float, "Settings"] | None = None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = Field(default="0.0.0.0")
    port: int = Field(default=8300)
    jobs_dir: str = Field(default=str(ROOT_DIR / "data" / "jobs"))
    mysql_host: str = Field(default="127.0.0.1")
    mysql_port: int = Field(default=3306, ge=1, le=65535)
    mysql_user: str = Field(default="root")
    mysql_password: str = Field(default="")
    mysql_database: str = Field(default="doc_parser")
    job_ttl_hours: float = Field(default=24.0, gt=0)
    job_stale_seconds: float = Field(default=1800.0, ge=60)
    parse_concurrency: int = Field(
        default=2,
        ge=1,
        le=32,
        description="单个 worker 同时解析的任务数",
    )
    max_upload_mb: int = Field(
        default=100,
        ge=1,
        le=2048,
        description="单文件上传大小上限（MB）",
    )

    ocr_enabled: bool = Field(default=True)
    ocr_backend: str = Field(default="rapid")
    ocr_min_chars: int = Field(default=20, ge=0)
    pdf_table_extraction: bool = Field(default=True)
    ocr_pdf_scale: float = Field(default=2.0, gt=0)
    ocr_timeout_s: float = Field(default=60.0, gt=0)
    ocr_http_url: str = Field(default="")
    ocr_http_api_key: str = Field(default="")
    ocr_http_mode: str = Field(default="multipart")
    ocr_model: str = Field(default="qwen3.5-ocr")
    ocr_base_url: str = Field(
        default="https://dashscope.aliyuncs.com/compatible-mode/v1"
    )
    ocr_api_key: str = Field(default="")

    pptx_image_caption: bool = Field(default=True)
    pdf_formula_vlm: bool = Field(default=True)
    pdf_formula_max_blocks_per_page: int = Field(default=8, ge=0, le=64)

    cad_enabled: bool = Field(default=False)  # CAD 暂未开放
    cad_ingest_caption: bool = Field(default=True)
    cad_caption_timeout_s: float = Field(default=60.0, ge=5.0, le=600.0)
    cad_render_dpi: int = Field(default=200, ge=36, le=600)
    cad_frame_min_width: float = Field(default=3000.0, gt=0)
    cad_frame_min_height: float = Field(default=2000.0, gt=0)
    cad_max_frames: int = Field(default=24, ge=1, le=64)
    cad_images_dir: str = Field(default=str(ROOT_DIR / "data" / "cad_images"))
    dwg_converter: str = Field(default="libredwg")
    dwg_converter_bin: str = Field(default="")

    vlm_model: str = Field(default="qwen3.8-flash")
    vlm_base_url: str = Field(
        default="https://dashscope.aliyuncs.com/compatible-mode/v1"
    )
    vlm_api_key: str = Field(default="")
    vlm_for_scanned: bool = Field(default=False)

    def vlm_configured(self) -> bool:
        return bool((self.vlm_api_key or "").strip() and (self.vlm_model or "").strip())

    def vlm_endpoint(self):
        name = (self.vlm_model or "").strip() or "qwen-vl-plus"
        key = (self.vlm_api_key or "").strip()
        url = (self.vlm_base_url or "").strip() or (
            "https://dashscope.aliyuncs.com/compatible-mode/v1"
        )
        if not key:
            raise ValueError("未配置 VLM_API_KEY")

        class _Ep:
            def __init__(self) -> None:
                self.name = name
                self.base_url = url
                self.api_key = key
                self.kind = "llm"

        return _Ep()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """仅 .env / 环境变量（进程内缓存）。"""
    return Settings()


def invalidate_runtime_settings() -> None:
    """模型配置变更后调用，丢掉 runtime 缓存。"""
    global _runtime_cache
    _runtime_cache = None


def runtime_settings() -> Settings:
    """运行时配置：.env 打底，再用 model_config 表覆盖 OCR/VLM（短缓存）。"""
    global _runtime_cache
    now = time.time()
    if _runtime_cache is not None and now - _runtime_cache[0] < _RUNTIME_TTL_S:
        return _runtime_cache[1]

    base = get_settings()
    try:
        from db.model_config import apply_to_settings

        merged = apply_to_settings(base)
    except Exception:
        logger.exception("apply model_config failed; fallback to .env")
        merged = base
    _runtime_cache = (now, merged)
    return merged
