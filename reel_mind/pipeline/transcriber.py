"""Local speech-to-text transcription using faster-whisper."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from reel_mind.config import WhisperConfig


@dataclass(frozen=True)
class TranscriptResult:
    """Audio transcription output."""

    text: str
    language: str
    duration_sec: float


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
        """Transcribe audio with VAD enabled to suppress music hallucinations."""
        model = self._get_model()
        segments, info = model.transcribe(
            str(audio_path),
            vad_filter=True,
            beam_size=5,
        )
        text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
        language = str(getattr(info, "language", "") or "")
        duration = float(getattr(info, "duration", 0.0) or 0.0)
        return TranscriptResult(text=text, language=language, duration_sec=duration)
