"""Tests for OmniRoute classifier and vision extractor."""

import json
from pathlib import Path
from types import SimpleNamespace

from reel_mind.config import AppConfig
from reel_mind.pipeline.classifier import ReelClassifier
from reel_mind.pipeline.vision import VisionExtractor


class FakeCompletions:
    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        content = self._responses.pop(0)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
        )


class FakeOpenAIClient:
    def __init__(self, responses: list[str]) -> None:
        self.completions = FakeCompletions(responses)
        self.chat = SimpleNamespace(completions=self.completions)


def test_classifier_retries_bad_json_and_normalizes() -> None:
    good_json = json.dumps(
        {
            "title": "Docker Compose Secrets",
            "category": "devtools",
            "core_takeaway": "Mount secrets instead of baking env vars into images.",
            "action_steps": ["Use docker secrets"],
            "tags": ["#Docker", "Self Hosting"],
            "concepts": ["infosec", "Docker"],
        }
    )
    client = FakeOpenAIClient(["not valid json {", good_json])
    cfg = AppConfig(taxonomy={"concept_aliases": {"infosec": "Cybersecurity"}})
    classifier = ReelClassifier(cfg, client=client)

    result = classifier.classify(
        caption="Docker tip",
        transcript="Never put secrets in Dockerfile ENV.",
        vision_text="",
        user_note="",
        canonical_concepts=["Cybersecurity", "Docker"],
    )

    assert len(client.completions.calls) == 2
    assert result.category == "DevTools"
    assert result.tags == ["docker", "self-hosting"]
    assert result.concepts == ["Cybersecurity", "Docker"]
    assert "Cybersecurity, Docker" in client.completions.calls[0]["messages"][0]["content"]


def test_vision_extractor_sends_base64_frames(tmp_path: Path) -> None:
    frame = tmp_path / "frame_0.jpg"
    frame.write_bytes(b"\xff\xd8\xff\xe0test")

    client = FakeOpenAIClient(["On-screen text: uv sync --frozen"])
    cfg = AppConfig()
    extractor = VisionExtractor(cfg, client=client)

    out = extractor.describe_frames([frame])
    assert "uv sync --frozen" in out
    msg_content = client.completions.calls[0]["messages"][0]["content"]
    assert msg_content[0]["type"] == "text"
    assert msg_content[1]["type"] == "image_url"
    assert msg_content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
