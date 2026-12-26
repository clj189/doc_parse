"""CAD 解析子系统（暂未对上传开放）：Loader + 词库 + 渲染。

对外入口：``CadLoader``。分发层 ``ParseCategory.CAD`` 仍拒绝上传。
"""

from __future__ import annotations

from typing import Any

__all__ = ["CadLoader"]


def __getattr__(name: str) -> Any:
    if name == "CadLoader":
        from parser.cad.loader import CadLoader

        return CadLoader
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
