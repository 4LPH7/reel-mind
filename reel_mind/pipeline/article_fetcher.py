"""Lightweight SSRF-guarded HTML/Markdown article text extractor."""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urlparse

import httpx

from reel_mind.capture.adapters import is_public_http_host
from reel_mind.pipeline.fetcher import FetchError

MAX_ARTICLE_BYTES = 1_500_000


@dataclass(frozen=True)
class FetchedArticle:
    """Extracted readable metadata and body text for a web article."""

    shortcode: str
    url: str
    domain: str
    title: str
    description: str
    text: str


class _ReadableHTMLParser(HTMLParser):
    SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "aside"}

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.description = ""
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        if low in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if low == "title":
            self._in_title = True
        elif low == "meta":
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            if attr_map.get("name", "").lower() == "description" and not self.description:
                self.description = attr_map.get("content", "").strip()
            elif attr_map.get("property", "").lower() == "og:description" and not self.description:
                self.description = attr_map.get("content", "").strip()

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in self.SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif low == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        cleaned = re.sub(r"\s+", " ", data).strip()
        if not cleaned:
            return
        if self._in_title:
            self.title_parts.append(cleaned)
        else:
            self.text_parts.append(cleaned)


def parse_article_html(html: str, *, shortcode: str, url: str) -> FetchedArticle:
    """Extract title, description, and readable body text from raw HTML."""
    parser = _ReadableHTMLParser()
    parser.feed(html)
    title = " ".join(parser.title_parts).strip()
    body = re.sub(r"\s+", " ", " ".join(parser.text_parts)).strip()[:12000]
    domain = urlparse(url).netloc.lower()
    return FetchedArticle(
        shortcode=shortcode,
        url=url,
        domain=domain,
        title=title,
        description=parser.description,
        text=body,
    )


def fetch_article(
    url: str,
    shortcode: str,
    *,
    client: httpx.Client | None = None,
) -> FetchedArticle:
    """Fetch an article URL safely (SSRF-checked) and extract readable text."""
    parsed = urlparse(url)
    host = parsed.netloc.lower().split(":", 1)[0]
    if parsed.scheme not in {"http", "https"} or not is_public_http_host(host):
        raise FetchError("deleted", f"Blocked non-public article host: {host}", retryable=False)

    active = client or httpx.Client(
        timeout=15.0,
        follow_redirects=True,
        headers={"User-Agent": "ReelMind/0.6 (+https://github.com/4LPH7/reel-mind)"},
    )
    close_after = client is None
    try:
        resp = active.get(url)
        final_host = urlparse(str(resp.url)).netloc.lower().split(":", 1)[0]
        if not is_public_http_host(final_host):
            raise FetchError(
                "deleted",
                f"Redirected to non-public host: {final_host}",
                retryable=False,
            )
        if resp.status_code in {404, 410}:
            raise FetchError("deleted", f"HTTP {resp.status_code}", retryable=False)
        if resp.status_code == 429:
            raise FetchError("rate_limited", "HTTP 429", retryable=True)
        if resp.status_code >= 400:
            raise FetchError(
                "unknown",
                f"HTTP {resp.status_code}",
                retryable=resp.status_code >= 500,
            )
        raw_text = resp.text[:MAX_ARTICLE_BYTES]
    except FetchError:
        raise
    except httpx.TimeoutException as exc:
        raise FetchError("rate_limited", f"Article timeout: {exc}", retryable=True) from exc
    except Exception as exc:
        raise FetchError("unknown", str(exc), retryable=True) from exc
    finally:
        if close_after:
            active.close()

    ctype = resp.headers.get("content-type", "").lower()
    if "text/plain" in ctype or "text/markdown" in ctype:
        return FetchedArticle(
            shortcode=shortcode,
            url=str(resp.url),
            domain=final_host,
            title=shortcode,
            description="",
            text=raw_text[:12000],
        )
    return parse_article_html(raw_text, shortcode=shortcode, url=str(resp.url))
