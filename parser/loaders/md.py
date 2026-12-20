"""Markdown / HTML 文本：整篇读出可读内容，不做标题拆段。"""

from __future__ import annotations

from pathlib import Path

from parser.base import BaseLoader, Document


class MarkdownLoader(BaseLoader):
    """读取 .md / .markdown（及嗅探到的 html）为单个 Document。"""

    def __init__(self, encoding: str = "utf-8") -> None:
        self.encoding = encoding

    def load(self, source: str) -> list[Document]:
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"markdown file not found: {source}")

        text = path.read_text(encoding=self.encoding)
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not text:
            return []

        suffix = path.suffix.lower()
        doc_type = "html" if suffix in {".html", ".htm"} else "markdown"
        return [
            Document(
                content=text,
                metadata={
                    "source": str(path),
                    "doc_type": doc_type,
                    "encoding": self.encoding,
                },
            )
        ]
