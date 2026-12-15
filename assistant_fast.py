"""
Fast free voice assistant - cloud LLM version.

Run text mode:  python assistant_fast.py
Run voice mode: python assistant_fast.py --voice
"""

import argparse
import base64
import datetime
import io
import json
import os
import re
import threading
import time
import wave
from pathlib import Path
from typing import Any

import pyttsx3
from dotenv import load_dotenv
from openai import OpenAI

# Load .env BEFORE importing tools: tools.py reads CHROME_PROFILE_DIR at import time.
load_dotenv()

from commands import normalize_command, replies_spoken_by_default, wants_local_search  # noqa: E402
from tools import TOOLS, capture_screen_image, configure_runtime, run_tool, shutdown_browser  # noqa: E402

# ---------------- configuration ----------------
Provider = dict[str, str | None]


def _load_provider_config() -> tuple[list[str], dict[str, Provider]]:
    provider_order = [
        name.strip()
        for name in os.getenv(
            "PROVIDER_ORDER", "groq,gemini,openrouter,ollama"
        ).split(",")
        if name.strip()
    ]
    providers = {
        "groq": {
            "base_url": "https://api.groq.com/openai/v1",
            "key": os.getenv("GROQ_API_KEY"),
            "model": os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
            "screen_model": os.getenv("GROQ_SCREEN_MODEL"),
        },
        "gemini": {
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "key": os.getenv("GEMINI_API_KEY"),
            "model": os.getenv("GEMINI_MODEL"),
            "screen_model": os.getenv("GEMINI_SCREEN_MODEL"),
        },
        "openrouter": {
            "base_url": "https://openrouter.ai/api/v1",
            "key": os.getenv("OPENROUTER_API_KEY"),
            "model": os.getenv("OPENROUTER_MODEL", "openrouter/free"),
        },
        "ollama": {
            "base_url": "http://localhost:11434/v1",
            "key": "ollama",
            "model": os.getenv("OLLAMA_MODEL", "qwen2.5:7b"),
            "vision_model": os.getenv("OLLAMA_VISION_MODEL"),
            "timeout": os.getenv("OLLAMA_TIMEOUT", "180"),
        },
        "custom": {
            "base_url": os.getenv("CUSTOM_BASE_URL"),
            "key": os.getenv("CUSTOM_API_KEY"),
            "model": os.getenv("CUSTOM_MODEL"),
            "screen_model": os.getenv("CUSTOM_SCREEN_MODEL"),
        },
    }
    return provider_order, providers


PROVIDER_ORDER, PROVIDERS = _load_provider_config()
STT_MODE = os.getenv("STT", "local")
GROQ_STT_MODEL = os.getenv("GROQ_STT_MODEL", "whisper-large-v3-turbo")
# "te" = Telugu, "en" = English only, "" = let Whisper auto-detect.
STT_LANGUAGE = os.getenv("STT_LANGUAGE", "")
# Helps preserve app names and common Telugu command words in transcripts.
STT_PROMPT = os.getenv(
    "STT_PROMPT",
    "Kira, play, search, open, close, YouTube, Google, Gmail, WhatsApp, Chrome, Notepad, email, "
    "చెయ్యి, ఓపెన్, ప్లే, సెర్చ్.",
)
LOCAL_WHISPER_SIZE = os.getenv("LOCAL_WHISPER_SIZE", "small")
KEYRING_SERVICE = "voice_assistant"
VOICE_MODE = False


def _env_enabled(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def fast_ack_enabled() -> bool:
    return _env_enabled("KIRA_FAST_ACK", default=True)


# ---------------- output ----------------
_FEMALE_VOICE_HINTS = (
    "female", "zira", "aria", "jenny", "samantha", "susan", "heera", "shruti",
    "swara", "lekha", "vani", "neelam", "hazel", "eva", "siri", "ava", "kendra",
    "laura", "tessa", "karen", "moira", "sonia", "priya",
)
_NATURAL_VOICE_HINTS = ("neural", "natural", "online", "premium")


def _select_female_tts_voice(engine: Any) -> bool:
    get_property = getattr(engine, "getProperty", None)
    if get_property is None:
        return False
    voices = get_property("voices") or []
    candidates = []
    for voice in voices:
        voice_id = getattr(voice, "id", None)
        if not voice_id:
            continue
        label = f"{getattr(voice, 'name', '')} {voice_id}".casefold()
        if any(hint in label for hint in _FEMALE_VOICE_HINTS):
            natural_score = sum(hint in label for hint in _NATURAL_VOICE_HINTS)
            candidates.append((natural_score, voice_id))
    if not candidates:
        return False
    _, voice_id = max(candidates)
    engine.setProperty("voice", voice_id)
    return True


_tts = pyttsx3.init()
_tts.setProperty("rate", 165)
_select_female_tts_voice(_tts)


def speak(text: str) -> None:
    print(f"Assistant: {text}")
    if not replies_spoken_by_default():
        return
    _tts.say(text)
    _tts.runAndWait()


# ---------------- brain ----------------
SYSTEM = (
    "You are a voice assistant running on the user's laptop. "
    "The user may speak English, Telugu, or a mix of both (Tenglish), and speech "
    "recognition may make mistakes. Use context to understand natural phrasing "
    "and likely transcription errors. Be warm, clear, and conversational, keeping "
    "spoken replies concise and in the user's language. If a request is genuinely "
    "ambiguous, ask one brief question before acting. "
    "Use the tools whenever the user asks you to do something on the computer. "
    "Interpret each complete user message and relevant conversation context "
    "before taking action; never decide from a prefix, fragment, or isolated "
    "keyword. Select tools only when their described action matches the full "
    "intent. For multi-step tasks, use each tool's result to decide the next "
    "step. If required information is missing or the request is ambiguous, ask "
    "a brief question before acting. "
    "For a new email request, use compose_email. Write a complete, polite email "
    "from the full request, preserving the user's details without inventing facts. "
    "Gmail Compose searches recipient names in Gmail; ask for an email address if "
    "Gmail cannot find a unique contact. For revisions to the current Kira email, "
    "use edit_email_draft so it changes the existing open compose window; never "
    "open a new draft for edits. Never click Send: leave the draft open for the "
    "user to review and send. For explicitly requested attachments, pass the exact "
    "local path and ask if it is unclear. Never claim an email was sent. "
    "Only claim to see the screen when a live screen image is included. If the "
    "user asks for visual screen understanding without an image, explain that "
    "local screen context must be enabled instead of guessing. "
    "If a live screen image is included, use it as evidence about the visible UI "
    "but do not infer hidden or unreadable details. For attaching a file to an "
    "already-open email, search for it and use attach_file_to_email_draft; never "
    "open the file or create another draft just to attach it. Never invent tool results. "
    "When the user asks to click a visible control, use click_screen with coordinates "
    "from the latest screenshot, not guessed coordinates. Click only the requested "
    "target; never click Gmail's Send button. Take one screen action at a time and "
    "inspect the updated screenshot before deciding what to do next. "
    "Never ask for, say, or repeat any password."
)
history: list[dict[str, str]] = []
_clients: dict[str, OpenAI] = {}


def _client(name: str, config: Provider) -> OpenAI:
    if name not in _clients:
        _clients[name] = OpenAI(
            base_url=config["base_url"],
            api_key=config["key"],
            timeout=float(config.get("timeout", "20")),
            max_retries=0,
        )
    return _clients[name]


def chat(
    messages: list[dict[str, Any]],
    local_vision: bool = False,
    local_only: bool = False,
    include_tools: bool = True,
    provider_override: str | None = None,
):
    last_error = None
    if provider_override:
        provider_order = [provider_override]
    else:
        provider_order = ["ollama"] if local_vision or local_only else PROVIDER_ORDER
    for provider_index, name in enumerate(provider_order):
        config = PROVIDERS.get(name)
        model = (
            config.get("vision_model")
            if config and local_vision
            else config.get("screen_model")
            if config and provider_override
            else config.get("model")
            if config
            else None
        )
        if (
            not config
            or not config["key"]
            or not config["base_url"]
            or not model
        ):
            continue
        try:
            request = {
                "model": model,
                "messages": messages,
                "temperature": 0,
            }
            if include_tools:
                request["tools"] = TOOLS
                request["tool_choice"] = "auto"
            if local_vision:
                request["max_tokens"] = 512
            response = _client(name, config).chat.completions.create(**request)
            return response.choices[0].message, name
        except Exception as error:
            status = (
                "trying next provider..."
                if provider_index + 1 < len(provider_order)
                else "no fallback configured."
            )
            print(f"[{name} failed: {str(error)[:120]}] {status}")
            last_error = error
    raise last_error or RuntimeError(
        "No provider configured. Add a key to .env (see .env.example)."
    )


def _run_direct_tool(name: str, arguments: dict, event_callback=None) -> str:
    if event_callback:
        event_callback("tool.started", {"name": name})
    result = run_tool(name, arguments)
    if event_callback:
        event_callback("tool.completed", {"name": name, "result": result})
    return result


def _deliver_reply(reply: str, speak_callback=None) -> None:
    if speak_callback:
        speak_callback(reply)
    else:
        speak(reply)


def _screen_image_content(
    text: str,
    screen_capture: tuple[bytes, int, int, int, int],
) -> list[dict[str, Any]]:
    image, screen_width, screen_height, image_width, image_height = screen_capture
    coordinate_hint = (
        f"{text}\nThe attached screenshot is {image_width}x{image_height} pixels; "
        f"the physical display is {screen_width}x{screen_height}. For click_screen, "
        "give x/y in screenshot-image pixels."
    )
    encoded = base64.b64encode(image).decode("ascii")
    return [
        {"type": "text", "text": coordinate_hint},
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{encoded}"},
        },
    ]


def _observe_screen(request: str) -> str:
    screen_capture = capture_screen_image()
    message, _ = chat(
        [
            {
                "role": "system",
                "content": (
                    "Describe only visible facts from the screenshot relevant to "
                    "the user's request. If a click is requested, identify the "
                    "target's center coordinates in screenshot-image pixels. "
                    "Do not perform actions or invent obscured text."
                ),
            },
            {
                "role": "user",
                "content": _screen_image_content(request, screen_capture),
            },
        ],
        local_vision=True,
        include_tools=False,
    )
    observation = (message.content or "").strip()
    if not observation:
        raise RuntimeError("The local vision model returned no screen description.")
    return observation


def _generate_written_content(request: str) -> str:
    messages = [
        {
            "role": "system",
            "content": (
                "Generate the exact requested text for the user. "
                "Do not add explanations, greetings, or notes outside the document. "
                "For code, output code only. For a letter or email, output a complete ready-to-use document."
            ),
        },
        {"role": "user", "content": request},
    ]
    message, _ = chat(messages)
    return (message.content or "").strip()


def _is_email_composition_request(text: str) -> bool:
    return bool(
        re.search(r"\b(?:e-?mail)\b", text, re.IGNORECASE)
        and re.match(
            r"^(?:please\s+)?(?:write|create|draft|generate|compose|send|e-?mail)\b",
            text,
            re.IGNORECASE,
        )
    )


def _assistant_turn_legacy(
    user_text: str,
    speak_callback=None,
    event_callback=None,
) -> str:
    started = time.time()
    text = user_text.strip()
    text = re.sub(r"^\s*plat\b", "play", text, count=1, flags=re.IGNORECASE)
    text = normalize_command(text)

    clear_text = re.match(
        r"^(?:please\s+)?(?:clear|delete)\s+(?:all\s+)?(?:the\s+)?"
        r"(?:text|content|everything)(?:\s+in\s+(?:the\s+)?notepad)?[.!?]*$",
        text,
        flags=re.IGNORECASE,
    )
    if clear_text:
        result = _run_direct_tool("clear_text", {}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct clear text, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    save_file = re.match(
        r"^(?:please\s+)?(?:save\s+(?:(?:the\s+)?(?:file|document)\s*)?"
        r"(?:as\s+|with\s+(?:the\s+)?name\s+|named\s+)|"
        r"save\s+)(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if save_file:
        filename = save_file.group(1).strip().rstrip(".!?")
        result = _run_direct_tool(
            "save_file",
            {"filename": filename},
            event_callback,
        )
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct save file, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    literal_write = re.match(
        r"^(?:please\s+)?(?:write|type)\s+text(?:\s+in\s+(?:the\s+)?notepad)?\s*:?\s*(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if literal_write:
        literal_text = literal_write.group(1).strip()
        open_result = _run_direct_tool("open_app", {"name": "notepad"}, event_callback)
        result = _run_direct_tool("type_text", {"text": literal_text}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct literal text, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    generated_write = re.match(
        r"^(?:please\s+)?(?:write|type|create|draft|generate)\s+(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    email_composition = _is_email_composition_request(text)
    if generated_write and not email_composition:
        request = generated_write.group(1).strip()
        needs_generation = bool(re.search(
            r"\b(?:program|code|hello world|java|python|c\+\+|c#|javascript|"
            r"letter|application|email|report|essay|poem|paragraph|"
            r"due to|fever|sick|leave|hr|human resources)\b",
            request,
            re.IGNORECASE,
        ))
        if needs_generation:
            open_result = _run_direct_tool("open_app", {"name": "notepad"}, event_callback)
            generated = _generate_written_content(request)
            if not generated:
                result = "I couldn't generate the requested text."
            else:
                result = _run_direct_tool(
                    "type_text",
                    {"text": generated},
                    event_callback,
                )
            history.extend([
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": result},
            ])
            print(f"[generated text, {time.time() - started:.1f}s]")
            _deliver_reply(result, speak_callback)
            return result

    type_text = re.match(
        r"^(?:please\s+)?(?:write|type)\s+(?:in\s+(?:the\s+)?notepad\s*)?(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if (
        type_text
        and not email_composition
        and not re.search(r"\b(?:whatsapp|message)\b", text, re.IGNORECASE)
    ):
        typed_text = type_text.group(1).strip()
        result = _run_direct_tool(
            "type_text",
            {"text": typed_text},
            event_callback,
        )
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct type text, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    whatsapp_send = re.match(
        r"^(?:please\s+)?(?:send|write)\s+(?:a\s+)?(?:whatsapp\s+)?message\s+"
        r"(?:to\s+)?(.+?)\s+(?:saying|that)\s+(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if whatsapp_send:
        contact = whatsapp_send.group(1).strip().rstrip(".")
        message = whatsapp_send.group(2).strip().rstrip(".")
        result = _run_direct_tool(
            "whatsapp_send_message",
            {"contact": contact, "message": message},
            event_callback,
        )
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct WhatsApp send, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    whatsapp_search = re.match(
        r"^(?:please\s+)?(?:open|search(?:\s+for)?|find)\s+(?:the\s+)?(?:whatsapp\s+)?"
        r"(?:chat\s+(?:with|for)\s+|contact\s+)(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if whatsapp_search:
        contact = whatsapp_search.group(1).strip().rstrip(".")
        result = _run_direct_tool(
            "whatsapp_search_contact",
            {"contact": contact},
            event_callback,
        )
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct WhatsApp search, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    direct_website = re.search(
        r"\b(?:whats\s*app(?:\s+web)?|web\s+whats\s*app)\b",
        text,
        flags=re.IGNORECASE,
    )
    if direct_website and re.search(r"\b(?:open|open\s+the|open\s+the\s+site|open\s+the\s+website|and\s+open)\b", text, re.IGNORECASE):
        result = _run_direct_tool("open_app", {"name": "whatsapp web"}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct website, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    website_request = re.match(
        r"^(?:please\s+)?(?:search\s+)?(?:for\s+)?"
        r"(whats\s*app(?:\s+web)?|web\s+whats\s*app|gmail|google|youtube|facebook|instagram|twitter|x)\b"
        r".*?\b(?:open(?:\s+(?:the|a))?\s+(?:site|website)|open\s+(?:it|that)|and\s+open)\b",
        text,
        flags=re.IGNORECASE,
    )
    if website_request:
        site_name = re.sub(r"\s+", " ", website_request.group(1).lower()).strip()
        if "whats" in site_name:
            app_name = "whatsapp web"
        else:
            app_name = site_name
        result = _run_direct_tool("open_app", {"name": app_name}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct website, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    latest_movie_request = re.search(
        r"(?:youtube|you tube).*(?:search|find|look).*(latest)\s+(hindi|tamil|telugu|malayalam|kannada|english|punjabi|bengali)\s+(?:movie|film)",
        text,
        flags=re.IGNORECASE,
    ) or re.search(
        r"(?:search|find|look).*(latest)\s+(hindi|tamil|telugu|malayalam|kannada|english|punjabi|bengali)\s+(?:movie|film)",
        text,
        flags=re.IGNORECASE,
    )
    if latest_movie_request:
        language = latest_movie_request.group(2)
        year = datetime.datetime.now().year
        query = f"latest {language} movie {year} full movie"
        result = _run_direct_tool("play_youtube", {"song": query}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct YouTube latest movie, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    youtube_full_movie = re.match(
        r"^(?:please\s+)?(?:search(?:\s+(?:for|about))?|find|look\s+for)?\s*"
        r"(?:the\s+)?latest\s+([a-z]+)\s+(?:movie|film)\s*(?:and\s+play(?:\s+(?:the\s+)?(?:movie|film|it)))?$",
        text,
        flags=re.IGNORECASE,
    )
    if youtube_full_movie:
        language = youtube_full_movie.group(1).strip()
        year = datetime.datetime.now().year
        query = f"latest {language} movie {year} full movie"
        result = _run_direct_tool("play_youtube", {"song": query}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct YouTube latest movie, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    direct_search = re.match(
        r"^(?:please\s+)?(?:google|look\s+up|search\s+(?:the\s+)?(?:web|internet))(?:\s+(?:for|about|what\s+is))?\s+(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if direct_search:
        query = direct_search.group(1).strip().strip(".!? ")
        if query:
            result = _run_direct_tool("web_search", {"query": query}, event_callback)
            history.append({"role": "user", "content": user_text})
            history.append({"role": "assistant", "content": result})
            print(f"[direct search, {time.time() - started:.1f}s]")
            _deliver_reply(result, speak_callback)
            return result

    local_file_search = re.match(
        r"^(?:please\s+)?(?:search|find)\s+(?:for\s+)?(?:the\s+)?"
        r"(?:file|folder|item)?\s*(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if local_file_search:
        query = local_file_search.group(1).strip().rstrip(".!? ")
        if query and wants_local_search(text) and not re.search(
            r"\b(?:on\s+(?:the\s+)?(?:web|internet)|google|youtube)\b",
            text,
            re.IGNORECASE,
        ):
            result = _run_direct_tool("search_in_explorer", {"query": query}, event_callback)
            history.append({"role": "user", "content": user_text})
            history.append({"role": "assistant", "content": result})
            print(f"[direct local file search, {time.time() - started:.1f}s]")
            _deliver_reply(result, speak_callback)
            return result

    explicit_youtube_search = re.match(
        r"^(?:please\s+)?search\s+(?:on\s+|in\s+)?(?:youtube|you\s*tube)\s*(?:for)?\s+(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if explicit_youtube_search:
        query = explicit_youtube_search.group(1).strip().strip(".!? ")
        if query:
            result = _run_direct_tool(
                "search_youtube",
                {"query": query},
                event_callback,
            )
            history.extend([
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": result},
            ])
            print(f"[direct YouTube search, {time.time() - started:.1f}s]")
            _deliver_reply(result, speak_callback)
            return result

    youtube_search_request = re.match(
        r"^(?:please\s+)?(?:open\s+(?:youtube|you\s*tube)\s+(?:and\s+)?"
        r"|search(?:\s+(?:for|about))?\s+)"
        r"(?:search\s+)?(.+?)(?:\s+(?:in|on)\s+(?:youtube|you\s*tube))?\s*$",
        text,
        flags=re.IGNORECASE,
    )
    if youtube_search_request and re.search(
        r"\byou(?:\s*)tube\b",
        text,
        flags=re.IGNORECASE,
    ):
        query = youtube_search_request.group(1).strip().strip(".!? ")
        query = re.sub(
            r"^(?:and\s+)?search(?:\s+(?:for|about))?\s+",
            "",
            query,
            flags=re.IGNORECASE,
        ).strip()
        if query:
            result = _run_direct_tool(
                "search_youtube",
                {"query": query},
                event_callback,
            )
            history.extend([
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": result},
            ])
            print(f"[direct YouTube search, {time.time() - started:.1f}s]")
            _deliver_reply(result, speak_callback)
            return result

    first_youtube_result = re.match(
        r"^(?:please\s+)?(?:open|play)\s+(?:the\s+)?(?:first|top)\s+"
        r"(?:video|result)(?:\b.*(?:youtube|you\s*tube|search).*)?$",
        text,
        flags=re.IGNORECASE,
    )
    if first_youtube_result:
        result = _run_direct_tool(
            "play_youtube",
            {"song": "__first_youtube_result__"},
            event_callback,
        )
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct YouTube first result, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    youtube_ordinal = re.match(
        r"^(?:please\s+)?(?:open|play)\s+(?:the\s+)?"
        r"(?:(\d+)(?:st|nd|rd|th)?|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)"
        r"\s+(?:video|result)(?:\s+(?:on\s+(?:youtube|you\s*tube)))?\s*$",
        text,
        flags=re.IGNORECASE,
    )
    if youtube_ordinal:
        words = {
            "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
            "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
        }
        ordinal_text = youtube_ordinal.group(1)
        if ordinal_text:
            position = int(ordinal_text)
        else:
            position = words.get(text.lower().split()[-3] if len(text.lower().split()) >= 3 else "", 0)
            if position == 0:
                for word, number in words.items():
                    if re.search(rf"\b{word}\b", text, re.IGNORECASE):
                        position = number
                        break
        if position > 0:
            result = _run_direct_tool(
                "play_youtube",
                {"song": f"__youtube_result__{position}__"},
                event_callback,
            )
            history.extend([
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": result},
            ])
            print(f"[direct YouTube ordinal result, {time.time() - started:.1f}s]")
            _deliver_reply(result, speak_callback)
            return result

    open_youtube_home = re.match(
        r"^(?:please\s+)?(?:open|go\s+to)\s+(?:the\s+)?(?:youtube|you\s*tube)\s*(?:home(?:page)?)?[.!?]*$",
        text,
        flags=re.IGNORECASE,
    )
    if open_youtube_home:
        result = _run_direct_tool("open_app", {"name": "youtube"}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct YouTube home, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    youtube_play = re.match(
        r"^(?:please\s+)?(?:play|plat|open)\s+(.+?)(?:\s+on\s+(?:youtube|you tube))?$",
        text,
        flags=re.IGNORECASE,
    )
    if (
        youtube_play
        and re.search(r"\byou(?:\s*)tube\b|^play\b", text, re.IGNORECASE)
        and not re.match(r"^(?:please\s+)?open\s+(?:the\s+)?you(?:\s*)tube$", text, re.IGNORECASE)
    ):
        song = youtube_play.group(1).strip()
        if song:
            result = _run_direct_tool("play_youtube", {"song": song}, event_callback)
            history.extend([
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": result},
            ])
            print(f"[direct YouTube, {time.time() - started:.1f}s]")
            _deliver_reply(result, speak_callback)
            return result

    search_match = re.match(
        r"^(?:please\s+)?(?:search|find|look\s+up)\s+(?:for\s+|about\s+)?(?:the\s+)?"
        r"(?:file|folder|item)?\s*(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if search_match and not re.search(r"\byou\s*tube\b", text, re.IGNORECASE):
        query = search_match.group(1).strip().rstrip(".!? ")
        if query:
            local = wants_local_search(text)
            result = _run_direct_tool(
                "search_in_explorer" if local else "web_search",
                {"query": query},
                event_callback,
            )
            history.extend([
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": result},
            ])
            print(f"[direct {'file' if local else 'web'} search, {time.time() - started:.1f}s]")
            _deliver_reply(result, speak_callback)
            return result

    scroll_match = re.match(
        r"^(?:please\s+)?(?:scroll\s+(?:to\s+)?|go\s+)?(down|up|top|bottom)"
        r"(?:\s+(?:of\s+)?(?:the\s+)?(?:youtube|youtube\s*page|page|results|window|screen))?\s*$",
        text,
        flags=re.IGNORECASE,
    )
    if scroll_match:
        direction = scroll_match.group(1).lower()
        youtube_scroll = bool(re.search(r"\b(?:youtube|youtube\s*page|results)\b", text, re.IGNORECASE))
        if youtube_scroll:
            action = "scroll_down" if direction == "down" else "scroll_up" if direction == "up" else direction
            result = _run_direct_tool("youtube_control", {"action": action}, event_callback)
        else:
            result = _run_direct_tool("scroll_page", {"action": direction}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct scroll, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    folder_navigation_match = re.match(
        r"^(?:please\s+)?(?:go\s+|come\s+)?(back|forward)(?:\s+(?:a\s+)?(?:folder|page|window))?[.!?]*$",
        text,
        flags=re.IGNORECASE,
    )
    if folder_navigation_match:
        direction = folder_navigation_match.group(1).lower()
        tool_name = "explorer_forward" if direction == "forward" else "explorer_back"
        result = _run_direct_tool(tool_name, {}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct Explorer navigation, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    open_numbered_item = re.match(
        r"^(?:please\s+)?open\s+(?:the\s+)?"
        r"(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d+(?:st|nd|rd|th)?)"
        r"(?:\s+(?:item|file|folder|directory))?"
        r"(?:\s+(?:from\s+top|at\s+top))?\s*$",
        text,
        flags=re.IGNORECASE,
    )
    if open_numbered_item:
        position = re.sub(r"(st|nd|rd|th)$", "", open_numbered_item.group(1).lower())
        kind_match = re.search(r"\b(file|folder|directory)\b", text, re.IGNORECASE)
        kind = kind_match.group(1).lower() if kind_match else "any"
        if kind == "directory":
            kind = "folder"
        result = _run_direct_tool(
            "open_visible_search_result",
            {"position": position},
            event_callback,
        )
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct visible search result, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    youtube_seek_match = re.match(
        r"^(?:please\s+)?(?:(?:go|skip|fast)\s+)?"
        r"(?P<direction>forward|back|backward|rewind)"
        r"(?:\s+10\s*(?:seconds?|secs?))?"
        r"(?:\s+(?:by\s+)?(?P<count>\d+|once|twice|thrice|one|two|three|four|five|six|seven|eight|nine|ten)"
        r"\s*(?:times?|x)?)?"
        r"(?:\s+(?:in|on)\s+(?:the\s+)?(?:video|youtube))?$",
        text,
        flags=re.IGNORECASE,
    )
    if youtube_seek_match:
        direction = youtube_seek_match.group("direction").lower()
        action = "back" if direction in {"back", "backward", "rewind"} else "forward"
        count_text = youtube_seek_match.group("count")
        count_words = {
            "once": 1,
            "twice": 2,
            "thrice": 3,
            "one": 1,
            "two": 2,
            "three": 3,
            "four": 4,
            "five": 5,
            "six": 6,
            "seven": 7,
            "eight": 8,
            "nine": 9,
            "ten": 10,
        }
        count = (
            count_words.get(count_text.lower(), int(count_text) if count_text.isdigit() else 1)
            if count_text
            else 1
        )
        result = _run_direct_tool(
            "youtube_control",
            {"action": action, "count": count},
            event_callback,
        )
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct YouTube seek, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    youtube_control_match = re.match(
        r"^(?:please\s+)?(pause|stop|resume|play|mute|unmute|full\s*screen|fullscreen|forward|back|next|previous)(?:\s+(?:the\s+)?(?:video|youtube|song))?$",
        text,
        flags=re.IGNORECASE,
    )
    if youtube_control_match:
        action = youtube_control_match.group(1).lower().replace(" ", "")
        action = "fullscreen" if action in {"fullscreen", "fullscreeen"} else action
        action = "pause" if action == "stop" else action
        action = "play" if action == "resume" else action
        action = "back" if action == "previous" else action
        action = "forward" if action == "forward" else action
        if action in {"pause", "play", "mute", "unmute", "fullscreen", "forward", "back", "next"}:
            result = _run_direct_tool("youtube_control", {"action": action}, event_callback)
            history.extend([
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": result},
            ])
            print(f"[direct YouTube control, {time.time() - started:.1f}s]")
            _deliver_reply(result, speak_callback)
            return result

    brightness_match = re.match(
        r"^(?:please\s+)?(?:(?:turn\s+|set\s+)?(?:(?:the\s+)?(?:laptop|screen|display)\s+)?brightness\s+(?P<direction>up|down|higher|lower)"
        r"|(?P<verb>increase|raise|decrease|lower)\s+(?:(?:the\s+)?(?:laptop|screen|display)\s+)?brightness)"
        r"(?:\s+(?:by\s+)?(?P<count>\d+)(?:\s*(?:times?|steps?))?)?$",
        text,
        flags=re.IGNORECASE,
    )
    if brightness_match:
        direction = (
            brightness_match.group("direction")
            or brightness_match.group("verb")
        ).lower()
        action = "down" if direction in {"down", "lower", "decrease"} else "up"
        count = int(brightness_match.group("count") or 1)
        result = _run_direct_tool(
            "set_brightness",
            {"action": action, "count": count},
            event_callback,
        )
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct brightness, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    open_explicit_app_match = re.match(
        r"^(?:please\s+)?open\s+(?:the\s+)?app(?:lication)?\s+(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if open_explicit_app_match:
        app_name = open_explicit_app_match.group(1).strip().rstrip(".!?")
        result = _run_direct_tool("open_app", {"name": app_name}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct open app, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    open_app_match = re.match(
        r"^(?:please\s+)?open\s+(?:the\s+)?(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if open_app_match:
        app_name = open_app_match.group(1).strip().rstrip(".!?")
        is_folder = bool(re.search(r"\b(?:desktop|documents|downloads|pictures|music|videos)(?:\s+folder)?$", app_name, re.IGNORECASE))
        is_file = bool(re.search(r"\.(?:txt|pdf|docx?|xlsx?|pptx?|png|jpe?g|csv|zip|exe)$", app_name, re.IGNORECASE))
        if app_name and is_file:
            result = _run_direct_tool("open_file", {"name": app_name}, event_callback)
            history.extend([
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": result},
            ])
            print(f"[direct open file, {time.time() - started:.1f}s]")
            _deliver_reply(result, speak_callback)
            return result
        if app_name and not is_folder:
            folder_result = _run_direct_tool("open_folder", {"name": app_name}, event_callback)
            if re.match(r"^Opened\b", folder_result, re.IGNORECASE):
                history.extend([
                    {"role": "user", "content": user_text},
                    {"role": "assistant", "content": folder_result},
                ])
                print(f"[direct open active-folder item, {time.time() - started:.1f}s]")
                _deliver_reply(folder_result, speak_callback)
                return folder_result
            result = _run_direct_tool("open_app", {"name": app_name}, event_callback)
            history.extend([
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": result},
            ])
            print(f"[direct open app, {time.time() - started:.1f}s]")
            _deliver_reply(result, speak_callback)
            return result

    close_app_match = re.match(
        r"^(?:please\s+)?close\s+(?:the\s+)?(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if close_app_match:
        app_name = close_app_match.group(1).strip().rstrip(".!?")
        result = _run_direct_tool("close_app", {"name": app_name}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct close app, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    volume_match = re.match(
        r"^(?:please\s+)?(?:turn\s+)?(volume\s+(?:up|down)|mute|unmute)\b",
        text,
        flags=re.IGNORECASE,
    )
    if volume_match:
        volume_action = volume_match.group(1).lower()
        action = (
            "mute" if volume_action == "mute"
            else "unmute" if volume_action == "unmute"
            else "down" if "down" in volume_action
            else "up"
        )
        result = _run_direct_tool("set_volume", {"action": action}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct volume, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    open_folder_match = re.match(
        r"^(?:please\s+)?open\s+(?:my\s+)?(.+?)(?:\s+folder)?$",
        text,
        flags=re.IGNORECASE,
    )
    if open_folder_match:
        folder_name = open_folder_match.group(1).strip()
        if re.search(r"\.[a-z0-9]{1,10}$", folder_name, re.IGNORECASE):
            folder_name = ""
        if folder_name.lower() in {"desktop", "documents", "downloads", "pictures", "music", "videos"}:
            folder_name = folder_name.capitalize()
        if folder_name:
            result = _run_direct_tool("open_folder", {"name": folder_name}, event_callback)
            history.extend([
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": result},
            ])
            print(f"[direct folder, {time.time() - started:.1f}s]")
            _deliver_reply(result, speak_callback)
            return result

    open_file_match = re.match(
        r"^(?:please\s+)?(?:open|find)\s+(?:the\s+)?(?:file\s+)?(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    if open_file_match:
        file_name = open_file_match.group(1).strip().rstrip(".!?")
        if re.search(r"\.[a-z0-9]{1,10}$", file_name, re.IGNORECASE) or re.search(r"\bresume\b", file_name, re.IGNORECASE):
            result = _run_direct_tool("open_file", {"name": file_name}, event_callback)
            history.extend([
                {"role": "user", "content": user_text},
                {"role": "assistant", "content": result},
            ])
            print(f"[direct file, {time.time() - started:.1f}s]")
            _deliver_reply(result, speak_callback)
            return result

    power_match = re.match(
        r"^(?:please\s+)?(sleep|restart|shut\s*down)(?:\s+(?:the\s+)?(?:computer|laptop|pc))?$",
        text,
        flags=re.IGNORECASE,
    )
    if power_match:
        action = power_match.group(1).lower().replace(" ", "")
        action = "shutdown" if action == "shutdown" else action
        result = _run_direct_tool("power", {"action": action}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct power, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    if re.search(r"\b(?:what(?:'s|\s+is)\s+(?:the\s+)?time|tell\s+me\s+(?:the\s+)?time)\b", text, re.IGNORECASE):
        result = _run_direct_tool("get_time", {}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct time, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    if re.search(r"^(?:please\s+)?(?:take\s+(?:a\s+)?screenshot|capture\s+(?:the\s+)?screen)\b", text, re.IGNORECASE):
        result = _run_direct_tool("take_screenshot", {}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct screenshot, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    if re.search(r"^(?:please\s+)?lock(?:\s+the)?\s*(?:screen|computer)?$", text, re.IGNORECASE):
        result = _run_direct_tool("lock_screen", {}, event_callback)
        history.extend([
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": result},
        ])
        print(f"[direct lock, {time.time() - started:.1f}s]")
        _deliver_reply(result, speak_callback)
        return result

    history.append({"role": "user", "content": user_text})
    message, provider = chat([{"role": "system", "content": SYSTEM}] + history[-10:])
    if message.tool_calls:
        results = []
        for call in message.tool_calls:
            if event_callback:
                event_callback("tool.started", {"name": call.function.name})
            try:
                arguments = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                arguments = {}
            results.append(run_tool(call.function.name, arguments))
            if event_callback:
                event_callback(
                    "tool.completed",
                    {"name": call.function.name, "result": results[-1]},
                )
        reply = " ".join(results)
    else:
        reply = message.content or "Sorry, I didn't get that."
    history.append({"role": "assistant", "content": reply})
    print(f"[{provider}, {time.time() - started:.1f}s]")
    if speak_callback:
        speak_callback(reply)
    else:
        speak(reply)
    return reply


MAX_TOOL_ROUNDS = 5


def assistant_turn(
    user_text: str,
    speak_callback=None,
    event_callback=None,
) -> str:
    """Use the LLM to interpret the full request before invoking any tools."""
    started = time.time()
    text = user_text.strip()
    if not text:
        return "Please tell me what you would like me to do."

    if os.getenv("KIRA_LEGACY_DIRECT_ROUTER", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return _assistant_turn_legacy(text, speak_callback, event_callback)

    screen_context = _env_enabled("KIRA_SCREEN_CONTEXT")
    cloud_screen_context = _env_enabled("KIRA_CLOUD_SCREEN_CONTEXT")
    if cloud_screen_context and not screen_context:
        reply = (
            "Cloud screen sharing also requires KIRA_SCREEN_CONTEXT=true. "
            "Screenshots are sent only when both settings are enabled."
        )
        _deliver_reply(reply, speak_callback)
        return reply

    screen_provider = os.getenv("KIRA_SCREEN_CLOUD_PROVIDER", "groq").strip().lower()
    if cloud_screen_context:
        provider_config = PROVIDERS.get(screen_provider)
        if screen_provider not in {"groq", "gemini"}:
            reply = "KIRA_SCREEN_CLOUD_PROVIDER must be set to groq or gemini."
            _deliver_reply(reply, speak_callback)
            return reply
        if (
            not provider_config
            or not provider_config.get("key")
            or not provider_config.get("base_url")
            or not provider_config.get("screen_model")
        ):
            reply = (
                f"Cloud screen sharing is enabled for {screen_provider}, but its API key "
                f"or screen-capable tool-calling model is not configured."
            )
            _deliver_reply(reply, speak_callback)
            return reply
    elif screen_context and not PROVIDERS["ollama"].get("vision_model"):
        reply = (
            "Live screen vision is enabled but no local vision model is configured. "
            "Set OLLAMA_VISION_MODEL to an installed Ollama vision model."
        )
        _deliver_reply(reply, speak_callback)
        return reply

    history.append({"role": "user", "content": text})
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM},
        *history[-10:],
    ]
    if screen_context:
        try:
            if cloud_screen_context:
                screen_capture = capture_screen_image()
                messages[-1] = {
                    "role": "user",
                    "content": _screen_image_content(text, screen_capture),
                }
            else:
                screen_observation = _observe_screen(text)
        except Exception as error:
            reply = f"I couldn't capture the current screen: {error}"
            history.append({"role": "assistant", "content": reply})
            _deliver_reply(reply, speak_callback)
            return reply
        if not cloud_screen_context:
            messages.append(
                {
                    "role": "user",
                    "content": f"Local vision observation of the current screen: {screen_observation}",
                }
            )
    provider = "unknown"

    for round_index in range(MAX_TOOL_ROUNDS + 1):
        if cloud_screen_context:
            message, provider = chat(messages, provider_override=screen_provider)
        else:
            message, provider = chat(messages, local_only=screen_context)
        tool_calls = message.tool_calls or []
        if not tool_calls:
            reply = message.content or "Sorry, I didn't get that."
            history.append({"role": "assistant", "content": reply})
            print(f"[{provider}, {time.time() - started:.1f}s]")
            _deliver_reply(reply, speak_callback)
            return reply
        if screen_context and len(tool_calls) > 1:
            tool_calls = tool_calls[:1]

        if round_index == MAX_TOOL_ROUNDS:
            reply = (
                "I couldn't finish the request because it requires more than "
                f"{MAX_TOOL_ROUNDS} tool steps. Please break it into smaller tasks."
            )
            history.append({"role": "assistant", "content": reply})
            print(f"[tool limit, {time.time() - started:.1f}s]")
            _deliver_reply(reply, speak_callback)
            return reply

        assistant_tool_message = {
            "role": "assistant",
            "content": message.content,
            "tool_calls": [],
        }
        for call in tool_calls:
            assistant_tool_message["tool_calls"].append(
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.function.name,
                        "arguments": call.function.arguments or "{}",
                    },
                }
            )
        messages.append(assistant_tool_message)

        for call in tool_calls:
            if event_callback:
                event_callback("tool.started", {"name": call.function.name})
            try:
                arguments = json.loads(call.function.arguments or "{}")
                if not isinstance(arguments, dict):
                    raise ValueError("tool arguments must be a JSON object")
            except (json.JSONDecodeError, ValueError) as error:
                result = f"Tool arguments were invalid; the action was not run: {error}"
            else:
                result = run_tool(call.function.name, arguments)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": result,
                }
            )
            if event_callback:
                event_callback(
                    "tool.completed",
                    {"name": call.function.name, "result": result},
                )
            if screen_context and call.function.name in {
                "click_screen",
                "attach_file_to_email_draft",
                "compose_email",
                "edit_email_draft",
                "open_app",
                "open_file",
                "open_folder",
                "open_search_result",
                "press_keys",
                "type_text",
            }:
                if cloud_screen_context:
                    try:
                        updated_capture = capture_screen_image()
                        updated_observation = _screen_image_content(
                            f"User request: {text}\nCurrent screen after "
                            f"{call.function.name}: {result}",
                            updated_capture,
                        )
                    except Exception as error:
                        updated_observation = (
                            f"Could not inspect screen after action: {error}"
                        )
                else:
                    try:
                        updated_observation = _observe_screen(
                            f"User request: {text}\nCurrent screen after "
                            f"{call.function.name}: {result}"
                        )
                    except Exception as error:
                        updated_observation = (
                            f"Could not inspect screen after action: {error}"
                        )
                if cloud_screen_context:
                    messages.append(
                        {"role": "user", "content": updated_observation}
                    )
                else:
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "Updated local screen observation: "
                                f"{updated_observation}"
                            ),
                        }
                    )

    raise RuntimeError("Tool loop ended unexpectedly.")


# ---------------- speech-to-text ----------------
_whisper = None
_whisper_lock = threading.Lock()


def uses_local_stt() -> bool:
    return STT_MODE != "groq" or not os.getenv("GROQ_API_KEY")


def _local_whisper_model():
    global _whisper
    if _whisper is None:
        with _whisper_lock:
            if _whisper is None:
                from faster_whisper import WhisperModel

                _whisper = WhisperModel(
                    LOCAL_WHISPER_SIZE,
                    device="cpu",
                    compute_type="int8",
                )
    return _whisper


def warm_up_local_speech() -> None:
    try:
        _local_whisper_model()
    except Exception as error:
        print(f"[local STT warm-up failed: {str(error)[:160]}]")


def record_until_silence(
    max_seconds: float = 15,
    silence_seconds: float = 0.9,
    minimum_seconds: float = 5.0,
    rate: int = 16000,
):
    import numpy as np
    import sounddevice as sd

    chunk = int(rate * 0.1)
    frames, silent, started = [], 0, False
    with sd.InputStream(samplerate=rate, channels=1, dtype="float32") as stream:
        noise = np.mean([np.abs(stream.read(chunk)[0]).mean() for _ in range(3)])
        threshold = max(noise * 3, 0.01)
        print("Listening...")
        elapsed_seconds = 0.0
        for _ in range(int(max_seconds / 0.1)):
            data, _ = stream.read(chunk)
            frames.append(data.copy())
            elapsed_seconds += 0.1
            if np.abs(data).mean() > threshold:
                started, silent = True, 0
            elif started and elapsed_seconds >= minimum_seconds:
                silent += 1
                if silent >= silence_seconds / 0.1:
                    break
    return np.concatenate(frames).flatten()


def _to_wav_bytes(audio, rate: int = 16000) -> bytes:
    import numpy as np

    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(rate)
        wav_file.writeframes(pcm.tobytes())
    return buffer.getvalue()


def _transcribe_local(audio) -> str:
    whisper = _local_whisper_model()
    options = {"language": STT_LANGUAGE} if STT_LANGUAGE else {}
    if STT_PROMPT:
        options["initial_prompt"] = STT_PROMPT
    segments, _ = whisper.transcribe(audio, vad_filter=True, **options)
    return " ".join(segment.text for segment in segments).strip()


def transcribe(audio) -> str:
    started = time.perf_counter()
    key = os.getenv("GROQ_API_KEY")
    stt_provider = "local"
    if STT_MODE == "groq" and key:
        try:
            client = OpenAI(
                base_url="https://api.groq.com/openai/v1",
                api_key=key,
                timeout=20,
                max_retries=0,
            )
            options = {"language": STT_LANGUAGE} if STT_LANGUAGE else {}
            if STT_PROMPT:
                options["prompt"] = STT_PROMPT
            response = client.audio.transcriptions.create(
                model=GROQ_STT_MODEL,
                file=("speech.wav", _to_wav_bytes(audio)),
                **options,
            )
            text = response.text.strip()
            stt_provider = "groq"
        except Exception as error:
            print(f"[cloud STT failed: {str(error)[:100]}] using local Whisper...")
            text = _transcribe_local(audio)
            stt_provider = "local after Groq fallback"
    else:
        text = _transcribe_local(audio)
    print(f"[STT {stt_provider}, {time.perf_counter() - started:.2f}s]")
    return text


# ---------------- application entry point ----------------
def _configured_provider_names() -> list[str]:
    return [
        name
        for name in PROVIDER_ORDER
        if PROVIDERS.get(name)
        and PROVIDERS[name]["key"]
        and PROVIDERS[name]["base_url"]
        and PROVIDERS[name]["model"]
    ]


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the voice assistant.")
    parser.add_argument("--voice", action="store_true", help="use microphone")
    parser.add_argument("--ui", action="store_true", help="run the local browser UI")
    parser.add_argument("--host", default="127.0.0.1", help="UI host")
    parser.add_argument("--port", type=int, default=8000, help="UI port")
    parser.add_argument(
        "--save-password",
        metavar="LABEL",
        help="securely store a password, e.g. --save-password gmail",
    )
    return parser.parse_args()


def _save_password(label: str) -> None:
    import getpass
    import keyring

    keyring.set_password(
        KEYRING_SERVICE,
        label,
        getpass.getpass("Password (hidden): "),
    )
    print(f"Saved '{label}' in your system keyring.")


def _read_user_text(voice_mode: bool) -> str:
    if voice_mode:
        text = transcribe(record_until_silence(max_seconds=12))
        print(f"You: {text}")
        return text
    return input("\nYou: ").strip()


def _extract_wake_command(text: str) -> str | None:
    """Return command text if Kira or a legacy Jarvis wake word was detected."""
    cleaned = text.lower().strip().strip(".!?, ")
    match = re.match(
        r"^(?:hey\s+|hay\s+|హే\s+|హేయ్\s+)?"
        r"(?:kira|keera|kiera|jarvis|jarvic|jervis|కిరా|కీరా)(?=[\s,.!?]|$)[\s,.!?]*(.*)$",
        cleaned,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    return match.group(1).strip()

def _wait_for_voice_wake() -> str:
    while True:
        text = transcribe(record_until_silence(max_seconds=12, minimum_seconds=5))
        print(f"You: {text}")
        command = _extract_wake_command(text)
        if command is not None:
            speak("Yes?")
            if command:
                return command

            # Wake word alone: listen once for the actual command.
            text = transcribe(record_until_silence(max_seconds=12))
            print(f"You: {text}")
            return text.strip()

def _run_loop(voice_mode: bool) -> None:
    speak("Hello, I'm ready.")
    while True:
        try:
            if voice_mode:
                print("Waiting for 'Hey Kira'...")
                text = _wait_for_voice_wake()
            else:
                text = _read_user_text(False)
                # Text mode also accepts the wake word for a consistent interface.
                wake_command = _extract_wake_command(text)
                if wake_command is not None:
                    text = wake_command
            if not text:
                continue
            if text.lower().strip(".! ") in {"quit", "exit", "bye", "stop"}:
                speak("Goodbye.")
                return
            if voice_mode and fast_ack_enabled():
                speak("One moment.")
            assistant_turn(text)
        except KeyboardInterrupt:
            return
        except Exception as error:
            print(f"Error: {error}")
            
def main() -> None:
    global VOICE_MODE
    args = _parse_args()
    if args.ui:
        from assistant_ui import run_server

        run_server(host=args.host, port=args.port)
        return
    VOICE_MODE = args.voice
    configure_runtime(speak, transcribe, record_until_silence, VOICE_MODE)
    if args.save_password:
        _save_password(args.save_password)
        return

    ready = _configured_provider_names()
    print(f"Providers in use (in order): {', '.join(ready) or 'NONE'}")
    try:
        if args.voice and uses_local_stt():
            threading.Thread(
                target=warm_up_local_speech,
                name="local-stt-warmup",
                daemon=True,
            ).start()
        _run_loop(args.voice)
    finally:
        shutdown_browser()


if __name__ == "__main__":
    main()
