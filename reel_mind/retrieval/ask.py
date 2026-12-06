"""Grounded cross-source QA synthesis (`reel-mind ask`)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from openai import OpenAI

from reel_mind.config import AppConfig
from reel_mind.retrieval.hybrid import HybridHit, HybridRetriever
from reel_mind.storage.db import ReelDatabase


@dataclass(frozen=True)
class AskResult:
    """Grounded synthesized answer plus cited Reel sources."""

    question: str
    answer: str
    sources: list[HybridHit]


class KnowledgeQA:
    """Synthesizes answers across saved Reels using hybrid retrieval + OmniRoute."""

    def __init__(
        self,
        cfg: AppConfig,
        db: ReelDatabase,
        *,
        retriever: HybridRetriever | None = None,
        client: Any | None = None,
    ) -> None:
        self.cfg = cfg
        self.db = db
        self.retriever = retriever or HybridRetriever(cfg, db)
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

    def _format_context(self, hits: list[HybridHit]) -> str:
        blocks: list[str] = []
        for hit in hits:
            lines = [
                f"[{hit.shortcode}] {hit.title} ({hit.url})",
                f"Takeaway: {hit.core_takeaway}",
            ]
            if hit.facts:
                lines.append("Facts: " + "; ".join(hit.facts))
            if hit.techniques:
                lines.append("Techniques: " + "; ".join(hit.techniques))
            if hit.tools:
                lines.append("Tools: " + ", ".join(hit.tools))
            if hit.evidence:
                ev_str = "; ".join(
                    f"{e.get('claim', '')} [{e.get('start_seconds', '?')}s-"
                    f"{e.get('end_seconds', '?')}s]"
                    for e in hit.evidence
                )
                lines.append(f"Evidence: {ev_str}")
            blocks.append("\n".join(lines))
        return "\n\n---\n\n".join(blocks)

    def ask(self, question: str, *, limit: int = 6) -> AskResult:
        """Retrieve relevant Reels and synthesize a cited answer."""
        hits = self.retriever.search(question, limit=limit)
        if not hits:
            return AskResult(
                question=question,
                answer="No saved Reels matched your question yet.",
                sources=[],
            )

        context = self._format_context(hits)
        system = (
            "You answer questions strictly using the user's saved Instagram Reel evidence below.\n"
            "Rules:\n"
            "- Cite every claim using [shortcode] (and timestamps when provided).\n"
            "- Synthesize patterns across multiple Reels when relevant.\n"
            "- If the saved Reels do not cover part of the question, state that gap explicitly."
        )
        client = self._get_client()
        resp = client.chat.completions.create(
            model=self.cfg.llm.model,
            temperature=0.2,
            messages=[
                {"role": "system", "content": system},
                {
                    "role": "user",
                    "content": f"QUESTION: {question}\n\nSAVED REELS:\n{context}",
                },
            ],
        )
        answer = (resp.choices[0].message.content or "").strip()
        return AskResult(question=question, answer=answer, sources=hits)
