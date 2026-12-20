"""CSV 文本：整篇读出可读内容，不做按行转写。"""

from __future__ import annotations

from pathlib import Path

from parser.base import BaseLoader, Document


class CSVLoader(BaseLoader):
    """读取 .csv 为单个 Document（原文）。"""

    def __init__(self, encoding: str = "utf-8-sig") -> None:
        self.encoding = encoding

    def load(self, source: str) -> list[Document]:
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"csv file not found: {source}")

        text = _read_text(path, preferred=self.encoding)
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not text:
            return []

        return [
            Document(
                content=text,
                metadata={
                    "source": str(path),
                    "doc_type": "csv",
                    "encoding": self.encoding,
                },
            )
        ]


def _read_text(path: Path, *, preferred: str) -> str:
    raw = path.read_bytes()
    for enc in (preferred, "utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")
