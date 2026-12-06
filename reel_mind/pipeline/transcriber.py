"""Local speech-to-text transcription using faster-whisper with segment timestamps."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reel_mind.config import WhisperConfig


@dataclass(frozen=True)
class TranscriptSegment:
    """Single timestamped speech segment."""

    start: float
    end: float
    text: str


@dataclass(frozen=True)
class TranscriptResult:
    """Audio transcription output with optional timestamped segments."""

    text: str
    language: str
    duration_sec: float
    segments: list[TranscriptSegment] = field(default_factory=list)

    def format_timestamped(self, max_chars: int = 6000) -> str:
        """Format segments as '[MM:SS-MM:SS] text' for provenance-aware LLM prompts."""
        if not self.segments:
            return self.text[:max_chars]
        lines = [
            f"[{int(s.start)}s-{int(s.end)}s] {s.text}"
            for s in self.segments
            if s.text.strip()
        ]
        joined = "\n".join(lines)
        return joined[:max_chars] if joined else self.text[:max_chars]


class ReelTranscriber:
    """Lazy-loading faster-whisper wrapper."""

    def __init__(self, cfg: WhisperConfig) -> None:
        self.cfg = cfg
        self._model: Any | None = None

    def _get_model(self) -> Any:
        if self._model is None:
            from faster_whisper import WhisperModel

            self._model = WhisperModel(
                self.cfg.model_size,
                device=self.cfg.device,
                compute_type=self.cfg.compute_type,
            )
        return self._model

    def transcribe(self, audio_path: Path) -> TranscriptResult:
        """Transcribe audio with VAD enabled and retain segment timestamps."""
        model = self._get_model()
        raw_segments, info = model.transcribe(
            str(audio_path),
            vad_filter=True,
            beam_size=5,
        )
        segments: list[TranscriptSegment] = []
        parts: list[str] = []
        for seg in raw_segments:
            txt = seg.text.strip()
            if not txt:
                continue
            parts.append(txt)
            segments.append(
                TranscriptSegment(
                    start=round(float(getattr(seg, "start", 0.0)), 1),
                    end=round(float(getattr(seg, "end", 0.0)), 1),
                    text=txt,
                )
            )
        text = " ".join(parts).strip()
        language = str(getattr(info, "language", "") or "")
        duration = float(getattr(info, "duration", 0.0) or 0.0)
        return TranscriptResult(
            text=text,
            language=language,
            duration_sec=duration,
            segments=segments,
        )
