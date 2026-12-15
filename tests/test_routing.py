"""Test model-first tool selection and the opt-in legacy shortcut router."""
import copy
import importlib
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest


@pytest.fixture
def assistant(monkeypatch):
    calls = []
    monkeypatch.delenv("KIRA_LEGACY_DIRECT_ROUTER", raising=False)

    fake_tools = types.ModuleType("tools")
    fake_tools.TOOLS = []
    fake_tools.configure_runtime = lambda *a, **k: None
    fake_tools.capture_screen_image = lambda: (b"test-image", 1920, 1080, 1440, 810)
    fake_tools.shutdown_browser = lambda: None
    fake_tools.get_active_folder = lambda: {"name": None, "path": None}
    fake_tools.run_tool = lambda name, args: (calls.append((name, args)) or "ok")

    class _Engine:
        def setProperty(self, *a): pass
        def say(self, *a): pass
        def runAndWait(self): pass

    fake_pyttsx3 = types.ModuleType("pyttsx3")
    fake_pyttsx3.init = lambda: _Engine()
    fake_openai = types.ModuleType("openai")
    fake_openai.OpenAI = object
    fake_dotenv = types.ModuleType("dotenv")
    fake_dotenv.load_dotenv = lambda *a, **k: None

    for name, module in [
        ("tools", fake_tools),
        ("pyttsx3", fake_pyttsx3),
        ("openai", fake_openai),
        ("dotenv", fake_dotenv),
    ]:
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delitem(sys.modules, "assistant_fast", raising=False)
    monkeypatch.delenv("KIRA_SCREEN_CONTEXT", raising=False)
    monkeypatch.delenv("KIRA_CLOUD_SCREEN_CONTEXT", raising=False)
    monkeypatch.delenv("STT", raising=False)

    module = importlib.import_module("assistant_fast")

    module.history.clear()
    yield module, calls
    sys.modules.pop("assistant_fast", None)


@pytest.mark.parametrize(
    "spoken, tool, args",
    [
        ("search the web for petrol rate today", "web_search", {"query": "petrol rate today"}),
        ("search petrol rate today", "web_search", {"query": "petrol rate today"}),
        ("search for Arijit Singh songs", "web_search", {"query": "Arijit Singh songs"}),
        ("find resume", "search_in_explorer", {"query": "resume"}),
        ("search file budget", "search_in_explorer", {"query": "budget"}),
        ("search on youtube for Arijit Singh", "search_youtube", {"query": "Arijit Singh"}),
        ("play Kesariya on YouTube", "play_youtube", {"song": "Kesariya"}),
        ("open youtube", "open_app", {"name": "youtube"}),
        # Telugu / Tenglish
        ("అరిజిత్ సింగ్ పాట ప్లే చెయ్యి", "play_youtube", {"song": "అరిజిత్ సింగ్"}),
        ("ఈ రోజు పెట్రోల్ రేటు సెర్చ్ చెయ్యి", "web_search", {"query": "ఈ రోజు పెట్రోల్ రేటు"}),
        ("యూట్యూబ్ ఓపెన్ చెయ్యి", "open_app", {"name": "youtube"}),
        ("Kesariya play cheyyi", "play_youtube", {"song": "Kesariya"}),
    ],
)
def test_legacy_router_routes_exact_commands(assistant, monkeypatch, spoken, tool, args):
    module, calls = assistant
    monkeypatch.setenv("KIRA_LEGACY_DIRECT_ROUTER", "true")

    def no_llm(messages):
        raise AssertionError("legacy exact command fell through to the LLM")

    monkeypatch.setattr(module, "chat", no_llm)
    module.assistant_turn(spoken, speak_callback=lambda text: None)
    assert calls == [(tool, args)]


def test_email_composition_uses_full_request_for_tool_selection(assistant, monkeypatch):
    module, calls = assistant
    spoken = "Write an email to Rahul saying I will be late tomorrow"
    email_tool_call = types.SimpleNamespace(
        function=types.SimpleNamespace(
            name="compose_email",
            arguments='{"to":"Rahul","subject":"Running late","body":"Hi Rahul,\\nI will be late tomorrow."}',
        )
    )
    email_tool_call.id = "call-email"
    responses = iter(
        [
            (types.SimpleNamespace(tool_calls=[email_tool_call], content=None), "test"),
            (types.SimpleNamespace(tool_calls=None, content="Gmail draft is ready."), "test"),
        ]
    )
    seen_messages = []

    def select_tool(messages, **kwargs):
        seen_messages.append([dict(message) for message in messages])
        return next(responses)

    monkeypatch.setattr(module, "chat", select_tool)
    module.assistant_turn(spoken, speak_callback=lambda text: None)

    assert seen_messages[0][-1]["content"] == spoken
    assert calls == [
        (
            "compose_email",
            {
                "to": "Rahul",
                "subject": "Running late",
                "body": "Hi Rahul,\nI will be late tomorrow.",
            },
        )
    ]


def test_model_uses_tool_results_for_follow_up_steps(assistant, monkeypatch):
    module, calls = assistant
    spoken = "Find the budget spreadsheet and open it"
    search_call = types.SimpleNamespace(
        id="call-search",
        function=types.SimpleNamespace(
            name="search_files",
            arguments='{"query":"budget spreadsheet"}',
        ),
    )
    open_call = types.SimpleNamespace(
        id="call-open",
        function=types.SimpleNamespace(
            name="open_search_result",
            arguments='{"position":"1"}',
        ),
    )
    replies = iter(
        [
            (types.SimpleNamespace(tool_calls=[search_call], content=None), "test"),
            (types.SimpleNamespace(tool_calls=[open_call], content=None), "test"),
            (types.SimpleNamespace(tool_calls=None, content="Opened budget.xlsx"), "test"),
        ]
    )
    seen_messages = []

    def run_tool(name, arguments):
        calls.append((name, arguments))
        return "1. budget.xlsx" if name == "search_files" else "Opened budget.xlsx"

    def select_tool(messages, **kwargs):
        seen_messages.append([dict(message) for message in messages])
        return next(replies)

    monkeypatch.setattr(module, "chat", select_tool)
    monkeypatch.setattr(module, "run_tool", run_tool)
    result = module.assistant_turn(spoken, speak_callback=lambda text: None)

    assert result == "Opened budget.xlsx"
    assert calls == [
        ("search_files", {"query": "budget spreadsheet"}),
        ("open_search_result", {"position": "1"}),
    ]
    assert seen_messages[0][-1]["content"] == spoken
    assert seen_messages[1][-1]["role"] == "tool"
    assert seen_messages[1][-1]["content"] == "1. budget.xlsx"


def test_screen_context_uses_local_vision_model(assistant, monkeypatch):
    module, _ = assistant
    monkeypatch.setenv("KIRA_SCREEN_CONTEXT", "true")
    monkeypatch.setitem(module.PROVIDERS["ollama"], "vision_model", "local-vision")
    seen = []

    def respond(messages, local_vision=False, local_only=False, include_tools=True):
        seen.append((messages, local_vision, local_only, include_tools))
        if local_vision:
            return types.SimpleNamespace(tool_calls=None, content="Visible Gmail inbox."), "ollama"
        return types.SimpleNamespace(tool_calls=None, content="I can see the screen."), "ollama"

    monkeypatch.setattr(
        module,
        "capture_screen_image",
        lambda: (b"fake jpeg", 1920, 1080, 1440, 810),
    )
    monkeypatch.setattr(module, "chat", respond)
    result = module.assistant_turn(
        "Look at my screen",
        speak_callback=lambda text: None,
    )

    assert result == "I can see the screen."
    vision_messages, local_vision, _, include_tools = seen[0]
    assert local_vision is True
    assert include_tools is False
    screen_content = vision_messages[-1]["content"]
    assert screen_content[0]["text"].startswith("Look at my screen")
    assert screen_content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert "1440x810" in screen_content[0]["text"]
    action_messages, _, local_only, _ = seen[1]
    assert local_only is True
    assert "Visible Gmail inbox." in action_messages[-1]["content"]


def test_cloud_screen_uses_one_multimodal_tool_call_per_decision(assistant, monkeypatch):
    module, calls = assistant
    monkeypatch.setenv("KIRA_SCREEN_CONTEXT", "true")
    monkeypatch.setenv("KIRA_CLOUD_SCREEN_CONTEXT", "true")
    monkeypatch.setenv("KIRA_SCREEN_CLOUD_PROVIDER", "gemini")
    monkeypatch.setitem(
        module.PROVIDERS,
        "gemini",
        {
            "base_url": "https://example.invalid",
            "key": "test-key",
            "model": "text-model",
            "screen_model": "vision-tool-model",
        },
    )
    click_call = types.SimpleNamespace(
        id="click",
        function=types.SimpleNamespace(
            name="click_screen",
            arguments='{"x":200,"y":100,"target":"Compose button"}',
        ),
    )
    replies = iter(
        [
            (
                types.SimpleNamespace(tool_calls=[click_call], content=None),
                "gemini",
            ),
            (
                types.SimpleNamespace(tool_calls=None, content="Clicked Compose."),
                "gemini",
            ),
        ]
    )
    screenshots = iter(
        [
            (b"before", 1920, 1080, 1440, 810),
            (b"after", 1920, 1080, 1440, 810),
        ]
    )
    seen = []

    def select_tool(messages, provider_override=None):
        seen.append((copy.deepcopy(messages), provider_override))
        return next(replies)

    monkeypatch.setattr(module, "capture_screen_image", lambda: next(screenshots))
    monkeypatch.setattr(module, "chat", select_tool)
    monkeypatch.setattr(
        module,
        "run_tool",
        lambda name, args: (calls.append((name, args)) or "Clicked Compose button."),
    )

    result = module.assistant_turn(
        "Click Compose",
        speak_callback=lambda text: None,
    )

    assert result == "Clicked Compose."
    assert calls == [
        ("click_screen", {"x": 200, "y": 100, "target": "Compose button"})
    ]
    assert len(seen) == 2
    assert all(provider == "gemini" for _, provider in seen)
    first_content = seen[0][0][-1]["content"]
    assert first_content[0]["text"].startswith("Click Compose")
    assert first_content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    refreshed_content = seen[1][0][-1]["content"]
    assert refreshed_content[0]["text"].startswith("User request: Click Compose")
    assert refreshed_content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_cloud_screen_chat_pins_model_and_provider(assistant, monkeypatch):
    module, _ = assistant
    module.PROVIDER_ORDER[:] = ["groq", "ollama"]
    monkeypatch.setitem(
        module.PROVIDERS,
        "gemini",
        {
            "base_url": "https://example.invalid",
            "key": "test-key",
            "model": "text-model",
            "screen_model": "vision-tool-model",
        },
    )
    captured = []
    message = types.SimpleNamespace(content="Done.", tool_calls=None)
    client = types.SimpleNamespace(
        chat=types.SimpleNamespace(
            completions=types.SimpleNamespace(
                create=lambda **kwargs: (
                    captured.append(kwargs)
                    or types.SimpleNamespace(
                        choices=[types.SimpleNamespace(message=message)]
                    )
                )
            )
        )
    )
    called_providers = []
    monkeypatch.setattr(
        module,
        "_client",
        lambda name, config: (called_providers.append(name) or client),
    )

    result, provider = module.chat([], provider_override="gemini")

    assert provider == "gemini"
    assert result is message
    assert called_providers == ["gemini"]
    assert captured[0]["model"] == "vision-tool-model"


def test_cloud_screen_requires_explicit_screen_context_opt_in(assistant, monkeypatch):
    module, _ = assistant
    monkeypatch.setenv("KIRA_CLOUD_SCREEN_CONTEXT", "true")
    monkeypatch.delenv("KIRA_SCREEN_CONTEXT", raising=False)
    called = []
    monkeypatch.setattr(module, "capture_screen_image", lambda: called.append("capture"))
    monkeypatch.setattr(module, "chat", lambda *args, **kwargs: called.append("chat"))

    result = module.assistant_turn(
        "Look at my screen",
        speak_callback=lambda text: None,
    )

    assert "KIRA_SCREEN_CONTEXT=true" in result
    assert called == []


def test_local_speech_defaults_and_warmup(assistant, monkeypatch):
    module, _ = assistant
    calls = []

    class WhisperModel:
        def __init__(self, size, device, compute_type):
            calls.append((size, device, compute_type))

    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        types.SimpleNamespace(WhisperModel=WhisperModel),
    )
    module._whisper = None

    assert module.STT_MODE == "local"
    module.warm_up_local_speech()
    module.warm_up_local_speech()
    assert calls == [(module.LOCAL_WHISPER_SIZE, "cpu", "int8")]


def test_speak_uses_installed_voice_without_edge_service(assistant, monkeypatch):
    module, _ = assistant
    spoken = []

    class Engine:
        def say(self, text):
            spoken.append(("say", text))

        def runAndWait(self):
            spoken.append(("wait",))

    monkeypatch.setattr(module, "_tts", Engine())
    monkeypatch.setattr(module, "replies_spoken_by_default", lambda: True)

    module.speak("One moment.")

    assert spoken == [("say", "One moment."), ("wait",)]


@pytest.mark.parametrize("local_mode", ["local_vision", "local_only"])
def test_screen_chat_never_falls_back_to_cloud(assistant, monkeypatch, local_mode):
    module, _ = assistant
    monkeypatch.setattr(module, "PROVIDER_ORDER", ["groq", "ollama"])
    monkeypatch.setitem(
        module.PROVIDERS,
        "groq",
        {"base_url": "https://example.invalid", "key": "key", "model": "cloud"},
    )
    monkeypatch.setitem(
        module.PROVIDERS,
        "ollama",
        {
            "base_url": "http://localhost:11434/v1",
            "key": "ollama",
            "model": "text",
            "vision_model": "local-vision",
        },
    )
    called = []

    def fail_local(name, config):
        called.append(name)
        raise RuntimeError("local model unavailable")

    monkeypatch.setattr(module, "_client", fail_local)
    with pytest.raises(RuntimeError, match="local model unavailable"):
        module.chat([], **{local_mode: True})
    assert called == ["ollama"]


def test_ollama_client_uses_configured_timeout(assistant, monkeypatch):
    module, _ = assistant
    captured = {}

    def create_client(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(module, "OpenAI", create_client)
    module._clients.clear()
    module._client(
        "ollama",
        {
            "base_url": "http://localhost:11434/v1",
            "key": "ollama",
            "timeout": "180",
        },
    )
    assert captured["timeout"] == 180.0
    assert captured["max_retries"] == 0


def test_screen_click_refreshes_context_before_next_decision(assistant, monkeypatch):
    module, calls = assistant
    monkeypatch.setenv("KIRA_SCREEN_CONTEXT", "true")
    monkeypatch.setitem(module.PROVIDERS["ollama"], "vision_model", "local-vision")
    click_call = types.SimpleNamespace(
        id="click",
        function=types.SimpleNamespace(
            name="click_screen",
            arguments='{"x":200,"y":100,"target":"Compose button"}',
        ),
    )
    skipped_call = types.SimpleNamespace(
        id="skip",
        function=types.SimpleNamespace(name="open_app", arguments='{"name":"gmail"}'),
    )
    replies = iter(
        [
            (
                types.SimpleNamespace(
                    tool_calls=None,
                    content="Compose button is centered at screenshot coordinates (200, 100).",
                ),
                "ollama",
            ),
            (
                types.SimpleNamespace(
                    tool_calls=[click_call, skipped_call],
                    content=None,
                ),
                "ollama",
            ),
            (
                types.SimpleNamespace(tool_calls=None, content="The updated screen is visible."),
                "ollama",
            ),
            (
                types.SimpleNamespace(tool_calls=None, content="The screen is updated."),
                "ollama",
            ),
        ]
    )
    screenshots = iter(
        [
            (b"before", 1920, 1080, 1440, 810),
            (b"after", 1920, 1080, 1440, 810),
        ]
    )
    seen_messages = []

    def select_tool(messages, local_vision=False, local_only=False, include_tools=True):
        seen_messages.append(( [dict(message) for message in messages], local_vision, local_only))
        return next(replies)

    monkeypatch.setattr(module, "capture_screen_image", lambda: next(screenshots))
    monkeypatch.setattr(module, "chat", select_tool)
    monkeypatch.setattr(
        module,
        "run_tool",
        lambda name, args: (calls.append((name, args)) or "Clicked Compose button."),
    )

    result = module.assistant_turn(
        "Click Compose",
        speak_callback=lambda text: None,
    )

    assert result == "The screen is updated."
    assert calls == [("click_screen", {"x": 200, "y": 100, "target": "Compose button"})]
    assert seen_messages[0][1] is True
    assert seen_messages[1][2] is True
    assert seen_messages[1][0][-1]["content"].endswith(
        "Compose button is centered at screenshot coordinates (200, 100)."
    )
    assert seen_messages[2][1] is True
    assert seen_messages[3][2] is True
    assert "The updated screen is visible." in seen_messages[3][0][-1]["content"]


def test_screen_context_requires_local_vision_model(assistant, monkeypatch):
    module, _ = assistant
    monkeypatch.setenv("KIRA_SCREEN_CONTEXT", "true")
    monkeypatch.setitem(module.PROVIDERS["ollama"], "vision_model", None)
    called = []
    monkeypatch.setattr(module, "chat", lambda *args, **kwargs: called.append(True))

    result = module.assistant_turn(
        "Look at my screen",
        speak_callback=lambda text: None,
    )

    assert "OLLAMA_VISION_MODEL" in result
    assert called == []


def test_wake_word_in_telugu_script(assistant):
    module, _ = assistant
    assert module._extract_wake_command("హే కిరా యూట్యూబ్ ఓపెన్ చెయ్యి") == "యూట్యూబ్ ఓపెన్ చెయ్యి"
    assert module._extract_wake_command("hey kira play music") == "play music"
    assert module._extract_wake_command("play music") is None


def test_selects_available_female_desktop_voice(assistant):
    module, _ = assistant

    class Engine:
        voices = [
            types.SimpleNamespace(name="Microsoft David", id="david"),
            types.SimpleNamespace(name="Microsoft Zira Natural", id="zira-natural"),
        ]

        def __init__(self):
            self.selected_voice = None

        def getProperty(self, name):
            assert name == "voices"
            return self.voices

        def setProperty(self, name, value):
            assert name == "voice"
            self.selected_voice = value

    engine = Engine()
    assert module._select_female_tts_voice(engine)
    assert engine.selected_voice == "zira-natural"
