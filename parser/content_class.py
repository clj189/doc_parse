"""解析侧 content_class 枚举。"""

from __future__ import annotations

from enum import Enum


class ContentClass(str, Enum):
    TEXT = "text"
    SCANNED = "scanned"
    TABLE_HEAVY = "table_heavy"
    DRAWING = "drawing"
    IMAGE = "image"
