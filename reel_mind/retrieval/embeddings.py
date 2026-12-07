"""Local deterministic and OmniRoute-backed vector embeddings."""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

import numpy as np
from openai import OpenAI

from reel_mind.config import AppConfig
from reel_mind.storage.db import ReelDatabase

logger = logging.getLogger(__name__)
TOKEN_RE = re.compile(r"[a-z0-9_+#.-]{2,}")
_fallback_warned = False  # warn once per process when auto mode falls back to local_hash


def local_hash_embed(text: str, dims: int = 384) -> np.ndarray:
    """Compute a deterministic L2-normalized float32 feature-hashing vector."""
    vec = np.zeros(dims, dtype=np.float32)
    tokens = TOKEN_RE.findall(text.lower())
    if not tokens:
        return vec

    features: list[tuple[str, float]] = []
    for i, tok in enumerate(tokens):
        features.append((f"w:{tok}", 1.0))
        if i + 1 < len(tokens):
            features.append((f"b:{tok}_{tokens[i + 1]}", 1.25))
        if len(tok) >= 4:
            for j in range(len(tok) - 2):
                features.append((f"c:{tok[j : j + 3]}", 0.35))

    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        val = int.from_bytes(digest, "little")
        idx = val % dims
        sign = 1.0 if ((val >> 63) == 0) else -1.0
        vec[idx] += sign * weight

    norm = float(np.linalg.norm(vec))
    if norm > 0.0:
        vec /= norm
    return vec


def build_reel_embedding_text(item: dict[str, Any]) -> str:
    """Build canonical text representation of a Reel for embedding."""
    parts = [
        str(item.get("title") or ""),
        str(item.get("core_takeaway") or ""),
        " ".join(str(x) for x in item.get("facts", [])),
        " ".join(str(x) for x in item.get("techniques", [])),
        " ".join(str(x) for x in item.get("tools", [])),
        str(item.get("tags") or ""),
        str(item.get("transcript") or "")[:3000],
    ]
    return "\n".join(p.strip() for p in parts if p.strip())


def content_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class EmbeddingProvider:
    """Configurable embedding provider (OmniRoute /v1/embeddings or local_hash)."""

    def __init__(self, cfg: AppConfig, client: Any | None = None) -> None:
        self.cfg = cfg
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            api_key = self.cfg.secrets.omniroute_api_key
            if not api_key:
                raise RuntimeError("OMNIROUTE_API_KEY is not set")
            self._client = OpenAI(
                base_url=self.cfg.llm.base_url,
                api_key=api_key,
                timeout=self.cfg.llm.timeout_sec,
            )
        return self._client

    def _uses_omniroute(self) -> bool:
        mode = self.cfg.embeddings.provider.strip().lower()
        has_key = bool(self.cfg.secrets.omniroute_api_key) or (self._client is not None)
        return mode == "omniroute" or (mode == "auto" and has_key)

    def expected_model(self) -> str:
        """Model id embed_text returns when it does not fall back."""
        if self._uses_omniroute():
            return self.cfg.embeddings.model
        return f"local_hash:{self.cfg.embeddings.dims}"

    def embed_text(self, text: str) -> tuple[str, np.ndarray]:
        """Return (model_id, normalized_float32_vector)."""
        global _fallback_warned
        mode = self.cfg.embeddings.provider.strip().lower()
        dims = self.cfg.embeddings.dims

        if self._uses_omniroute():
            try:
                client = self._get_client()
                resp = client.embeddings.create(
                    model=self.cfg.embeddings.model,
                    input=text[:6000],
                )
                arr = np.asarray(resp.data[0].embedding, dtype=np.float32)
                norm = float(np.linalg.norm(arr))
                if norm > 0.0:
                    arr /= norm
                _fallback_warned = False  # re-arm so a later outage warns again
                return self.cfg.embeddings.model, arr
            except Exception as exc:
                if mode == "omniroute":
                    raise
                if not _fallback_warned:
                    logger.warning("OmniRoute embeddings unavailable; using local_hash (%s)", exc)
                    _fallback_warned = True

        return f"local_hash:{dims}", local_hash_embed(text, dims=dims)


def index_reel_embedding(
    db: ReelDatabase,
    provider: EmbeddingProvider,
    shortcode: str,
    text: str,
) -> bool:
    """Compute and store embedding for shortcode if content changed."""
    if not text.strip():
        return False
    c_hash = content_sha256(text)
    # ponytail: auto-mode rows stored during an outage stay local_hash; each manual
    # `reel-mind embed` retries OmniRoute for them (fails fast when it is down).
    if db.get_embedding_meta(shortcode) == (c_hash, provider.expected_model()):
        return False
    model_id, vec = provider.embed_text(text)
    db.save_embedding(
        shortcode,
        model=model_id,
        dims=int(vec.shape[0]),
        vector_bytes=vec.astype(np.float32).tobytes(),
        content_hash=c_hash,
    )
    return True


def reindex_all_embeddings(db: ReelDatabase, provider: EmbeddingProvider) -> int:
    """Index or refresh embeddings for all done Reels."""
    updated = 0
    for item in db.list_all_knowledge_with_meta():
        text = build_reel_embedding_text(item)
        if index_reel_embedding(db, provider, item["shortcode"], text):
            updated += 1
    return updated
