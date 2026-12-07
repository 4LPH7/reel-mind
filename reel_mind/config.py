"""Typed configuration loading from config.yaml and .env overrides."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class FetcherConfig(BaseModel):
    """Settings for yt-dlp media and metadata retrieval."""

    min_delay_sec: float = Field(default=3.5, ge=0.0)
    max_delay_sec: float = Field(default=6.5, ge=0.0)
    max_retries: int = Field(default=2, ge=0)
    cookies_file: Path | None = None
    cookies_from_browser: str | None = None


class WorkerConfig(BaseModel):
    """Settings for leases, backoff retries, and dead-letter handling."""

    lease_sec: int = Field(default=300, ge=30)
    max_job_retries: int = Field(default=3, ge=1)
    base_backoff_sec: int = Field(default=30, ge=1)
    max_backoff_sec: int = Field(default=3600, ge=10)


class WhisperConfig(BaseModel):
    """Settings for local faster-whisper transcription."""

    model_size: str = "small"
    device: str = "auto"
    compute_type: str = "int8"


class VisionFallbackConfig(BaseModel):
    """Settings for conditional keyframe vision extraction."""

    enabled: bool = True
    min_transcript_chars: int = Field(default=60, ge=0)
    frame_positions: list[float] = Field(default_factory=lambda: [0.15, 0.45, 0.75, 0.90])


class LLMConfig(BaseModel):
    """Settings for OmniRoute OpenAI-compatible inference."""

    base_url: str = "http://127.0.0.1:20128/v1"
    model: str = "auto/best-fast"
    vision_model: str | None = None
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    timeout_sec: float = Field(default=45.0, gt=0.0)
    max_injected_concepts: int = Field(default=60, ge=1)


class EmbeddingsConfig(BaseModel):
    """Settings for local-hash or OmniRoute semantic embeddings."""

    provider: str = "auto"  # auto | omniroute | local_hash
    model: str = "text-embedding-3-small"
    dims: int = Field(default=384, ge=64, le=3072)


class TelegramConfig(BaseModel):
    """Settings for Telegram Bot API long-polling and notifications."""

    enabled: bool = False
    allowed_chat_ids: list[int] = Field(default_factory=list)
    poll_timeout_sec: int = Field(default=30, ge=5, le=50)
    notify_on_complete: bool = True


class CaptureConfig(BaseModel):
    """Settings for multi-source URL adapters and drop-folder watching."""

    allow_articles: bool = True
    drop_folder: Path = Path("./data/drop")
    drop_poll_sec: float = Field(default=10.0, ge=1.0)


class TaxonomyConfig(BaseModel):
    """Allowed categories, seed concepts, and alias normalization."""

    categories: list[str] = Field(
        default_factory=lambda: [
            "DevTools",
            "AI & Agents",
            "Security & Hacking",
            "Productivity",
            "Design & UI",
            "Finance",
            "Health & Fitness",
            "Cooking",
            "Career",
            "Other",
        ]
    )
    seed_concepts: list[str] = Field(default_factory=list)
    concept_aliases: dict[str, str] = Field(default_factory=dict)


class EnvSecrets(BaseSettings):
    """Environment overrides loaded from process env or .env."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    omniroute_base_url: str | None = None
    omniroute_api_key: str = ""
    omniroute_model: str | None = None
    omniroute_vision_model: str | None = None
    reel_mind_webhook_secret: str = ""
    telegram_bot_token: str = ""
    telegram_allowed_chat_ids: str = ""


class AppConfig(BaseModel):
    """Root application configuration."""

    base_dir: Path = Path(".")
    vault_dir: Path = Path("./vault")
    db_path: Path = Path("./data/state.db")
    temp_dir: Path = Path("./data/tmp")
    keep_thumbnails: bool = True
    fetcher: FetcherConfig = Field(default_factory=FetcherConfig)
    worker: WorkerConfig = Field(default_factory=WorkerConfig)
    whisper: WhisperConfig = Field(default_factory=WhisperConfig)
    vision_fallback: VisionFallbackConfig = Field(default_factory=VisionFallbackConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    embeddings: EmbeddingsConfig = Field(default_factory=EmbeddingsConfig)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    capture: CaptureConfig = Field(default_factory=CaptureConfig)
    taxonomy: TaxonomyConfig = Field(default_factory=TaxonomyConfig)
    secrets: EnvSecrets = Field(default_factory=EnvSecrets)

    def resolve_path(self, path: Path) -> Path:
        """Resolve relative paths against base_dir."""
        return path if path.is_absolute() else (self.base_dir / path).resolve()

    @property
    def resolved_vault_dir(self) -> Path:
        return self.resolve_path(self.vault_dir)

    @property
    def resolved_db_path(self) -> Path:
        return self.resolve_path(self.db_path)

    @property
    def resolved_temp_dir(self) -> Path:
        return self.resolve_path(self.temp_dir)

    @property
    def resolved_logs_dir(self) -> Path:
        return self.resolved_db_path.parent / "logs"

    @property
    def resolved_lock_path(self) -> Path:
        return self.resolved_db_path.parent / "worker.lock"

    @property
    def resolved_drop_dir(self) -> Path:
        return self.resolve_path(self.capture.drop_folder)

    @property
    def resolved_cookies_file(self) -> Path | None:
        if self.fetcher.cookies_file is None:
            return None
        return self.resolve_path(self.fetcher.cookies_file)

    @property
    def active_vision_model(self) -> str:
        return self.llm.vision_model or self.llm.model


def load_config(
    config_path: Path | str = "config.yaml",
    env_file: Path | str | None = ".env",
) -> AppConfig:
    """Load config.yaml merged with .env and environment variable overrides."""
    cfg_path = Path(config_path).resolve()
    base_dir = cfg_path.parent
    raw: dict[str, Any] = {}
    if cfg_path.exists():
        loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw = loaded

    env_path = Path(env_file) if env_file is not None else None
    if env_path is not None and not env_path.is_absolute():
        env_path = base_dir / env_path
    if env_path is not None and env_path.exists():
        secrets = EnvSecrets(_env_file=env_path)
    else:
        secrets = EnvSecrets(_env_file=None)

    cfg = AppConfig.model_validate({**raw, "base_dir": base_dir})
    if secrets.omniroute_base_url:
        cfg.llm.base_url = secrets.omniroute_base_url
    if secrets.omniroute_model:
        cfg.llm.model = secrets.omniroute_model
    if secrets.omniroute_vision_model:
        cfg.llm.vision_model = secrets.omniroute_vision_model
    if secrets.telegram_allowed_chat_ids:
        parsed_ids = [
            int(part.strip())
            for part in secrets.telegram_allowed_chat_ids.split(",")
            if part.strip().lstrip("-").isdigit()
        ]
        if parsed_ids:
            cfg.telegram.allowed_chat_ids = parsed_ids
            if secrets.telegram_bot_token:
                cfg.telegram.enabled = True
    cfg.secrets = secrets
    return cfg
