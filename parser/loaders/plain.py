"""免解析：txt / md / csv / html 整篇直出可读原文，不做结构拆分。"""

from __future__ import annotations

from pathlib import Path

from parser.base import BaseLoader, Document

_SUFFIX_DOC_TYPE: dict[str, str] = {
    ".txt": "text",
    ".md": "markdown",
    ".markdown": "markdown",
    ".csv": "csv",
    ".html": "html",
    ".htm": "html",
}


class PlainTextLoader(BaseLoader):
    """免解析统一 Loader：读原文 → 单个 Document。

    ``metadata.doc_type`` 仍按后缀区分 text/markdown/csv/html；
    ``metadata.parse_category`` 固定为 ``passthrough``。
    """

    def __init__(self, encoding: str = "utf-8") -> None:
        self.encoding = encoding

    def load(self, source: str) -> list[Document]:
        path = Path(source)
        if not path.is_file():
            raise FileNotFoundError(f"plain text file not found: {source}")

        text = _read_text(path, preferred=self.encoding)
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not text:
            return []

        suffix = path.suffix.lower()
        doc_type = _SUFFIX_DOC_TYPE.get(suffix, "text")
        return [
            Document(
                content=text,
                metadata={
                    "source": str(path),
                    "doc_type": doc_type,
                    "parse_category": "passthrough",
                    "encoding": self.encoding,
                },
            )
        ]


def _read_text(path: Path, *, preferred: str) -> str:
    raw = path.read_bytes()
    # utf-8-sig 始终先于 utf-8，避免 BOM 残留（CSV 常见）
    ordered: list[str] = []
    for enc in ("utf-8-sig", preferred, "utf-8", "gbk", "gb18030"):
        if enc not in ordered:
            ordered.append(enc)
    for enc in ordered:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")
