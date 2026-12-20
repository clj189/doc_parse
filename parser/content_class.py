"""解析侧 content_class 枚举。切分策略仍由 rag_flow 的 strategy_registry 执行。"""

from __future__ import annotations

from enum import Enum


class ContentClass(str, Enum):
    TEXT = "text"
    SCANNED = "scanned"
    TABLE_HEAVY = "table_heavy"
    DRAWING = "drawing"
    IMAGE = "image"
    CODE = "code"
    EQUATION = "equation"
    MIXED = "mixed"

    @classmethod
    def from_str(cls, v: str | None) -> ContentClass:
        if not v:
            return cls.TEXT
        try:
            return cls(str(v).lower())
        except ValueError:
            return cls.TEXT
