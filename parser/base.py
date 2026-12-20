"""全项目通用的 Document / Chunk 与 Loader / Splitter 抽象基类。"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class Document:
    """原始文档：Loader 的输出、Splitter 的输入。

    ``content_class`` 为该文档的语义类型（TEXT/SCANNED/TABLE_HEAVY/DRAWING/...），
    由 content_probe 在版面分析阶段逐页/逐区域判定（见 DEVELOPMENT_PLAN §23）。
    为 None 时由策略注册表按 doc_type 推断或回退 TEXT。
    """

    content: str
    metadata: dict = field(default_factory=dict)  # source, doc_type, domain, content_class, ...
    content_class: str | None = None


@dataclass
class Chunk:
    """切分后的知识单元：检索与建库的标准件。"""

    text: str
    metadata: dict = field(default_factory=dict)  # 继承 Document.metadata + chunk_index/char_start/char_end
    embedding: list[float] | None = None
    content_class: str | None = None  # 该 chunk 的语义类型（策略逐 chunk 应用）
    element_type: str | None = None  # 更细的元素类型（text/title/table/figure...）


class BaseLoader(ABC):
    """文档加载器抽象：任意 source → 统一 Document 列表。"""

    @abstractmethod
    def load(self, source: str) -> list[Document]:
        """从 source（路径或 URL）加载并返回 Document 列表。"""
        ...


class BaseSplitter(ABC):
    """文本切分器抽象：Document → Chunk 列表。"""

    @abstractmethod
    def split(self, doc: Document) -> list[Chunk]:
        """将单个 Document 切分为 Chunk 列表。"""
        ...
