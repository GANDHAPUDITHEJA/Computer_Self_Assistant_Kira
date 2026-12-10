"""Loopback-only FastAPI bridge for the existing voice assistant."""

import asyncio
import json
import os
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import assistant_fast
from commands import replies_spoken_by_default
from tools import configure_runtime, shutdown_browser

HOST = "127.0.0.1"
PORT = 8000

app = FastAPI(title="Local Voice Assistant")
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
speech_until = 0.0
speech_enabled = replies_spoken_by_default()


@app.middleware("http")
async def local_only(request: Request, call_next):
    """Reject requests whose Host/Origin is not this machine (blocks web pages
    and DNS-rebinding tricks from driving the assistant)."""
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
    if host not in ALLOWED_HOSTS:
        return JSONResponse({"detail": "Forbidden host"}, status_code=403)
    origin = request.headers.get("origin")
    if origin and urllib.parse.urlparse(origin).hostname not in ALLOWED_HOSTS:
        return JSONResponse({"detail": "Forbidden origin"}, status_code=403)
    return await call_next(request)
subscribers: set[asyncio.Queue] = set()
subscribers_lock = threading.Lock()
voice_cancel = threading.Event()
confirmation: dict[str, Any] | None = None
confirmation_event = threading.Event()
confirmation_result = False
voice_listening = threading.Event()
voice_thread_lock = threading.Lock()
voice_thread_running = False


def publish(event: str, data: dict[str, Any]) -> None:
    payload = json.dumps(
        {"id": str(uuid.uuid4()), "event": event, "data": data},
        ensure_ascii=False,
    )
    with subscribers_lock:
        queues = list(subscribers)
    for queue in queues:
        try:
            queue.put_nowait(payload)
        except asyncio.QueueFull:
            pass


def ui_speak(text: str) -> None:
    """Ask the browser to speak and keep the microphone from hearing Kira."""
    global speech_until
    if speech_enabled:
        speech_until = time.time() + min(12.0, 0.6 + 0.08 * len(text))
        publish("speech.say", {"text": text})
    publish("state.changed", {"state": "speaking", "detail": "Speaking"})
    publish("state.changed", {"state": "ready", "detail": "Ready"})


def ui_confirm(question: str) -> bool:
    global confirmation, confirmation_result
    confirmation_result = False
    confirmation_event.clear()
    confirmation = {"id": str(uuid.uuid4()), "question": question}
    publish("confirmation.requested", {"id": confirmation["id"], "question": question})
    ui_speak(question)
    confirmation_event.wait(timeout=60)
    result = confirmation_result
    confirmation = None
    return result


configure_runtime(
    ui_speak,
    assistant_fast.transcribe,
    assistant_fast.record_until_silence,
    False,
    ui_confirm,
)


class ChatRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class ConfirmRequest(BaseModel):
    approved: bool
    id: str | None = None


class SpeechRequest(BaseModel):
    enabled: bool


class SpeechSynthesisRequest(BaseModel):
    text: str = Field(min_length=1, max_length=5000)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)


class OpenSearchResultRequest(BaseModel):
    index: int = Field(ge=1, le=10)


@app.get("/api/health")
def health() -> dict[str, Any]:
    providers = assistant_fast._configured_provider_names()
    return {
        "status": "ok",
        "bind": HOST,
        "providers": providers,
        "voice": True,
    }


@app.get("/api/voice/status")
def voice_status() -> dict[str, Any]:
    try:
        import sounddevice as sd

        devices = sd.query_devices()
        default_input = sd.default.device[0]
        input_available = default_input is not None and default_input >= 0
        return {
            "available": input_available,
            "defaultInput": None if default_input is None else str(default_input),
            "devices": len(devices),
        }
    except Exception as error:
        return {"available": False, "error": str(error)}


@app.get("/api/history")
def history() -> dict[str, Any]:
    turns = [
        {
            "id": str(index),
            "role": "user" if item["role"] == "user" else "assistant",
            "text": item["content"],
            "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        for index, item in enumerate(assistant_fast.history[-100:])
    ]
    return {"turns": turns}


@app.post("/api/search")
def search(request: SearchRequest) -> dict[str, Any]:
    import tools

    reply = tools.search_files(request.query)
    folder = tools.get_active_folder()
    publish("folder.changed", folder)
    saved_results_file = tools._search_results_file
    results: list[dict[str, Any]] = []
    if saved_results_file.exists():
        try:
            paths = json.loads(saved_results_file.read_text(encoding="utf-8"))
            for index, value in enumerate(paths, start=1):
                path = Path(value)
                results.append({
                    "index": index,
                    "name": path.name,
                    "kind": "folder" if path.is_dir() else "file",
                    "path": str(path),
                })
        except Exception:
            results = []
    return {
        "query": request.query.strip(),
        "reply": reply,
        "results": results,
        "scope": folder,
    }


@app.get("/api/folder/status")
def folder_status() -> dict[str, Any]:
    import tools

    return tools.get_active_folder()


@app.post("/api/search/open")
def open_search_result(request: OpenSearchResultRequest) -> dict[str, Any]:
    import tools

    saved_results_file = tools._search_results_file
    if not saved_results_file.exists():
        raise HTTPException(status_code=404, detail="No saved search results")
    try:
        paths = json.loads(saved_results_file.read_text(encoding="utf-8"))
    except Exception:
        raise HTTPException(status_code=500, detail="Could not read search results")
    if request.index > len(paths):
        raise HTTPException(status_code=404, detail="Search result not found")
    target = Path(paths[request.index - 1])
    reply = tools.open_folder(str(target)) if target.is_dir() else tools.open_file(str(target))
    try:
        saved_results_file.unlink(missing_ok=True)
    except Exception:
        pass
    publish("response.final", {"text": reply})
    return {"opened": reply, "path": str(target), "name": target.name}


@app.post("/api/chat")
def chat(request: ChatRequest) -> dict[str, Any]:
    text = request.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Text is required")
    import re
    from pathlib import Path
    import tools

    numbered_open = re.match(
        r"^(?:please\s+)?open\s+(?:the\s+)?"
        r"(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d+)"
        r"(?:\s+(?:file|folder|item|result))?[.!?]*$",
        text,
        re.IGNORECASE,
    )
    if numbered_open:
        import tools
        position = numbered_open.group(1).lower()
        reply = tools.open_visible_search_result(position)
        publish("transcript.final", {"text": text})
        publish("response.final", {"text": reply})
        publish("state.changed", {"state": "ready", "detail": "Ready"})
        return {"text": reply}
    wake = assistant_fast._extract_wake_command(text)
    if wake is not None:
        text = wake
    publish("transcript.final", {"text": text})
    publish("state.changed", {"state": "thinking", "detail": "Thinking"})

    def event(type_name: str, data: dict[str, Any]) -> None:
        publish(type_name, data)
        if type_name == "tool.started":
            publish("state.changed", {"state": "acting", "detail": data["name"]})

    try:
        reply = assistant_fast.assistant_turn(
            text,
            speak_callback=ui_speak,
            event_callback=event,
        )
    except Exception as error:
        # Show a clear message instead of a bare "Internal Server Error". The raw error is
        # only printed to the console because provider errors can contain key fragments.
        print(f"[chat error] {type(error).__name__}: {error}")
        message = "Sorry, I couldn't reach any AI provider. Check the API keys in your .env file."
        publish("response.final", {"text": message})
        publish("state.changed", {"state": "error", "detail": "AI provider unavailable"})
        raise HTTPException(status_code=503, detail=message) from error
    import tools
    publish("folder.changed", tools.get_active_folder())
    publish("response.final", {"text": reply})
    publish("state.changed", {"state": "ready", "detail": "Ready"})
    return {"text": reply}


@app.post("/api/voice/start")
def voice_start() -> dict[str, Any]:
    global voice_thread_running
    if voice_listening.is_set():
        return {"started": True, "continuous": True}
    with voice_thread_lock:
        if voice_thread_running:
            return {"started": True, "continuous": True}
        voice_thread_running = True
    voice_cancel.clear()
    voice_listening.set()
    publish("state.changed", {"state": "listening", "detail": "Listening"})

    def listen() -> None:
        global voice_thread_running
        try:
            while not voice_cancel.is_set():
                while time.time() < speech_until and not voice_cancel.is_set():
                    time.sleep(0.1)  # wait until the assistant has finished speaking
                try:
                    audio = assistant_fast.record_until_silence(
                        max_seconds=12,
                        minimum_seconds=0.5,
                    )
                except Exception as error:
                    raise RuntimeError(f"Microphone capture failed: {error}") from error
                if voice_cancel.is_set():
                    break
                publish("state.changed", {"state": "thinking", "detail": "Transcribing"})
                try:
                    text = assistant_fast.transcribe(audio)
                except Exception as error:
                    raise RuntimeError(f"Voice transcription failed: {error}") from error
                if not text:
                    publish("state.changed", {"state": "listening", "detail": "Listening"})
                    continue
                normalized = text.strip().lower().strip(".!? ")
                if normalized in {
                    "stop listening",
                    "cancel listening",
                    "exit listening",
                    "go to sleep",
                    "goodbye",
                    "bye",
                }:
                    publish("state.changed", {"state": "ready", "detail": "Ready"})
                    break
                publish("transcript.final", {"text": text})
                wake = assistant_fast._extract_wake_command(text)
                if wake is not None:
                    text = wake
                if not text:
                    continue
                chat(ChatRequest(text=text))
                publish("state.changed", {"state": "listening", "detail": "Listening"})
        except Exception as error:
            publish("state.changed", {"state": "error", "detail": str(error)[:200]})
        finally:
            voice_cancel.set()
            voice_listening.clear()
            with voice_thread_lock:
                voice_thread_running = False
            publish("state.changed", {"state": "ready", "detail": "Ready"})

    threading.Thread(target=listen, daemon=True).start()
    return {"started": True, "continuous": True}


@app.post("/api/voice/cancel")
def voice_cancel_endpoint() -> dict[str, Any]:
    voice_cancel.set()
    voice_listening.clear()
    publish("state.changed", {"state": "ready", "detail": "Ready"})
    return {"cancelled": True}


@app.post("/api/confirm")
def confirm(request: ConfirmRequest) -> dict[str, Any]:
    global confirmation, confirmation_result
    if confirmation is None:
        raise HTTPException(status_code=404, detail="No pending confirmation")
    if request.id is not None and request.id != confirmation.get("id"):
        raise HTTPException(status_code=409, detail="This confirmation has expired")
    confirmation_result = request.approved
    confirmation_event.set()
    return {"approved": request.approved}


@app.get("/api/speech")
def speech_status() -> dict[str, bool]:
    return {"enabled": speech_enabled}


@app.post("/api/speech")
def set_speech(request: SpeechRequest) -> dict[str, bool]:
    """Turn spoken replies on or off from the page's speaker button."""
    global speech_enabled
    speech_enabled = request.enabled
    return {"enabled": speech_enabled}


@app.post("/api/speech/synthesize")
def speech_synthesize(request: SpeechSynthesisRequest) -> Response:
    global speech_until
    from edge_tts_space import duration_seconds, synthesize

    speech_until = time.time() + 120
    duration = min(12.0, 0.6 + 0.08 * len(request.text))
    try:
        audio = synthesize(request.text)
        duration = duration_seconds(audio)
        return Response(
            content=audio,
            media_type="audio/mpeg",
            headers={"Cache-Control": "no-store"},
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    finally:
        speech_until = time.time() + duration + 0.5


@app.get("/api/events")
async def events():
    queue: asyncio.Queue = asyncio.Queue(maxsize=500)
    with subscribers_lock:
        subscribers.add(queue)

    async def stream():
        try:
            yield ": connected\n\n"
            while True:
                payload = await queue.get()
                yield f"data: {payload}\n\n"
        finally:
            with subscribers_lock:
                subscribers.discard(queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


dist = Path(__file__).resolve().parent / "web" / "dist"
if dist.exists():
    app.mount("/", StaticFiles(directory=str(dist), html=True), name="frontend")


def run_server(host: str = HOST, port: int = PORT) -> None:
    # Loopback only, unless running inside the Docker image (KIRA_DOCKER=1), where the
    # server must listen on 0.0.0.0 *inside* the container. docker-compose then publishes
    # the port to 127.0.0.1 on the host only, and the Host/Origin check above still applies.
    allowed = {"127.0.0.1"}
    if os.environ.get("KIRA_DOCKER") == "1":
        allowed.add("0.0.0.0")
    if host not in allowed:
        raise RuntimeError("The assistant UI only permits loopback binding")
    print(f"Voice Assistant UI: http://127.0.0.1:{port}")
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        shutdown_browser()


if __name__ == "__main__":
    run_server()
