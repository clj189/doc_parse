"""全项目通用的 Document 与 Loader 抽象基类。"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class Document:
    """原始文档：Loader 的输出。

    ``content_class`` 为语义类型（text/scanned/table_heavy/drawing/image/...），
    由版面探针或 Loader 写入；为 None 时下游可回退 text。
    """

    content: str
    metadata: dict = field(default_factory=dict)
    content_class: str | None = None


class BaseLoader(ABC):
    """文档加载器抽象：任意 source → Document 列表。"""

    @abstractmethod
    def load(self, source: str) -> list[Document]:
        """从 source（路径或 URL）加载并返回 Document 列表。"""
        ...
