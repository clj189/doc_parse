"""网页 Loader：requests 抓取 + trafilatura 提取正文。"""

from __future__ import annotations

import time
from datetime import datetime, timezone

import requests
import trafilatura

from parser.base import BaseLoader, Document

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; RagFlowBot/0.1; +https://localhost) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}


class WebLoader(BaseLoader):
    """输入 URL → 去广告/导航后的正文 Document。"""

    def __init__(
        self,
        timeout: float = 30.0,
        max_retries: int = 3,
        retry_backoff: float = 0.5,
        session: requests.Session | None = None,
    ) -> None:
        if max_retries < 1:
            raise ValueError("max_retries must be >= 1")
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_backoff = retry_backoff
        self.session = session or requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)

    def load(self, source: str) -> list[Document]:
        url = source.strip()
        if not url:
            raise ValueError("url must not be empty")

        html = self._fetch_html(url)
        content, title = self._extract_content(html, url)
        if not content:
            raise ValueError(f"failed to extract main content from: {url}")

        fetch_time = datetime.now(timezone.utc).isoformat()
        return [
            Document(
                content=content,
                metadata={
                    "source": url,
                    "url": url,
                    "doc_type": "web",
                    "title": title or "",
                    "fetch_time": fetch_time,
                },
            )
        ]

    def _fetch_html(self, url: str) -> str:
        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                response = self.session.get(url, timeout=self.timeout)
                response.raise_for_status()
                response.encoding = response.apparent_encoding or response.encoding
                html = response.text
                if not html.strip():
                    raise ValueError(f"empty HTML response from: {url}")
                return html
            except (requests.RequestException, ValueError) as exc:
                last_error = exc
                if attempt < self.max_retries:
                    time.sleep(self.retry_backoff * attempt)
        raise RuntimeError(f"failed to fetch url after {self.max_retries} attempts: {url}") from last_error

    def _extract_content(self, html: str, url: str) -> tuple[str, str]:
        text = trafilatura.extract(
            html,
            url=url,
            include_comments=False,
            include_tables=True,
            favor_precision=True,
        )
        title = ""
        metadata = trafilatura.extract_metadata(html, default_url=url)
        if metadata is not None and getattr(metadata, "title", None):
            title = str(metadata.title).strip()
        return (text or "").strip(), title
