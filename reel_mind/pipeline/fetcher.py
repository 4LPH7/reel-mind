"""yt-dlp wrapper for audio, caption, and thumbnail extraction."""

from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from reel_mind.config import AppConfig


class FetchError(Exception):
    """Classified media fetch failure."""

    def __init__(self, error_code: str, reason: str, *, retryable: bool = False) -> None:
        super().__init__(reason)
        self.error_code = error_code
        self.reason = reason
        self.retryable = retryable


@dataclass(frozen=True)
class FetchedReel:
    """Extracted metadata and temporary audio path for one Reel."""

    shortcode: str
    url: str
    creator: str
    caption: str
    title: str
    upload_date: str
    duration_sec: float
    audio_path: Path
    has_thumbnail: bool


def classify_ytdlp_error(message: str) -> FetchError:
    """Map yt-dlp error strings to structured FetchError categories."""
    low = message.lower()
    if any(
        tok in low
        for tok in (
            "login required",
            "cookies",
            "sign in",
            "logged in",
            "checkpoint",
            "challenge_required",
            "user-agent",
        )
    ):
        return FetchError("auth_expired", message, retryable=True)
    if "429" in low or "rate limit" in low or "too many requests" in low:
        return FetchError("rate_limited", message, retryable=True)
    if any(
        tok in low
        for tok in (
            "no video formats found",
            "requested format is not available",
            "there is no video in this post",
        )
    ):
        return FetchError("image_carousel", message, retryable=False)
    if any(
        tok in low
        for tok in (
            "404",
            "not found",
            "private",
            "unavailable",
            "deleted",
            "does not exist",
            "restricted",
        )
    ):
        return FetchError("deleted", message, retryable=False)
    return FetchError("unknown", message, retryable=True)


def _format_upload_date(raw: str | None) -> str:
    if raw and len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    return ""


def _format_creator(info: dict[str, Any]) -> str:
    """Prefer a readable handle; Instagram's uploader_id is a numeric account id."""
    candidates = (info.get("channel"), info.get("uploader_id"), info.get("uploader"))
    raw = next(
        (s for s in (str(c or "").strip() for c in candidates) if s and not s.isdigit()),
        "",
    )
    if not raw:
        return ""
    return raw if raw.startswith("@") else f"@{raw}"


def _base_ydl_opts(cfg: AppConfig) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 30,
    }
    cookies_file = cfg.resolved_cookies_file
    if cookies_file is not None and cookies_file.exists():
        opts["cookiefile"] = str(cookies_file)
    elif cfg.fetcher.cookies_from_browser:
        opts["cookiesfrombrowser"] = (cfg.fetcher.cookies_from_browser,)
    return opts


def _find_downloaded_audio(work_dir: Path) -> Path | None:
    audio_exts = {".m4a", ".mp3", ".opus", ".ogg", ".webm", ".wav", ".mp4"}
    candidates = [
        p
        for p in work_dir.iterdir()
        if p.is_file() and p.suffix.lower() in audio_exts and not p.name.startswith("thumb")
    ]
    return candidates[0] if candidates else None


def _save_thumbnail_jpg(work_dir: Path, assets_dir: Path, shortcode: str) -> bool:
    thumb_exts = {".jpg", ".jpeg", ".png", ".webp"}
    thumbs = [p for p in work_dir.iterdir() if p.is_file() and p.suffix.lower() in thumb_exts]
    if not thumbs:
        return False
    src = thumbs[0]
    assets_dir.mkdir(parents=True, exist_ok=True)
    dest = assets_dir / f"{shortcode}.jpg"
    tmp_dest = assets_dir / f".tmp_{shortcode}.jpg"
    try:
        if src.suffix.lower() in {".jpg", ".jpeg"}:
            tmp_dest.write_bytes(src.read_bytes())
        else:
            subprocess.run(
                ["ffmpeg", "-y", "-i", str(src), "-frames:v", "1", "-q:v", "3", str(tmp_dest)],
                check=True,
                capture_output=True,
                timeout=20,
            )
        os.replace(tmp_dest, dest)
        return True
    except Exception:
        tmp_dest.unlink(missing_ok=True)
        return False


def fetch_reel(
    url: str,
    shortcode: str,
    work_dir: Path,
    cfg: AppConfig,
) -> FetchedReel:
    """Download audio + metadata (+ optional thumbnail) with retry on 429."""
    work_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = cfg.resolved_vault_dir / "assets"

    opts = _base_ydl_opts(cfg)
    opts.update(
        {
            "format": "bestaudio[ext=m4a]/bestaudio/best",
            "outtmpl": str(work_dir / f"{shortcode}.%(ext)s"),
            "writethumbnail": cfg.keep_thumbnails,
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "m4a",
                    "preferredquality": "128",
                }
            ],
        }
    )

    last_err: FetchError | None = None
    attempts = cfg.fetcher.max_retries + 1
    for attempt in range(attempts):
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
            if not isinstance(info, dict):
                raise FetchError("unknown", "yt-dlp returned empty metadata", retryable=False)
            audio_path = _find_downloaded_audio(work_dir)
            if audio_path is None:
                raise FetchError(
                    "image_carousel",
                    "No audio/video stream downloaded",
                    retryable=False,
                )
            has_thumb = (
                _save_thumbnail_jpg(work_dir, assets_dir, shortcode)
                if cfg.keep_thumbnails
                else False
            )
            return FetchedReel(
                shortcode=shortcode,
                url=url,
                creator=_format_creator(info),
                caption=str(info.get("description") or "").strip(),
                title=str(info.get("title") or "").strip(),
                upload_date=_format_upload_date(info.get("upload_date")),
                duration_sec=float(info.get("duration") or 0.0),
                audio_path=audio_path,
                has_thumbnail=has_thumb,
            )
        except DownloadError as exc:
            err = classify_ytdlp_error(str(exc))
            last_err = err
            if err.error_code == "rate_limited" and attempt + 1 < attempts:
                time.sleep(2 ** (attempt + 2))
                continue
            raise err from exc
        except FetchError:
            raise

    assert last_err is not None
    raise last_err


def download_video_for_vision(
    url: str,
    shortcode: str,
    work_dir: Path,
    cfg: AppConfig,
) -> Path | None:
    """Fetch a lightweight MP4 stream only when keyframe vision fallback runs."""
    work_dir.mkdir(parents=True, exist_ok=True)
    video_target = work_dir / f"{shortcode}_vision.mp4"
    opts = _base_ydl_opts(cfg)
    opts.update(
        {
            "format": "worst[ext=mp4]/best[height<=480][ext=mp4]/best[height<=480]/best",
            "outtmpl": str(work_dir / f"{shortcode}_vision.%(ext)s"),
        }
    )
    try:
        with YoutubeDL(opts) as ydl:
            ydl.extract_info(url, download=True)
    except DownloadError:
        return None
    if video_target.exists():
        return video_target
    for candidate in work_dir.glob(f"{shortcode}_vision.*"):
        if candidate.is_file():
            return candidate
    return None
