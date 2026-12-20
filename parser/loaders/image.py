"""图片 Loader：png/jpg/webp/bmp → OCR → Document。"""

from __future__ import annotations

import logging
from pathlib import Path

from config import runtime_settings

from parser.base import BaseLoader, Document

logger = logging.getLogger(__name__)

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}


class ImageLoader(BaseLoader):
    """图片文件 OCR 成单个 Document。需 ``OCR_ENABLED=true``。"""

    def load(self, source: str) -> list[Document]:
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"image file not found: {source}")

        suffix = path.suffix.lower()
        if suffix not in IMAGE_SUFFIXES:
            raise ValueError(f"unsupported image type: {suffix}")

        settings = runtime_settings()
        if not settings.ocr_enabled:
            raise ValueError("图片入库需要开启 OCR（OCR_ENABLED=true）")

        from parser.ocr import ocr_image_bytes

        data = path.read_bytes()
        # 过小文件跳过
        if len(data) < 64:
            return []

        text = ocr_image_bytes(data)
        if not text:
            logger.warning("OCR empty for image: %s", path.name)
            return []

        return [
            Document(
                content=text,
                metadata={
                    "source": str(path),
                    "doc_type": "image",
                    "content_class": "image",  # §23.9.4：IMAGE 类 → pre_chunked，长图不再被切碎
                    "ocr": True,
                    "image_type": suffix.lstrip("."),
                    "image_ref": str(path),  # 供 VLM / 溯源引用原图
                },
            )
        ]
