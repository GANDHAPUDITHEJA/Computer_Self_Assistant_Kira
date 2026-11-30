"""Lets the test-suite run on machines without a display (e.g. CI/Linux).
pyautogui needs a screen to import; a mock is used only if the real one fails."""
import sys
from unittest.mock import MagicMock

try:
    import pyautogui  # noqa: F401
except Exception:
    sys.modules["pyautogui"] = MagicMock()
