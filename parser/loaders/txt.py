"""纯文本：整篇读出可读内容。"""

from __future__ import annotations

from pathlib import Path

from parser.base import BaseLoader, Document


class TextLoader(BaseLoader):
    """读取 .txt 为单个 Document。"""

    def __init__(self, encoding: str = "utf-8") -> None:
        self.encoding = encoding

    def load(self, source: str) -> list[Document]:
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"text file not found: {source}")

        text = path.read_text(encoding=self.encoding)
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not text:
            return []

        return [
            Document(
                content=text,
                metadata={
                    "source": str(path),
                    "doc_type": "text",
                    "encoding": self.encoding,
                },
            )
        ]
