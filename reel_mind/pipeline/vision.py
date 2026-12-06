"""Conditional keyframe extraction and OmniRoute vision fallback."""

from __future__ import annotations

import base64
import subprocess
from pathlib import Path
from typing import Any

from openai import OpenAI

from reel_mind.config import AppConfig

VISION_PROMPT = (
    "You are extracting knowledge from keyframes of a silent or music-only Instagram Reel. "
    "Transcribe ALL visible on-screen text verbatim (headings, overlays, code, commands, steps) "
    "and briefly describe what is being demonstrated visually. Keep it concise and factual."
)


def extract_keyframes(
    video_path: Path,
    out_dir: Path,
    *,
    duration_sec: float,
    positions: list[float],
) -> list[Path]:
    """Extract JPEG keyframes at normalized positions using ffmpeg."""
    out_dir.mkdir(parents=True, exist_ok=True)
    effective_duration = duration_sec if duration_sec > 1.0 else 10.0
    frames: list[Path] = []
    for idx, pos in enumerate(positions):
        clamped = max(0.05, min(0.95, pos))
        timestamp = round(effective_duration * clamped, 2)
        frame_path = out_dir / f"frame_{idx}.jpg"
        try:
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-ss",
                    str(timestamp),
                    "-i",
                    str(video_path),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale='min(768,iw)':-2",
                    "-q:v",
                    "4",
                    str(frame_path),
                ],
                check=True,
                capture_output=True,
                timeout=20,
            )
            if frame_path.exists() and frame_path.stat().st_size > 0:
                frames.append(frame_path)
        except Exception:
            continue
    return frames


class VisionExtractor:
    """Extracts text and visual context from Reel keyframes via OmniRoute."""

    def __init__(self, cfg: AppConfig, client: Any | None = None) -> None:
        self.cfg = cfg
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            api_key = self.cfg.secrets.omniroute_api_key
            if not api_key:
                raise RuntimeError("OMNIROUTE_API_KEY is not set in .env or environment")
            self._client = OpenAI(
                base_url=self.cfg.llm.base_url,
                api_key=api_key,
                timeout=self.cfg.llm.timeout_sec,
            )
        return self._client

    def describe_frames(self, frame_paths: list[Path]) -> str:
        """Send keyframes to OmniRoute vision model and return extracted text/context."""
        if not frame_paths:
            return ""
        content: list[dict[str, Any]] = [{"type": "text", "text": VISION_PROMPT}]
        for frame in frame_paths[:4]:
            encoded = base64.b64encode(frame.read_bytes()).decode("ascii")
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{encoded}"},
                }
            )

        client = self._get_client()
        response = client.chat.completions.create(
            model=self.cfg.active_vision_model,
            temperature=0.1,
            messages=[{"role": "user", "content": content}],
        )
        msg = response.choices[0].message.content or ""
        return msg.strip()
