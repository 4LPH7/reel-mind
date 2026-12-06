"""Pluggable source adapters for Instagram, YouTube/Shorts, and registry lookup."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import parse_qs, urlparse

from reel_mind.ingest.url_utils import parse_instagram_url

YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
    "www.youtu.be",
}


@dataclass(frozen=True)
class SourceReference:
    """Normalized media reference returned by any source adapter."""

    source_type: str  # instagram | youtube
    item_id: str
    canonical_url: str
    kind: str


class SourceAdapter(Protocol):
    """Protocol implemented by URL source adapters."""

    name: str

    def parse(self, raw_url: str) -> SourceReference: ...


class InstagramAdapter:
    """Adapter for Instagram Reels, Posts, and TV links."""

    name = "instagram"

    def parse(self, raw_url: str) -> SourceReference:
        parsed = parse_instagram_url(raw_url)
        return SourceReference(
            source_type="instagram",
            item_id=parsed.shortcode,
            canonical_url=parsed.canonical_url,
            kind=parsed.kind,
        )


class YouTubeAdapter:
    """Adapter for YouTube Shorts and standard YouTube watch/share links."""

    name = "youtube"

    def parse(self, raw_url: str) -> SourceReference:
        candidate = raw_url.strip()
        if not candidate:
            raise ValueError("Empty URL")
        parsed = urlparse(candidate)
        if parsed.scheme not in {"http", "https"}:
            raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r}")
        host = parsed.netloc.lower().split(":", 1)[0]
        if host not in YOUTUBE_HOSTS:
            raise ValueError(f"Not a YouTube host: {host!r}")

        vid = ""
        kind = "video"
        path = parsed.path.strip("/")
        if host.endswith("youtu.be"):
            vid = path.split("/", 1)[0]
        elif path.startswith("shorts/"):
            vid = path.split("/", 2)[1] if "/" in path else ""
            kind = "short"
        elif path == "watch":
            vid = parse_qs(parsed.query).get("v", [""])[0]

        if not YOUTUBE_ID_RE.match(vid):
            raise ValueError(f"Unsupported YouTube URL or video ID: {raw_url!r}")

        return SourceReference(
            source_type="youtube",
            item_id=f"yt_{vid}",
            canonical_url=f"https://www.youtube.com/watch?v={vid}",
            kind=kind,
        )


class SourceRegistry:
    """Resolves URLs across registered capture source adapters."""

    def __init__(self, adapters: list[SourceAdapter] | None = None) -> None:
        self.adapters: list[SourceAdapter] = adapters or [InstagramAdapter(), YouTubeAdapter()]

    def parse_url(self, raw_url: str) -> SourceReference:
        for adapter in self.adapters:
            try:
                return adapter.parse(raw_url)
            except ValueError:
                continue
        raise ValueError(f"Unsupported source URL: {raw_url!r}")


DEFAULT_SOURCE_REGISTRY = SourceRegistry()
