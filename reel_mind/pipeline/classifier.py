"""OmniRoute LLM classifier producing structured knowledge, relationships, and provenance."""

from __future__ import annotations

import json
import re
from typing import Any

from openai import OpenAI
from pydantic import BaseModel, Field, ValidationError

from reel_mind.config import AppConfig
from reel_mind.storage.vault_writer import normalize_concept

ALLOWED_CONTENT_TYPES = {
    "tutorial",
    "tip",
    "opinion",
    "tool_demo",
    "news",
    "entertainment",
    "other",
}


class ConceptRelationship(BaseModel):
    """Directed semantic relationship between two concepts."""

    source: str = Field(..., min_length=1, max_length=80)
    relation: str = Field(..., min_length=1, max_length=40)
    target: str = Field(..., min_length=1, max_length=80)
    evidence: str = Field(default="", max_length=240)


class EvidenceClaim(BaseModel):
    """Provenance-backed claim linked to optional media timestamps."""

    claim: str = Field(..., min_length=1, max_length=300)
    start_seconds: float | None = Field(default=None, ge=0.0)
    end_seconds: float | None = Field(default=None, ge=0.0)


class ClassificationResult(BaseModel):
    """Structured classification and knowledge extraction schema."""

    title: str = Field(..., min_length=1, max_length=120)
    content_type: str = Field(default="tip", max_length=32)
    category: str = Field(..., min_length=1, max_length=60)
    quality_score: int = Field(default=3, ge=1, le=5)
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    core_takeaway: str = Field(..., min_length=1, max_length=600)
    facts: list[str] = Field(default_factory=list, max_length=6)
    techniques: list[str] = Field(default_factory=list, max_length=6)
    action_steps: list[str] = Field(default_factory=list, max_length=6)
    tools: list[str] = Field(default_factory=list, max_length=6)
    tags: list[str] = Field(default_factory=list, max_length=8)
    concepts: list[str] = Field(default_factory=list, max_length=4)
    relationships: list[ConceptRelationship] = Field(default_factory=list, max_length=6)
    evidence: list[EvidenceClaim] = Field(default_factory=list, max_length=6)


def _slug_tag(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", raw.strip().lower().lstrip("#"))
    return cleaned.strip("-")


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


class ReelClassifier:
    """Classifies transcribed/visualized Reels via OmniRoute OpenAI-compatible API."""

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

    def _build_messages(
        self,
        *,
        caption: str,
        transcript: str,
        vision_text: str,
        user_note: str,
        canonical_concepts: list[str],
        feedback_examples: str = "",
    ) -> list[dict[str, str]]:
        categories_str = ", ".join(self.cfg.taxonomy.categories)
        concepts_str = ", ".join(canonical_concepts) if canonical_concepts else "(none yet)"

        system = (
            "You organize saved Instagram Reels into structured Obsidian knowledge notes.\n"
            "Return ONLY a single valid JSON object with keys:\n"
            '  "title": concise descriptive title (max 80 chars),\n'
            '  "content_type": one of [tutorial, tip, opinion, tool_demo, news, entertainment, '
            'other],\n'
            f'  "category": exact match from [{categories_str}],\n'
            '  "quality_score": integer 1-5 (1=fluff, 5=high-signal reusable knowledge),\n'
            '  "confidence": float 0.0-1.0,\n'
            '  "core_takeaway": 1-2 sentence synthesis of the actual value,\n'
            '  "facts": 0-4 verified factual statements from the Reel,\n'
            '  "techniques": 0-4 reusable workflows or patterns,\n'
            '  "action_steps": 0-4 concrete next steps ([] if purely informational),\n'
            '  "tools": 0-6 named tools, CLI apps, or libraries mentioned,\n'
            '  "tags": 2-6 lowercase kebab-case tags,\n'
            '  "concepts": 1-4 high-level Obsidian Concept names for [[wikilinks]],\n'
            '  "relationships": 0-4 objects {"source","relation","target","evidence"},\n'
            '  "evidence": 0-4 objects {"claim","start_seconds","end_seconds"} referencing '
            "timestamps when present.\n"
            "Rules:\n"
            "- Reuse existing canonical concepts whenever semantically matching to prevent graph "
            f"fragmentation: [{concepts_str}].\n"
            "- Never invent facts, tools, timestamps, or action steps not in the source.\n"
            "- If signal is too thin or entertainment only, use 'Other' and say so plainly."
        )
        if feedback_examples.strip():
            system += f"\n\nApproved user preferences from past corrections:\n{feedback_examples}"

        parts: list[str] = []
        if user_note.strip():
            parts.append(f"USER NOTE (why saved): {user_note.strip()}")
        if caption.strip():
            parts.append(f"INSTAGRAM CAPTION:\n{caption.strip()[:2000]}")
        if transcript.strip():
            parts.append(f"SPEECH TRANSCRIPT:\n{transcript.strip()[:6000]}")
        if vision_text.strip():
            parts.append(f"ON-SCREEN KEYFRAME TEXT/VISUALS:\n{vision_text.strip()[:3000]}")
        if not parts:
            parts.append("No caption, speech, or visual text was extracted.")

        return [
            {"role": "system", "content": system},
            {"role": "user", "content": "\n\n".join(parts)},
        ]

    def _normalize_result(self, parsed: ClassificationResult) -> ClassificationResult:
        allowed = self.cfg.taxonomy.categories
        allowed_map = {c.lower(): c for c in allowed}
        category = allowed_map.get(parsed.category.strip().lower(), "Other")
        if category not in allowed and allowed:
            category = allowed[-1]

        ctype = parsed.content_type.strip().lower()
        if ctype not in ALLOWED_CONTENT_TYPES:
            ctype = "other"

        tags: list[str] = []
        for raw_tag in parsed.tags:
            slug = _slug_tag(raw_tag)
            if slug and slug not in tags:
                tags.append(slug)

        aliases = self.cfg.taxonomy.concept_aliases
        concepts: list[str] = []
        seen_c: set[str] = set()
        for raw_concept in parsed.concepts:
            norm = normalize_concept(raw_concept, aliases)
            if norm and norm.lower() not in seen_c:
                seen_c.add(norm.lower())
                concepts.append(norm)

        rels: list[ConceptRelationship] = []
        for rel in parsed.relationships:
            src = normalize_concept(rel.source, aliases)
            tgt = normalize_concept(rel.target, aliases)
            relation = re.sub(r"\s+", "_", rel.relation.strip().lower())
            if src and tgt and relation:
                rels.append(
                    ConceptRelationship(
                        source=src,
                        relation=relation,
                        target=tgt,
                        evidence=rel.evidence.strip(),
                    )
                )

        return ClassificationResult(
            title=parsed.title.strip(),
            content_type=ctype,
            category=category,
            quality_score=parsed.quality_score,
            confidence=round(parsed.confidence, 2),
            core_takeaway=parsed.core_takeaway.strip(),
            facts=[s.strip() for s in parsed.facts if s.strip()][:4],
            techniques=[s.strip() for s in parsed.techniques if s.strip()][:4],
            action_steps=[s.strip() for s in parsed.action_steps if s.strip()][:4],
            tools=[s.strip() for s in parsed.tools if s.strip()][:6],
            tags=tags[:6],
            concepts=concepts[:4],
            relationships=rels[:4],
            evidence=parsed.evidence[:4],
        )

    def classify(
        self,
        *,
        caption: str,
        transcript: str,
        vision_text: str,
        user_note: str,
        canonical_concepts: list[str],
        feedback_examples: str = "",
    ) -> ClassificationResult:
        """Call OmniRoute JSON mode, validate with Pydantic, and retry once on bad JSON."""
        client = self._get_client()
        messages = self._build_messages(
            caption=caption,
            transcript=transcript,
            vision_text=vision_text,
            user_note=user_note,
            canonical_concepts=canonical_concepts,
            feedback_examples=feedback_examples,
        )

        last_error = ""
        for attempt in range(2):
            call_messages = list(messages)
            if attempt == 1 and last_error:
                call_messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"Your previous JSON failed validation ({last_error}). "
                            "Return ONLY valid JSON matching the exact schema."
                        ),
                    }
                )
            response = client.chat.completions.create(
                model=self.cfg.llm.model,
                temperature=self.cfg.llm.temperature,
                response_format={"type": "json_object"},
                messages=call_messages,
            )
            raw_content = response.choices[0].message.content or ""
            try:
                data = json.loads(_strip_json_fences(raw_content))
                parsed = ClassificationResult.model_validate(data)
                return self._normalize_result(parsed)
            except (json.JSONDecodeError, ValidationError) as exc:
                last_error = str(exc)
                continue

        raise ValueError(f"Classifier failed after retry: {last_error}")
