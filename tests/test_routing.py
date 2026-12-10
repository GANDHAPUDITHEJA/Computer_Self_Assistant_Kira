"""Runs the real assistant_turn() with heavy libraries stubbed out, to check which
tool each spoken command is routed to (and that nothing falls through to the LLM)."""
import importlib
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest


@pytest.fixture
def assistant(monkeypatch):
    calls = []

    fake_tools = types.ModuleType("tools")
    fake_tools.TOOLS = []
    fake_tools.configure_runtime = lambda *a, **k: None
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

    module = importlib.import_module("assistant_fast")

    def no_llm(messages):
        raise AssertionError("command fell through to the LLM")

    monkeypatch.setattr(module, "chat", no_llm)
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
def test_routes_to_expected_tool(assistant, spoken, tool, args):
    module, calls = assistant
    module.assistant_turn(spoken, speak_callback=lambda text: None)
    assert calls == [(tool, args)]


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
