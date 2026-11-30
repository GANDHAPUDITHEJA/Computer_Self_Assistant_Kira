import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest


@pytest.fixture
def tools_module(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "pyautogui", MagicMock())
    sys.modules.pop("tools", None)
    import tools

    contacts = tmp_path / "contacts.json"
    contacts.write_text(
        json.dumps({"rahul": "rahul@example.com", "రాహుల్": "rahul@example.com", "suresh": "s@example.com"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(tools, "CONTACTS_FILE", contacts)
    yield tools
    sys.modules.pop("tools", None)


def test_resolve_recipient(tools_module):
    r = tools_module._resolve_recipient
    assert r("someone@gmail.com") == "someone@gmail.com"
    assert r("Rahul") == "rahul@example.com"
    assert r("Rahul garu") == "rahul@example.com"
    assert r("రాహుల్") == "rahul@example.com"
    assert r("Rahull") == "rahul@example.com"  # small speech-to-text slip
    assert r("Unknown Person") is None


def test_compose_email_opens_prefilled_draft_after_yes(tools_module):
    with patch.object(tools_module, "confirm", return_value=True), patch.object(tools_module, "_open_url") as opened:
        result = tools_module.compose_email("Rahul", "Running late", "Hi Rahul,\nI will be late tomorrow.")
    url = opened.call_args.args[0]
    assert url.startswith("https://mail.google.com/mail/?view=cm&fs=1&to=rahul%40example.com")
    assert "su=Running%20late" in url and "will%20be%20late" in url
    assert "press Send" in result


def test_compose_email_does_nothing_after_no(tools_module):
    with patch.object(tools_module, "confirm", return_value=False), patch.object(tools_module, "_open_url") as opened:
        result = tools_module.compose_email("Rahul", "Hi", "Body")
    opened.assert_not_called()
    assert "didn't open" in result


def test_unknown_contact_is_not_guessed(tools_module):
    with patch.object(tools_module, "confirm") as confirm, patch.object(tools_module, "_open_url") as opened:
        result = tools_module.compose_email("Nobody Known", "Hi", "Body")
    confirm.assert_not_called()
    opened.assert_not_called()
    assert "contacts.json" in result


def test_tool_is_registered(tools_module):
    assert "compose_email" in tools_module.TOOL_FUNCS
    assert any(t["function"]["name"] == "compose_email" for t in tools_module.TOOLS)
