"""Instagram URL canonicalization and shortcode extraction."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

SHORTCODE_RE = re.compile(r"^[A-Za-z0-9_-]{5,32}$")
IG_PATH_RE = re.compile(
    r"^/(?:[A-Za-z0-9._]+/)?(reel|reels|p|tv)/([A-Za-z0-9_-]{5,32})(?:/.*)?$"
)
ALLOWED_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com", "instagr.am"}


@dataclass(frozen=True)
class ParsedInstagramURL:
    """Canonicalized Instagram post/reel reference."""

    shortcode: str
    kind: str
    canonical_url: str


def parse_instagram_url(raw_url: str) -> ParsedInstagramURL:
    """Parse and normalize an Instagram Reel, Post, or TV URL."""
    candidate = raw_url.strip()
    if not candidate:
        raise ValueError("Empty URL")

    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r}")

    host = parsed.netloc.lower().split(":", 1)[0]
    if host not in ALLOWED_HOSTS:
        raise ValueError(f"Not an Instagram host: {host!r}")

    match = IG_PATH_RE.match(parsed.path)
    if not match:
        raise ValueError(f"Unsupported Instagram path: {parsed.path!r}")

    raw_kind, shortcode = match.group(1), match.group(2)
    if not SHORTCODE_RE.match(shortcode):
        raise ValueError(f"Invalid shortcode: {shortcode!r}")

    kind = "reel" if raw_kind in {"reel", "reels"} else raw_kind
    canonical_url = f"https://www.instagram.com/{kind}/{shortcode}/"
    return ParsedInstagramURL(shortcode=shortcode, kind=kind, canonical_url=canonical_url)
