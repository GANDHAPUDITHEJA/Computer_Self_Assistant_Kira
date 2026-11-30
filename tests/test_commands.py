import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from commands import normalize_command, wants_local_search


@pytest.mark.parametrize(
    "spoken, expected",
    [
        ("అరిజిత్ సింగ్ పాట ప్లే చెయ్యి", "play అరిజిత్ సింగ్"),
        ("కేసరియా పాట ప్లే చేయండి", "play కేసరియా"),
        ("ఈ రోజు పెట్రోల్ రేటు సెర్చ్ చెయ్యి", "google ఈ రోజు పెట్రోల్ రేటు"),
        ("గూగుల్\u200cలో పెట్రోల్ రేటు సెర్చ్ చెయ్యి", "google పెట్రోల్ రేటు"),
        ("యూట్యూబ్ ఓపెన్ చెయ్యి", "open youtube"),
        ("వాట్సాప్ తెరువు", "open whatsapp web"),
        ("నోట్\u200cప్యాడ్ క్లోజ్ చెయ్యి", "close notepad"),
        ("వాల్యూమ్ పెంచు", "volume up"),
        ("వాల్యూమ్ తగ్గించు", "volume down"),
        ("ఆపు", "pause"),
        ("ఇప్పుడు టైమ్ ఎంత", "what time is it"),
        ("Kesariya play cheyyi", "play Kesariya"),
        ("petrol rate search cheyyi", "google petrol rate"),
    ],
)
def test_telugu_and_tenglish_become_english_commands(spoken, expected):
    assert normalize_command(spoken) == expected


@pytest.mark.parametrize(
    "text",
    [
        "play Kesariya on YouTube",
        "search the web for petrol rate",
        "open gmail",
        "రాహుల్‌కి మెయిల్ పంపు, నేను రేపు ఆలస్యంగా వస్తాను",  # left for the LLM
    ],
)
def test_unrecognised_text_is_unchanged(text):
    assert normalize_command(text) == text


@pytest.mark.parametrize(
    "text, local",
    [
        ("search petrol rate today", False),
        ("search for Arijit Singh songs", False),
        ("search the web for petrol rate", False),
        ("find resume", True),
        ("search file budget", True),
        ("search folder photos", True),
        ("search report.pdf", True),
        ("search invoice in this folder", True),
    ],
)
def test_wants_local_search(text, local):
    assert wants_local_search(text) is local
