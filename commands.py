"""Pure helpers that need no heavy dependencies, so they are easy to test.

* normalize_command(): turns common spoken Telugu / Tenglish commands into the
  English command forms that assistant_fast.assistant_turn() already routes
  directly. Anything it does not recognise is returned unchanged and is handled
  by the LLM, which is told to understand Telugu.
* wants_local_search(): decides whether "search X" means a file search on this
  laptop or a Google search.

Note: Python's \\b does not work next to Telugu vowel signs, so the patterns
below use (?=\\s|$) instead.
"""

import os
import re

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200c\u200d"))

# Telugu names of apps/sites -> the English names the router understands.
# An optional Telugu suffix (in / to / of) after the name is swallowed.
_TERMS = [
    ("యూట్యూబ్", "youtube"),
    ("గూగుల్", "google"),
    ("జీమెయిల్", "gmail"),
    ("జిమెయిల్", "gmail"),
    ("వాట్సాప్", "whatsapp web"),
    ("వాట్సప్", "whatsapp web"),
    ("నోట్ప్యాడ్", "notepad"),
    ("క్రోమ్", "chrome"),
    ("కాలిక్యులేటర్", "calculator"),
    ("ఫేస్బుక్", "facebook"),
    ("ఇన్స్టాగ్రామ్", "instagram"),
]
_SUFFIX = r"(?:లో|ని|ను|కి)?"

_DO = r"(?:చెయ్యి|చేయి|చెయ్యండి|చేయండి|చెయ్యు|చెయ్|cheyyi|cheyyandi|cheyi|cheyandi)"
_END = r"(?:\s|[.!?])*$"

_PLAY = rf"(?:ప్లే|play)\s*{_DO}"
_SEARCH = rf"(?:(?:సెర్చ్|search)\s*{_DO}|వెతుకు|వెతకండి|వెతికి\s+చూడు)"
_OPEN = rf"(?:(?:ఓపెన్|open)\s*{_DO}|తెరువు|తెరవండి|తెరువండి|తెరవు)"
_CLOSE = rf"(?:(?:క్లోజ్|close)\s*{_DO}|మూసివేయి|మూసేయి|మూసివేయండి)"

_RULES = [
    # "<song> [పాట] ప్లే చెయ్యి"  ->  play <song>
    (re.compile(rf"^(.+?)(?:\s+పాట(?:లు|ను)?)?\s+{_PLAY}{_END}", re.I), "play {0}"),
    # "[google] <query> సెర్చ్ చెయ్యి"  ->  google <query>
    (re.compile(rf"^(?:google\s+)?(.+?)\s+{_SEARCH}{_END}", re.I), "google {0}"),
    (re.compile(rf"^(.+?)\s+{_OPEN}{_END}", re.I), "open {0}"),
    (re.compile(rf"^(.+?)\s+{_CLOSE}{_END}", re.I), "close {0}"),
]

# Whole-sentence phrases.
_PHRASES = [
    (re.compile(r"^(?:ఆపు|ఆపండి|పాజ్(?:\s*" + _DO + r")?)" + _END), "pause"),
    (re.compile(r"^(?:అన్మ్యూట్|అన్\s*మ్యూట్)(?:\s*" + _DO + r")?" + _END), "unmute"),
    (re.compile(r"^మ్యూట్(?:\s*" + _DO + r")?" + _END), "mute"),
    (re.compile(r"^వాల్యూమ్\s*(?:పెంచు|పెంచండి|పెంచు)" + _END), "volume up"),
    (re.compile(r"^వాల్యూమ్\s*(?:తగ్గించు|తగ్గించండి)" + _END), "volume down"),
    (re.compile(r"^(?:ఇప్పుడు\s+)?(?:సమయం|టైమ్)\s+ఎంత" + _END), "what time is it"),
    (re.compile(r"^స్క్రీన్షాట్\s*(?:తీయి|తీసుకో|తీయండి)" + _END), "take a screenshot"),
]


def has_telugu(text: str) -> bool:
    return bool(re.search(r"[\u0C00-\u0C7F]", text))


def normalize_command(text: str) -> str:
    """Rewrite a Telugu/Tenglish command as an English one when recognised."""
    cleaned = text.translate(_ZERO_WIDTH).strip()
    for telugu, english in _TERMS:
        cleaned = re.sub(telugu + _SUFFIX, english, cleaned)

    for pattern, replacement in _PHRASES:
        if pattern.match(cleaned):
            return replacement
    for pattern, template in _RULES:
        match = pattern.match(cleaned)
        if match:
            subject = match.group(1).strip()
            if subject:
                return template.format(subject)
    return text


def wants_local_search(text: str) -> bool:
    """True when 'search/find X' clearly means files on this laptop.

    Plain "search petrol rate" is a web search. It is a file search only when
    the user says file/folder/item, names a file extension, uses "find", or says
    "in this folder" / "here".
    """
    lowered = text.lower()
    if re.search(r"\b(?:file|folder|directory|item)s?\b", lowered):
        return True
    if re.search(r"\b\w+\.(?:txt|pdf|docx?|xlsx?|pptx?|png|jpe?g|csv|zip)\b", lowered):
        return True
    if re.search(r"\b(?:in|inside)\s+(?:this|the\s+current)\s+folder\b|\bsearch\s+here\b", lowered):
        return True
    return bool(re.match(r"^(?:please\s+)?find\b", lowered))


def replies_spoken_by_default() -> bool:
    """SPEAK_REPLIES in .env: false / 0 / off / no turns Kira's spoken replies off."""
    value = os.environ.get("SPEAK_REPLIES", "true").strip().lower()
    return value not in {"0", "false", "off", "no"}
