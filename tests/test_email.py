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


def test_click_screen_scales_image_coordinates_and_confirms(tools_module, monkeypatch):
    monkeypatch.setenv("KIRA_SCREEN_CONTEXT", "true")
    tools_module._last_screen_capture_size = (1920, 1080, 1440, 810)
    tools_module._last_screen_capture_at = tools_module.time.time()
    with (
        patch.object(tools_module.pyautogui, "size", return_value=(1920, 1080)),
        patch.object(tools_module.pyautogui, "moveTo") as move,
        patch.object(tools_module.pyautogui, "click") as click,
        patch.object(tools_module, "confirm", return_value=True) as confirm,
    ):
        result = tools_module.click_screen(720, 405, "Compose button")

    confirm.assert_called_once()
    move.assert_called_once_with(960, 540, duration=0.15)
    click.assert_called_once_with(960, 540)
    assert result == "Clicked Compose button."


def test_click_screen_rejects_points_outside_latest_image(tools_module, monkeypatch):
    monkeypatch.setenv("KIRA_SCREEN_CONTEXT", "true")
    tools_module._last_screen_capture_size = (1920, 1080, 1440, 810)
    tools_module._last_screen_capture_at = tools_module.time.time()
    with (
        patch.object(tools_module.pyautogui, "click") as click,
        patch.object(tools_module, "confirm") as confirm,
    ):
        result = tools_module.click_screen(1500, 100, "Compose button")

    click.assert_not_called()
    confirm.assert_not_called()
    assert "outside the latest screenshot" in result


def test_gmail_recipient_search_selects_matching_contact(tools_module):
    page = MagicMock()
    recipient_field, recipient_locator, option = MagicMock(), MagicMock(), MagicMock()
    recipient_locator.last = recipient_field
    option.inner_text.return_value = "Rahul <rahul@example.com>"
    options = MagicMock()
    options.count.return_value = 1
    options.nth.return_value = option
    page.locator.side_effect = [recipient_locator, options]

    with patch.object(tools_module.time, "sleep"):
        address = tools_module._search_gmail_recipient(page, "Rahul")

    recipient_field.fill.assert_called_once_with("Rahul")
    option.click.assert_called_once()
    assert address == "rahul@example.com"


def test_compose_email_clicks_gmail_compose_and_fills_current_draft(tools_module):
    page = MagicMock()
    page.url = "https://mail.google.com/mail/u/0/#inbox"
    subject_field, body_field = MagicMock(), MagicMock()
    with (
        patch.object(tools_module, "confirm", return_value=True),
        patch.object(tools_module, "_get_page", return_value=page),
        patch.object(tools_module, "_gmail_compose_fields", return_value=(subject_field, body_field)),
        patch.object(tools_module, "_search_gmail_recipient", return_value="rahul@example.com") as search,
    ):
        result = tools_module.compose_email("Rahul", "Running late", "Hi Rahul,\nI will be late tomorrow.")
    page.get_by_role.assert_called_once_with("button", name=tools_module.re.compile(r"^compose$", tools_module.re.IGNORECASE))
    page.get_by_role.return_value.first.click.assert_called_once()
    search.assert_called_once_with(page, "Rahul")
    subject_field.fill.assert_called_once_with("Running late")
    body_field.fill.assert_called_once_with("Hi Rahul,\nI will be late tomorrow.")
    assert "Gmail Compose is open" in result and "press Send" in result


def test_compose_email_attaches_requested_file(tools_module, tmp_path):
    attachment = tmp_path / "report.pdf"
    attachment.write_text("test file", encoding="utf-8")
    page = MagicMock()
    with (
        patch.object(tools_module, "confirm", return_value=True) as confirm,
        patch.object(tools_module, "_get_page", return_value=page),
        patch.object(tools_module, "_gmail_compose_fields", return_value=(MagicMock(), MagicMock())),
        patch.object(tools_module, "_search_gmail_recipient", return_value="rahul@example.com"),
        patch.object(tools_module, "_attach_email_file") as attach,
    ):
        result = tools_module.compose_email("Rahul", "Report", "Please see attached.", str(attachment))
    attach.assert_called_once_with(page, attachment.resolve())
    assert str(attachment.resolve()) in confirm.call_args.args[0]
    assert "file attached" in result


def test_compose_email_rejects_missing_attachment(tools_module, tmp_path):
    missing = tmp_path / "missing.pdf"
    with patch.object(tools_module, "confirm") as confirm, patch.object(tools_module, "_get_page") as opened:
        result = tools_module.compose_email("Rahul", "Report", "See attached.", str(missing))
    confirm.assert_not_called()
    opened.assert_not_called()
    assert "couldn't find the attachment" in result


def test_compose_email_does_nothing_after_no(tools_module):
    with patch.object(tools_module, "confirm", return_value=False), patch.object(tools_module, "_get_page") as opened:
        result = tools_module.compose_email("Rahul", "Hi", "Body")
    opened.assert_not_called()
    assert "didn't open" in result


def test_edit_email_updates_current_compose_fields_without_opening_a_new_draft(tools_module):
    page = MagicMock()
    subject_field, body_field = MagicMock(), MagicMock()
    tools_module._active_email_draft = {"page": page}
    with patch.object(
        tools_module, "_gmail_compose_fields", return_value=(subject_field, body_field)
    ):
        result = tools_module.edit_email_draft(
            subject="Updated subject",
            body="Updated body",
        )
    subject_field.fill.assert_called_once_with("Updated subject")
    body_field.fill.assert_called_once_with("Updated body")
    page.get_by_role.assert_not_called()
    assert "current Gmail draft" in result


def test_attach_file_targets_existing_gmail_draft(tools_module, tmp_path):
    attachment = tmp_path / "resume.teja.zip"
    attachment.write_text("test archive", encoding="utf-8")
    page = MagicMock()
    tools_module._search_results = [attachment]
    with (
        patch.object(tools_module, "_find_open_gmail_compose", return_value=page),
        patch.object(tools_module, "confirm", return_value=True) as confirm,
        patch.object(tools_module, "_attach_email_file") as attach,
    ):
        result = tools_module.attach_file_to_email_draft("resume.teja.zip")

    confirm.assert_called_once()
    attach.assert_called_once_with(page, attachment.resolve())
    page.bring_to_front.assert_called_once()
    page.get_by_role.assert_not_called()
    assert "currently open Gmail draft" in result
    assert "did not send" in result


def test_attach_file_searches_for_unique_name_before_attaching(tools_module, tmp_path):
    attachment = tmp_path / "resume.teja.zip"
    attachment.write_text("test archive", encoding="utf-8")
    tools_module._search_results = []

    def search(query):
        assert query == "resume.teja.zip"
        tools_module._search_results = [attachment]
        return "Found one result"

    with (
        patch.object(tools_module, "search_files", side_effect=search) as search_files,
        patch.object(tools_module, "_find_open_gmail_compose", return_value=MagicMock()),
        patch.object(tools_module, "confirm", return_value=True),
        patch.object(tools_module, "_attach_email_file"),
    ):
        result = tools_module.attach_file_to_email_draft("resume.teja.zip")

    search_files.assert_called_once_with("resume.teja.zip")
    assert "Attached resume.teja.zip" in result


def test_attach_file_does_not_create_new_compose_when_none_open(tools_module, tmp_path):
    attachment = tmp_path / "resume.teja.zip"
    attachment.write_text("test archive", encoding="utf-8")
    tools_module._search_results = [attachment]
    with (
        patch.object(tools_module, "_find_open_gmail_compose", return_value=None),
        patch.object(tools_module, "confirm") as confirm,
        patch.object(tools_module, "_get_page") as get_page,
    ):
        result = tools_module.attach_file_to_email_draft("resume.teja.zip")

    confirm.assert_not_called()
    get_page.assert_not_called()
    assert "did not open a new draft" in result


def test_tool_is_registered(tools_module):
    assert "compose_email" in tools_module.TOOL_FUNCS
    assert "edit_email_draft" in tools_module.TOOL_FUNCS
    assert "attach_file_to_email_draft" in tools_module.TOOL_FUNCS
    email_tool = next(t["function"] for t in tools_module.TOOLS if t["function"]["name"] == "compose_email")
    assert "attachment" in email_tool["parameters"]["properties"]
