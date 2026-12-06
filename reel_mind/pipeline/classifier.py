"""OmniRoute LLM classifier producing validated structured JSON for Obsidian."""

from __future__ import annotations

import json
import re
from typing import Any

from openai import OpenAI
from pydantic import BaseModel, Field, ValidationError

from reel_mind.config import AppConfig
from reel_mind.storage.vault_writer import normalize_concept


class ClassificationResult(BaseModel):
    """Structured classification schema returned by OmniRoute."""

    title: str = Field(..., min_length=1, max_length=120)
    category: str = Field(..., min_length=1, max_length=60)
    core_takeaway: str = Field(..., min_length=1, max_length=600)
    action_steps: list[str] = Field(default_factory=list, max_length=6)
    tags: list[str] = Field(default_factory=list, max_length=8)
    concepts: list[str] = Field(default_factory=list, max_length=4)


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
    ) -> list[dict[str, str]]:
        categories_str = ", ".join(self.cfg.taxonomy.categories)
        concepts_str = ", ".join(canonical_concepts) if canonical_concepts else "(none yet)"

        system = (
            "You organize saved Instagram Reels into concise, accurate Obsidian knowledge notes.\n"
            "Return ONLY a single valid JSON object with keys:\n"
            '  "title": concise descriptive title (max 80 chars),\n'
            f'  "category": exact match from [{categories_str}],\n'
            '  "core_takeaway": 1-2 sentence synthesis of the actual value,\n'
            '  "action_steps": list of concrete next steps (0-4 items; [] if informational),\n'
            '  "tags": 2-6 lowercase kebab-case tags,\n'
            '  "concepts": 1-4 high-level Obsidian Concept names for [[wikilinks]].\n'
            "Rules:\n"
            "- Reuse existing canonical concepts whenever semantically matching to prevent graph "
            f"fragmentation: [{concepts_str}].\n"
            "- Never invent facts or action steps not supported by the provided text.\n"
            "- If signal is too thin or entertainment only, use 'Other' and say so plainly."
        )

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

        tags: list[str] = []
        for raw_tag in parsed.tags:
            slug = _slug_tag(raw_tag)
            if slug and slug not in tags:
                tags.append(slug)

        concepts: list[str] = []
        seen_c: set[str] = set()
        for raw_concept in parsed.concepts:
            norm = normalize_concept(raw_concept, self.cfg.taxonomy.concept_aliases)
            if norm and norm.lower() not in seen_c:
                seen_c.add(norm.lower())
                concepts.append(norm)

        steps = [s.strip() for s in parsed.action_steps if s.strip()][:4]
        return ClassificationResult(
            title=parsed.title.strip(),
            category=category,
            core_takeaway=parsed.core_takeaway.strip(),
            action_steps=steps,
            tags=tags[:6],
            concepts=concepts[:4],
        )

    def classify(
        self,
        *,
        caption: str,
        transcript: str,
        vision_text: str,
        user_note: str,
        canonical_concepts: list[str],
    ) -> ClassificationResult:
        """Call OmniRoute JSON mode, validate with Pydantic, and retry once on bad JSON."""
        client = self._get_client()
        messages = self._build_messages(
            caption=caption,
            transcript=transcript,
            vision_text=vision_text,
            user_note=user_note,
            canonical_concepts=canonical_concepts,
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
