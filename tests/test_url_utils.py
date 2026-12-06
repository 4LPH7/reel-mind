"""Tests for Instagram URL parsing and normalization."""

import pytest

from reel_mind.ingest.url_utils import parse_instagram_url


@pytest.mark.parametrize(
    ("raw", "expected_sc", "expected_url"),
    [
        (
            "https://www.instagram.com/reel/C9SEsmYCx_M/?igsh=MzRlODBiNWFlZA==",
            "C9SEsmYCx_M",
            "https://www.instagram.com/reel/C9SEsmYCx_M/",
        ),
        (
            "https://instagram.com/reels/AbCdEf12345/",
            "AbCdEf12345",
            "https://www.instagram.com/reel/AbCdEf12345/",
        ),
        (
            "https://m.instagram.com/some.creator/reel/XYZ-987_abc/?utm_source=ig_web_copy",
            "XYZ-987_abc",
            "https://www.instagram.com/reel/XYZ-987_abc/",
        ),
        (
            "https://www.instagram.com/p/PostCode123/",
            "PostCode123",
            "https://www.instagram.com/p/PostCode123/",
        ),
        (
            "https://www.instagram.com/tv/TvCode456/",
            "TvCode456",
            "https://www.instagram.com/tv/TvCode456/",
        ),
    ],
)
def test_parse_valid_instagram_urls(raw: str, expected_sc: str, expected_url: str) -> None:
    parsed = parse_instagram_url(raw)
    assert parsed.shortcode == expected_sc
    assert parsed.canonical_url == expected_url


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not-a-url",
        "ftp://www.instagram.com/reel/C9SEsmYCx_M/",
        "https://example.com/reel/C9SEsmYCx_M/",
        "https://www.instagram.com/explore/",
        "https://www.instagram.com/reel/ab/",
    ],
)
def test_parse_invalid_instagram_urls(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_instagram_url(raw)
