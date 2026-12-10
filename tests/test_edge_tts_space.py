import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import edge_tts_space


class FakeResponse:
    def __init__(self, value=None, content=b"", headers=None):
        self.value = value
        self.content = content
        self.headers = headers or {}

    def raise_for_status(self):
        return None

    def json(self):
        return self.value


class FakeStream:
    def __init__(self, lines):
        self.lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def raise_for_status(self):
        return None

    def iter_lines(self):
        return iter(self.lines)


class FakeSpaceClient:
    def __init__(self):
        self.posts = []
        self.event = None
        self.config = {
            "components": [
                {"id": 101, "type": "textbox", "props": {"label": "Input Text"}},
                {
                    "id": 102,
                    "type": "dropdown",
                    "props": {
                        "label": "Select Voice",
                        "choices": list(edge_tts_space.VOICE_LABELS.values()),
                    },
                },
                {
                    "id": 103,
                    "type": "slider",
                    "props": {"label": "Speech Rate Adjustment (%)"},
                },
                {
                    "id": 104,
                    "type": "slider",
                    "props": {"label": "Pitch Adjustment (Hz)"},
                },
                {
                    "id": 120,
                    "type": "button",
                    "props": {"value": "Generate Speech"},
                },
            ],
            "dependencies": [
                {
                    "id": 17,
                    "api_name": "tts_interface",
                    "targets": [[120, "click"]],
                    "inputs": [101, 102, 103, 104],
                    "backend_fn": True,
                }
            ],
        }

    def get(self, url):
        if url.endswith("/config"):
            return FakeResponse(value=self.config)
        return FakeResponse(
            content=b"\xff\xf3\x64\xc4\x00\x00",
            headers={"content-type": "audio/mpeg"},
        )

    def post(self, url, json):
        self.posts.append((url, json))
        return FakeResponse(value={"event_id": "job-1"})

    def stream(self, method, url, params):
        event = self.event or {
            "msg": "process_completed",
            "success": True,
            "output": {
                "data": [
                    {
                        "path": "/tmp/edge-tts.mp3",
                        "url": "/gradio_api/file=/tmp/edge-tts.mp3",
                    },
                    None,
                ]
            },
        }
        return FakeStream([f"data: {json.dumps(event)}"])


@pytest.fixture
def fake_space(monkeypatch):
    client = FakeSpaceClient()
    client_factory = MagicMock(return_value=client)
    monkeypatch.setattr(edge_tts_space.httpx, "Client", client_factory)
    monkeypatch.setattr(edge_tts_space, "_space_api", None)
    monkeypatch.setattr(edge_tts_space, "_space_token", None)
    return client, client_factory


@pytest.mark.parametrize(
    ("text", "voice"),
    [
        ("Hello Kira.", "en-IN-NeerjaNeural - en-IN (Female)"),
        ("నమస్కారం కిరా.", "te-IN-ShrutiNeural - te-IN (Female)"),
    ],
)
def test_synthesize_selects_voice_by_language(monkeypatch, fake_space, text, voice):
    client, client_factory = fake_space
    monkeypatch.setenv("HF_TOKEN", "test-token")

    audio = edge_tts_space.synthesize(text)

    client_factory.assert_called_once()
    assert client_factory.call_args.kwargs["headers"] == {
        "X-HF-Authorization": "Bearer test-token",
    }
    join_url, payload = client.posts[0]
    assert join_url.endswith("/gradio_api/queue/join")
    assert payload["data"] == [text, voice, 0, 0]
    assert payload["fn_index"] == 17
    assert audio.startswith(b"\xff\xf3")
    assert edge_tts_space.duration_seconds(audio) > 0


def test_synthesize_requires_huggingface_token(monkeypatch, fake_space):
    _, client_factory = fake_space
    monkeypatch.delenv("HF_TOKEN", raising=False)

    with pytest.raises(edge_tts_space.EdgeTTSConfigurationError, match="HF_TOKEN"):
        edge_tts_space.synthesize("Hello Kira.")
    client_factory.assert_not_called()


def test_synthesize_surfaces_space_generation_warning(monkeypatch, fake_space):
    client, _ = fake_space
    monkeypatch.setenv("HF_TOKEN", "test-token")
    client.event = {
        "msg": "process_completed",
        "success": True,
        "output": {
            "data": [
                None,
                {
                    "__type__": "update",
                    "value": "Speech generation failed. Please try again shortly.",
                },
            ]
        },
    }

    with pytest.raises(
        edge_tts_space.EdgeTTSUnavailable,
        match="Speech generation failed. Please try again shortly.",
    ):
        edge_tts_space.synthesize("నమస్కారం.")
