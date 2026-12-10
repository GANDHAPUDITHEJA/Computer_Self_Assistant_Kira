"""English and Telugu Edge-TTS synthesis through the Hugging Face Space."""

import json
import os
import re
import tempfile
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import httpx

SPACE_URL = "https://innoai-edge-tts-text-to-speech.hf.space"
VOICE_LABELS = {
    "en": "en-IN-NeerjaNeural - en-IN (Female)",
    "te": "te-IN-ShrutiNeural - te-IN (Female)",
}
_space_api: "SpaceApi | None" = None
_space_token: str | None = None
_space_lock = threading.Lock()
_prediction_lock = threading.Lock()


class EdgeTTSUnavailable(RuntimeError):
    pass


class EdgeTTSConfigurationError(EdgeTTSUnavailable):
    pass


class EdgeTTSPlaybackError(EdgeTTSUnavailable):
    pass


@dataclass(frozen=True)
class SpaceApi:
    client: httpx.Client
    fn_index: int
    input_ids: tuple[int, ...]
    value_ids: dict[str, int]


def _voice_choice_values(choices: list[Any]) -> set[Any]:
    values = set()
    for choice in choices:
        if isinstance(choice, (list, tuple)) and choice:
            values.add(choice[1] if len(choice) > 1 else choice[0])
        else:
            values.add(choice)
    return values


def _find_tts_api(
    config: dict[str, Any],
) -> tuple[int, tuple[int, ...], dict[str, int]] | None:
    value_ids: dict[str, int] = {}
    voice_choices: set[Any] = set()
    for component in config.get("components", []):
        props = component.get("props") or {}
        label = props.get("label")
        if label in {
            "Input Text",
            "Select Voice",
            "Speech Rate Adjustment (%)",
            "Pitch Adjustment (Hz)",
        }:
            value_ids[label] = component["id"]
        if label == "Select Voice":
            voice_choices = _voice_choice_values(props.get("choices") or [])

    if len(value_ids) != 4 or not set(VOICE_LABELS.values()).issubset(voice_choices):
        return None

    for index, dependency in enumerate(config.get("dependencies", [])):
        if (
            (dependency.get("api_name") or "").lstrip("/") != "tts_interface"
            or not dependency.get("backend_fn")
        ):
            continue
        input_ids = dependency.get("inputs", [])
        if all(component_id in value_ids.values() for component_id in input_ids):
            return dependency.get("id", index), tuple(input_ids), value_ids
    return None


def _get_space_api() -> SpaceApi:
    global _space_api, _space_token
    token = os.getenv("HF_TOKEN")
    if not token:
        raise EdgeTTSConfigurationError(
            "Set HF_TOKEN in .env to use the Edge-TTS voices."
        )
    with _space_lock:
        if _space_api is not None and token == _space_token:
            return _space_api

        client = httpx.Client(
            headers={"X-HF-Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(180, connect=15),
        )
        try:
            response = client.get(f"{SPACE_URL}/config")
            response.raise_for_status()
            config = response.json()
        except httpx.HTTPError as exc:
            client.close()
            raise EdgeTTSUnavailable(
                "Could not connect to the Edge-TTS Hugging Face Space."
            ) from exc
        except ValueError as exc:
            client.close()
            raise EdgeTTSUnavailable(
                "The Edge-TTS Space returned an invalid configuration."
            ) from exc

        endpoint = _find_tts_api(config)
        if endpoint is None:
            client.close()
            raise EdgeTTSUnavailable(
                "The Edge-TTS Space no longer exposes the expected voices."
            )
        if _space_api is not None:
            _space_api.client.close()
        fn_index, input_ids, value_ids = endpoint
        _space_api = SpaceApi(client, fn_index, input_ids, value_ids)
        _space_token = token
        return _space_api


def _failure_reason(event: dict[str, Any]) -> str:
    output = event.get("output")
    output = output if isinstance(output, dict) else {}
    details = [
        detail.strip()
        for detail in (
            event.get("title"),
            output.get("error") or event.get("error"),
        )
        if isinstance(detail, str) and detail.strip()
    ]
    data = output.get("data")
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                detail = item.get("value")
                if isinstance(detail, str) and detail.strip():
                    details.append(detail.strip())
    reason = ": ".join(dict.fromkeys(details))
    return reason[:500] or "The Edge-TTS Space could not generate speech."


def _download_audio(client: httpx.Client, audio: Any) -> bytes:
    if not isinstance(audio, dict):
        raise EdgeTTSUnavailable("The Edge-TTS Space returned no audio file.")
    url = audio.get("url")
    path = audio.get("path")
    if url:
        if url.startswith("file="):
            url = f"/gradio_api/{url}"
        audio_url = urljoin(f"{SPACE_URL}/", url)
    elif path:
        audio_url = f"{SPACE_URL}/gradio_api/file={quote(str(path), safe='/')}"
    else:
        raise EdgeTTSUnavailable("The Edge-TTS Space returned no audio file.")

    parsed_url = urlparse(audio_url)
    if parsed_url.scheme != "https" or parsed_url.netloc != urlparse(SPACE_URL).netloc:
        raise EdgeTTSUnavailable("The Edge-TTS Space returned an untrusted audio URL.")
    try:
        response = client.get(audio_url)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise EdgeTTSUnavailable("Could not download audio from the Edge-TTS Space.") from exc
    content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
    if content_type and not content_type.startswith("audio/"):
        raise EdgeTTSUnavailable(
            "The Edge-TTS Space returned an invalid audio response."
        )
    if not response.content:
        raise EdgeTTSUnavailable("The Edge-TTS Space returned an empty audio file.")
    return response.content


def _generate_audio(api: SpaceApi, text: str, voice: str) -> bytes:
    values = {
        api.value_ids["Input Text"]: text,
        api.value_ids["Select Voice"]: voice,
        api.value_ids["Speech Rate Adjustment (%)"]: 0,
        api.value_ids["Pitch Adjustment (Hz)"]: 0,
    }
    session_hash = uuid.uuid4().hex
    try:
        response = api.client.post(
            f"{SPACE_URL}/gradio_api/queue/join",
            json={
                "data": [values[component_id] for component_id in api.input_ids],
                "fn_index": api.fn_index,
                "session_hash": session_hash,
            },
        )
        response.raise_for_status()
        with api.client.stream(
            "GET",
            f"{SPACE_URL}/gradio_api/queue/data",
            params={"session_hash": session_hash},
        ) as stream:
            stream.raise_for_status()
            for line in stream.iter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                event = json.loads(payload)
                message = event.get("msg")
                if message == "process_completed":
                    output = event.get("output")
                    output = output if isinstance(output, dict) else {}
                    data = output.get("data")
                    if event.get("success") is False or not data or not data[0]:
                        raise EdgeTTSUnavailable(_failure_reason(event))
                    return _download_audio(api.client, data[0])
                if message in {"error", "unexpected_error"}:
                    raise EdgeTTSUnavailable(_failure_reason(event))
    except httpx.HTTPError as exc:
        raise EdgeTTSUnavailable(
            "The Edge-TTS Space request failed. Check your connection and Space status."
        ) from exc
    except ValueError as exc:
        raise EdgeTTSUnavailable("The Edge-TTS Space returned an invalid response.") from exc
    raise EdgeTTSUnavailable(
        "The Edge-TTS Space closed the request without returning audio."
    )


def synthesize(text: str) -> bytes:
    text = re.sub(r"https?://\S+", "", text).strip()
    if not text:
        raise ValueError("There is no text to speak.")
    language = "te" if re.search(r"[\u0C00-\u0C7F]", text) else "en"
    api = _get_space_api()
    with _prediction_lock:
        return _generate_audio(api, text, VOICE_LABELS[language])


def duration_seconds(audio: bytes) -> float:
    return max(0.5, len(audio) / 6000)


def play(text: str) -> None:
    audio = synthesize(text)
    try:
        from playsound3 import playsound
    except ImportError as exc:
        raise EdgeTTSPlaybackError(
            "Install playsound3 to play Edge-TTS audio in the terminal."
        ) from exc

    audio_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as audio_file:
            audio_file.write(audio)
            audio_path = Path(audio_file.name)
        try:
            playsound(str(audio_path), block=True)
        except (OSError, RuntimeError) as exc:
            raise EdgeTTSPlaybackError(
                "Could not play Edge-TTS audio through the system audio device."
            ) from exc
    finally:
        if audio_path is not None:
            try:
                audio_path.unlink()
            except FileNotFoundError:
                pass
