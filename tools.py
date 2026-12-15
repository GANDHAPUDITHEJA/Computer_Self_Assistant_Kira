"""Browser and desktop tools used by the voice assistant."""

import datetime
import difflib
import functools
import io
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

import pyautogui

OS = platform.system()
CDP_PORT = 9222
KEYRING_SERVICE = "voice_assistant"
pyautogui.FAILSAFE = True
_recent_app = ""
_active_folder: Path | None = None
_search_results: list[Path] = []
_last_search_query = ""
_last_explorer_query = ""
_search_results_file = Path(tempfile.gettempdir()) / "kira_search_results.json"
CONTACTS_FILE = Path(__file__).resolve().parent / "contacts.json"
_active_email_draft: dict[str, Any] | None = None
_last_screen_capture_size: tuple[int, int, int, int] | None = None
_last_screen_capture_at = 0.0


def _focus_notepad() -> bool:
    if OS != "Windows":
        return False
    try:
        import win32gui

        windows = []

        def enum_windows(hwnd, _):
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd).lower()
                if "notepad" in title:
                    windows.append(hwnd)

        win32gui.EnumWindows(enum_windows, None)
        if windows:
            win32gui.ShowWindow(windows[-1], 9)
            win32gui.SetForegroundWindow(windows[-1])
            time.sleep(0.4)
            return True
    except Exception:
        pass
    return False


def _chrome_user_data_dir() -> str:
    """Return Chrome's normal profile directory, unless explicitly overridden."""
    override = os.getenv("CHROME_PROFILE_DIR")
    if override:
        return os.path.abspath(override)
    if OS == "Windows":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            return os.path.join(local_app_data, "Google", "Chrome", "User Data")
        return os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data")
    if OS == "Darwin":
        return os.path.expanduser("~/Library/Application Support/Google/Chrome")
    return os.getenv(
        "XDG_CONFIG_HOME",
        os.path.expanduser("~/.config"),
    ) + "/google-chrome"


PROFILE_DIR = _chrome_user_data_dir()


def _last_used_chrome_profile() -> str:
    """Choose Chrome's most recently used profile instead of the profile chooser."""
    state_path = os.path.join(PROFILE_DIR, "Local State")
    try:
        with open(state_path, "r", encoding="utf-8") as state_file:
            state = json.load(state_file)
        last_used = state.get("profile", {}).get("last_used")
        if (
            isinstance(last_used, str)
            and last_used
            and os.path.isdir(os.path.join(PROFILE_DIR, last_used))
        ):
            return last_used

        info_cache = state.get("profile", {}).get("info_cache", {})
        candidates = [
            (details.get("active_time", 0), name)
            for name, details in info_cache.items()
            if isinstance(details, dict)
            and os.path.isdir(os.path.join(PROFILE_DIR, name))
        ]
        if candidates:
            return max(candidates)[1]
    except (OSError, json.JSONDecodeError):
        pass
    return "Default"

ToolFunction = Callable[..., str]
_speak: Callable[[str], None] | None = None
_transcribe: Callable[..., str] | None = None
_record_until_silence: Callable[..., Any] | None = None
_voice_mode = False
_confirm_callback: Callable[[str], bool] | None = None


def configure_runtime(
    speak: Callable[[str], None],
    transcribe: Callable[..., str],
    record_until_silence: Callable[..., Any],
    voice_mode: bool,
    confirm_callback: Callable[[str], bool] | None = None,
) -> None:
    """Provide speech callbacks without coupling this module to the CLI."""
    global _speak, _transcribe, _record_until_silence, _voice_mode
    global _confirm_callback
    _speak = speak
    _transcribe = transcribe
    _record_until_silence = record_until_silence
    _voice_mode = voice_mode
    _confirm_callback = confirm_callback


_pw = None
_context = None
_page = None

BROWSER_STATE_FILE = Path(__file__).resolve().parent / ".browser_state.json"
MAX_RECENT_TABS = 3


def _load_browser_state() -> dict[str, Any]:
    try:
        with BROWSER_STATE_FILE.open("r", encoding="utf-8") as state_file:
            state = json.load(state_file)
            return state if isinstance(state, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_browser_state(state: dict[str, Any]) -> None:
    try:
        BROWSER_STATE_FILE.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


def _remember_tab(url: str, title: str = "") -> None:
    if not url or not url.startswith(("http://", "https://")):
        return
    state = _load_browser_state()
    recent = state.get("recent_tabs", [])
    if not isinstance(recent, list):
        recent = []
    recent = [item for item in recent if not (
        isinstance(item, dict) and item.get("url") == url
    )]
    recent.insert(0, {"url": url, "title": title or url})
    state["recent_tabs"] = recent[:MAX_RECENT_TABS]
    if "youtube.com/results" in url:
        state["last_youtube_search"] = url
    _save_browser_state(state)


def _find_existing_page(url_fragment: str = ""):
    if _context is None:
        return None
    try:
        pages = list(_context.pages)
    except Exception:
        return None
    for page in pages:
        try:
            if not page.is_closed() and (not url_fragment or url_fragment in page.url):
                return page
        except Exception:
            continue
    return None


def _find_or_create_recent_page(url_fragment: str = "", fallback_url: str = ""):
    page = _find_existing_page(url_fragment)
    if page is not None:
        return page
    page = _get_page()
    if fallback_url:
        page.goto(fallback_url, wait_until="domcontentloaded", timeout=15000)
    return page


def _restore_recent_tabs() -> None:
    state = _load_browser_state()
    recent = state.get("recent_tabs", [])
    if not isinstance(recent, list):
        return
    try:
        page = _get_page()
        existing_urls = {open_page.url for open_page in _context.pages}
        restored = 0
        for item in recent[:MAX_RECENT_TABS]:
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                continue
            if url in existing_urls:
                continue
            try:
                if restored == 0 and len(_context.pages) == 1:
                    page.goto(url, wait_until="domcontentloaded", timeout=15000)
                    _remember_tab(url, page.title())
                else:
                    restored_page = _context.new_page()
                    restored_page.goto(url, wait_until="domcontentloaded", timeout=15000)
                    _remember_tab(url, restored_page.title())
            except Exception:
                continue
            restored += 1
    except Exception:
        return


def _chrome_path() -> str:
    env = os.getenv("CHROME_PATH")
    if env:
        return env
    if OS == "Windows":
        for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(var)
            if base:
                path = os.path.join(
                    base, "Google", "Chrome", "Application", "chrome.exe"
                )
                if os.path.exists(path):
                    return path
    elif OS == "Darwin":
        return "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    else:
        found = shutil.which("google-chrome") or shutil.which("chromium")
        if found:
            return found
    raise RuntimeError("Chrome not found. Set CHROME_PATH in .env")


def _port_open() -> bool:
    import socket

    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", CDP_PORT)) == 0


def _wait_for_browser_port(timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _port_open():
            return True
        time.sleep(0.25)
    return _port_open()


def _launch_controlled_chrome(url: str) -> None:
    subprocess.Popen(
        [
            _chrome_path(),
            f"--remote-debugging-port={CDP_PORT}",
            f"--user-data-dir={PROFILE_DIR}",
            f"--profile-directory={_last_used_chrome_profile()}",
            "--no-first-run",
            "--no-default-browser-check",
            url,
        ]
    )


def _navigate_existing_youtube_window(url: str) -> bool:
    if OS != "Windows":
        return False
    try:
        import win32gui
    except ImportError:
        return False

    windows: list[tuple[int, str]] = []

    def enum_windows(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            title = win32gui.GetWindowText(hwnd)
            if "chrome" in title.lower() or "youtube" in title.lower():
                windows.append((hwnd, title))

    win32gui.EnumWindows(enum_windows, None)
    if not windows:
        return False

    youtube_window = next(
        (window for window in windows if "youtube" in window[1].lower()),
        None,
    )
    foreground = win32gui.GetForegroundWindow()
    target = youtube_window or next(
        (window for window in windows if window[0] == foreground),
        windows[0],
    )
    hwnd, title = target
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, 9)
    win32gui.SetForegroundWindow(hwnd)

    if "youtube" not in title.lower():
        pyautogui.hotkey("ctrl", "shift", "a")
        pyautogui.write("YouTube", interval=0.001)
        pyautogui.press("down")
        pyautogui.press("enter")
        for _ in range(10):
            time.sleep(0.2)
            if "youtube" in win32gui.GetWindowText(hwnd).lower():
                break
        else:
            pyautogui.press("esc")
            return False

    pyautogui.hotkey("ctrl", "l")
    pyautogui.write(url, interval=0.001)
    pyautogui.press("enter")
    return True


def _get_page():
    """Attach to the user's normal Chrome profile through the CDP port."""
    global _pw, _context, _page
    if _page is not None:
        try:
            if not _page.is_closed():
                _page.evaluate("1")
                return _page
        except Exception:
            pass
        _page = None

    from playwright.sync_api import sync_playwright

    if _pw is None:
        _pw = sync_playwright().start()
    if not _port_open():
        profile_directory = _last_used_chrome_profile()
        subprocess.Popen(
            [
                _chrome_path(),
                f"--remote-debugging-port={CDP_PORT}",
                f"--user-data-dir={PROFILE_DIR}",
                f"--profile-directory={profile_directory}",
                "--no-first-run",
                "--no-default-browser-check",
            ]
        )
        for _ in range(40):
            if _port_open():
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("Chrome did not start.")
    browser = _pw.chromium.connect_over_cdp(f"http://127.0.0.1:{CDP_PORT}")
    _context = browser.contexts[0]
    _page = _context.pages[0] if _context.pages else _context.new_page()
    return _page


def shutdown_browser() -> None:
    """Stop Playwright without closing the user's Chrome window."""
    global _pw, _context, _page
    if _pw:
        _pw.stop()
    _pw = _context = _page = None


def _reset_browser() -> None:
    global _context, _page
    _context = _page = None


def _retry_if_closed(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as error:
            message = str(error).lower()
            if any(word in message for word in ("closed", "disconnected", "target")):
                _reset_browser()
                return func(*args, **kwargs)
            raise

    return wrapper


def _first_youtube_watch_url(search_query: str) -> str:
    import urllib.request

    search_url = (
        "https://www.youtube.com/results?search_query="
        + urllib.parse.quote(search_query)
    )
    with urllib.request.urlopen(search_url, timeout=15) as response:
        html = response.read().decode("utf-8", "ignore")
    video_ids = list(dict.fromkeys(
        re.findall(r"/watch\?v=([A-Za-z0-9_-]{11})", html)
    ))
    if not video_ids:
        return ""
    return "https://www.youtube.com/watch?v=" + video_ids[0]


def _youtube_watch_url(search_query: str, result_index: int = 0) -> str:
    import urllib.request

    search_url = (
        "https://www.youtube.com/results?search_query="
        + urllib.parse.quote(search_query)
    )
    with urllib.request.urlopen(search_url, timeout=15) as response:
        html = response.read().decode("utf-8", "ignore")
    video_ids = list(dict.fromkeys(
        re.findall(r"/watch\?v=([A-Za-z0-9_-]{11})", html)
    ))
    if result_index < 0 or result_index >= len(video_ids):
        return ""
    return "https://www.youtube.com/watch?v=" + video_ids[result_index]


@_retry_if_closed
def search_youtube(query: str) -> str:
    clean_query = query.strip().rstrip(".!? ")
    if not clean_query:
        return "Tell me what to search for on YouTube."

    search_url = (
        "https://www.youtube.com/results?search_query="
        + urllib.parse.quote(clean_query)
    )
    if OS == "Windows":
        if _port_open():
            try:
                page = _find_existing_page("youtube.com") or _get_page()
                page.bring_to_front()
                page.goto(search_url, wait_until="commit", timeout=5000)
                _remember_tab(page.url, page.title())
                return f"Searched YouTube for {clean_query}. The search results are open."
            except Exception:
                pass
        if _navigate_existing_youtube_window(search_url):
            _remember_tab(search_url)
            return f"Searched YouTube for {clean_query}. The search results are open."

        if _wait_for_browser_port():
            try:
                page = _find_existing_page("youtube.com") or _get_page()
                page.bring_to_front()
                page.goto(search_url, wait_until="commit", timeout=5000)
                _remember_tab(page.url, page.title())
                return f"Searched YouTube for {clean_query}. The search results are open."
            except Exception:
                pass
        _launch_controlled_chrome(search_url)
    else:
        subprocess.Popen([_chrome_path(), search_url])
    _remember_tab(search_url)
    return f"Searched YouTube for {clean_query}. The search results are open."


@_retry_if_closed
def play_youtube(song: str) -> str:
    ordinal_match = re.match(
        r"^__youtube_result__(\d+)__$",
        song.strip().lower(),
    )
    if ordinal_match:
        state = _load_browser_state()
        last_search = state.get("last_youtube_search")
        if isinstance(last_search, str) and "youtube.com/results" in last_search:
            query = urllib.parse.parse_qs(
                urllib.parse.urlparse(last_search).query
            ).get("search_query", [""])[0]
        else:
            query = ""
        if not query:
            return "Search for YouTube videos first."
        result_index = int(ordinal_match.group(1)) - 1
        watch_url = _youtube_watch_url(query, result_index)
        if not watch_url:
            return f"I could not find video number {result_index + 1}."
        subprocess.Popen([_chrome_path(), watch_url])
        _remember_tab(watch_url)
        return f"Opened YouTube video number {result_index + 1}."

    if song.strip().lower() in {
        "__first_youtube_result__",
        "first video",
        "top video",
        "first result",
        "top result",
    }:
        try:
            state = _load_browser_state()
            last_search = state.get("last_youtube_search")
            if isinstance(last_search, str) and "youtube.com/results" in last_search:
                query = urllib.parse.parse_qs(
                    urllib.parse.urlparse(last_search).query
                ).get("search_query", [""])[0]
            else:
                query = ""

            if query:
                watch_url = _first_youtube_watch_url(query)
                if watch_url:
                    subprocess.Popen([_chrome_path(), watch_url])
                    _remember_tab(watch_url)
                    return "Opened and started the first YouTube result."

            page = _find_or_create_recent_page(
                "youtube.com",
                "https://www.youtube.com",
            )
            page.bring_to_front()
            if isinstance(last_search, str) and "youtube.com/results" in last_search:
                page.goto(last_search, wait_until="domcontentloaded", timeout=15000)
            page.wait_for_selector(
                "ytd-video-renderer a#video-title, ytd-rich-item-renderer a#video-title",
                timeout=15000,
            )
            title_locator = page.locator(
                "ytd-video-renderer a#video-title, ytd-rich-item-renderer a#video-title"
            ).first
            title_locator.click()
            page.wait_for_selector("video", timeout=15000)
            page.evaluate("document.querySelector('video')?.play()")
            _remember_tab(page.url, page.title())
            return "Opened the first YouTube result."
        except Exception as error:
            return f"Could not open the first YouTube result: {error}"

    search_url = (
        "https://www.youtube.com/results?search_query="
        + urllib.parse.quote(song)
    )
    if OS == "Windows":
        if _port_open():
            try:
                page = _find_existing_page("youtube.com") or _get_page()
                page.bring_to_front()
                page.goto(search_url, wait_until="commit", timeout=5000)
                result_selector = (
                    "ytd-video-renderer a#video-title, "
                    "ytd-rich-item-renderer a#video-title"
                )
                page.wait_for_selector(result_selector, timeout=5000)
                page.locator(result_selector).first.click(timeout=3000)
                page.wait_for_selector("video", timeout=3000)
                page.evaluate("document.querySelector('video')?.play()")
                _remember_tab(page.url, page.title())
                return f"Playing {song} on YouTube."
            except Exception:
                pass
        try:
            watch_url = _first_youtube_watch_url(song)
            if watch_url:
                playback_url = watch_url + "&autoplay=1"
                if not _navigate_existing_youtube_window(playback_url):
                    _launch_controlled_chrome(playback_url)
                _remember_tab(playback_url)
                return f"Opened and started the first YouTube result for {song}."
        except Exception:
            pass
        _remember_tab(search_url)
        return f"Opened YouTube and searched for {song}."

    page = _get_page()
    page.goto(
        "https://www.youtube.com/results?search_query="
        + urllib.parse.quote(song)
    )
    page.wait_for_selector("ytd-video-renderer a#video-title", timeout=15000)
    page.locator("ytd-video-renderer a#video-title").first.click()
    for _ in range(8):
        time.sleep(1)
        skip = page.locator(".ytp-skip-ad-button, .ytp-ad-skip-button-modern")
        if skip.count() > 0:
            try:
                skip.first.click(timeout=1000)
                break
            except Exception:
                pass
    return f"Playing {song} on YouTube."


@_retry_if_closed
def youtube_control(action: str, count: int = 1) -> str:
    if count < 1 or count > 100:
        return "Choose a repeat count from 1 to 100."
    keys = {
        "pause": "k",
        "play": "k",
        "mute": "m",
        "unmute": "m",
        "fullscreen": "f",
        "forward": "l",
        "back": "j",
        "next": "Shift+n",
        "scroll_down": "pagedown",
        "scroll_up": "pageup",
        "top": "home",
        "bottom": "end",
    }
    if action not in keys:
        return f"I don't know the action {action}."
    if OS == "Windows" and not _port_open():
        try:
            chrome_hwnd = None
            chrome_rect = None
            try:
                import win32gui

                def enum_chrome(hwnd, _):
                    nonlocal chrome_hwnd, chrome_rect
                    if not win32gui.IsWindowVisible(hwnd):
                        return True
                    title = win32gui.GetWindowText(hwnd).lower()
                    if "chrome" in title or "youtube" in title:
                        chrome_hwnd = hwnd
                        chrome_rect = win32gui.GetWindowRect(hwnd)
                        return False
                    return True

                win32gui.EnumWindows(enum_chrome, None)
            except Exception:
                pass

            if chrome_hwnd:
                try:
                    import win32gui
                    if win32gui.IsIconic(chrome_hwnd):
                        win32gui.ShowWindow(chrome_hwnd, 9)
                    win32gui.SetForegroundWindow(chrome_hwnd)
                    time.sleep(0.15)
                except Exception:
                    pass

            if action in {"pause", "play"}:
                pyautogui.press("k")
            elif action in {"mute", "unmute"}:
                pyautogui.press("m")
            elif action == "fullscreen":
                pyautogui.press("f")
            elif action == "forward":
                for _ in range(count):
                    pyautogui.press("l")
            elif action == "back":
                for _ in range(count):
                    pyautogui.press("j")
            elif action == "next":
                pyautogui.hotkey("shift", "n")
            elif action in {"scroll_down", "scroll_up"}:
                if chrome_rect:
                    left, top, right, bottom = chrome_rect
                    pyautogui.moveTo(
                        max(0, (left + right) // 2),
                        max(0, (top + bottom) // 2),
                    )
                pyautogui.scroll(-700 if action == "scroll_down" else 700)
            elif action == "top":
                pyautogui.press("home")
            elif action == "bottom":
                pyautogui.press("end")
            return f"Done: {action}."
        except Exception as error:
            return f"Could not control YouTube: {error}"
    try:
        page = _find_existing_page("youtube.com")
        if page is None:
            page = _get_page()
        if "youtube.com" in page.url:
            if action in {"forward", "back"}:
                seeked = page.evaluate(
                    """({direction, count}) => {
                        const video = document.querySelector("video");
                        if (!video) return false;
                        video.currentTime = Math.max(
                            0,
                            video.currentTime + direction * 10 * count
                        );
                        return true;
                    }""",
                    {
                        "direction": 1 if action == "forward" else -1,
                        "count": count,
                    },
                )
                if seeked is False:
                    return "No YouTube video is available to seek."
            elif action == "pause" or action == "play":
                player = page.locator("video")
                if player.count() > 0:
                    if action == "pause":
                        page.evaluate("document.querySelector('video')?.pause()")
                    else:
                        page.evaluate("document.querySelector('video')?.play()")
                else:
                    page.keyboard.press(keys[action])
            else:
                page.keyboard.press(keys[action])
        else:
            page.goto("https://www.youtube.com")
            page.keyboard.press(keys[action])
    except Exception as error:
        return f"Could not control YouTube: {error}"
    return f"Done: {action}."


def set_brightness(action: str, count: int = 1) -> str:
    if action not in {"up", "down"}:
        return "I can increase or decrease laptop brightness."
    if count < 1 or count > 100:
        return "Choose a brightness step count from 1 to 100."
    if OS != "Windows":
        return "Laptop brightness control is only available on Windows."

    direction = 1 if action == "up" else -1
    script = f"""
$ErrorActionPreference = 'Stop'
$monitor = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1
$methods = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | Select-Object -First 1
if ($null -eq $monitor -or $null -eq $methods) {{ throw 'No compatible laptop display was found.' }}
$target = [Math]::Max(0, [Math]::Min(100, [int]$monitor.CurrentBrightness + ({direction} * 10 * {count})))
Invoke-CimMethod -InputObject $methods -MethodName WmiSetBrightness -Arguments @{{ Timeout = 1; Brightness = [byte]$target }} | Out-Null
Write-Output $target
"""
    try:
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"Could not change laptop brightness: {error}"
    if result.returncode != 0:
        error = result.stderr.strip() or "Windows could not set the display brightness."
        return f"Could not change laptop brightness: {error}"
    try:
        brightness = int(result.stdout.strip())
    except ValueError:
        return "Could not change laptop brightness: Windows returned an invalid brightness level."
    return f"Laptop brightness set to {brightness}%."


@_retry_if_closed
def web_search(query: str) -> str:
    search_url = "https://www.google.com/search?q=" + urllib.parse.quote(query)
    if OS == "Windows":
        if _port_open():
            try:
                page = _get_page()
                page.goto(search_url, wait_until="domcontentloaded", timeout=15000)
                _remember_tab(page.url, page.title())
                return f"Searched for {query}."
            except Exception:
                pass
        subprocess.Popen(
            [
                _chrome_path(),
                f"--remote-debugging-port={CDP_PORT}",
                f"--user-data-dir={PROFILE_DIR}",
                f"--profile-directory={_last_used_chrome_profile()}",
                "--no-first-run",
                "--no-default-browser-check",
                search_url,
            ]
        )
        _remember_tab(search_url)
        return f"Searched for {query}."
    _get_page().goto(search_url, wait_until="domcontentloaded", timeout=15000)
    return f"Searched for {query}."


def open_app(name: str) -> str:
    global _recent_app
    try:
        normalized_name = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
        if normalized_name in {"notepad", "text editor"}:
            if _focus_notepad():
                _recent_app = "notepad"
                return "Opened Notepad."
            result = subprocess.run(
                ["cmd", "/c", "start", "", "notepad.exe"],
                capture_output=True,
            )
            for _ in range(20):
                time.sleep(0.25)
                if _focus_notepad():
                    _recent_app = "notepad"
                    return "Opened Notepad."
            _recent_app = "notepad"
            return "Opened Notepad." if result.returncode == 0 else "Could not open Notepad."
        website_urls = {
            "whatsapp": "https://web.whatsapp.com",
            "whatsapp web": "https://web.whatsapp.com",
            "gmail": "https://mail.google.com",
            "google": "https://www.google.com",
            "youtube": "https://www.youtube.com",
            "you tube": "https://www.youtube.com",
            "facebook": "https://www.facebook.com",
            "instagram": "https://www.instagram.com",
            "twitter": "https://x.com",
            "x": "https://x.com",
        }
        if normalized_name in website_urls:
            url = website_urls[normalized_name]
            is_youtube = normalized_name in {"youtube", "you tube"}
            if OS == "Windows" and is_youtube:
                if _port_open():
                    try:
                        page = _find_existing_page("youtube.com") or _get_page()
                        page.bring_to_front()
                        page.goto(url, wait_until="commit", timeout=5000)
                        _remember_tab(page.url, page.title())
                        return f"Opened {normalized_name.title()}."
                    except Exception:
                        pass
                if _navigate_existing_youtube_window(url):
                    _remember_tab(url)
                    return f"Opened {normalized_name.title()}."

                _launch_controlled_chrome(url)
                _remember_tab(url)
                return f"Opened {normalized_name.title()}."

            if OS == "Windows" and _port_open():
                try:
                    page = _find_existing_page()
                    if page is None:
                        page = _get_page()
                    page.bring_to_front()
                    page.goto(url, wait_until="domcontentloaded", timeout=15000)
                    _remember_tab(page.url, page.title())
                    return f"Opened {normalized_name.title()}."
                except Exception:
                    pass
            subprocess.Popen([
                _chrome_path(),
                f"--remote-debugging-port={CDP_PORT}",
                f"--user-data-dir={PROFILE_DIR}",
                f"--profile-directory={_last_used_chrome_profile()}",
                "--no-first-run",
                "--no-default-browser-check",
                url,
            ])
            _remember_tab(url)
            return f"Opened {normalized_name.title()}."
        if normalized_name in {"chrome", "google chrome"}:
            if _port_open():
                try:
                    page = _get_page()
                    page.bring_to_front()
                    _restore_recent_tabs()
                    return "Chrome is already open with your recent account."
                except Exception:
                    pass
            subprocess.Popen(
                [
                    _chrome_path(),
                    f"--remote-debugging-port={CDP_PORT}",
                    f"--user-data-dir={PROFILE_DIR}",
                    f"--profile-directory={_last_used_chrome_profile()}",
                    "--no-first-run",
                    "--no-default-browser-check",
                ]
            )
            for _ in range(40):
                if _port_open():
                    _restore_recent_tabs()
                    break
                time.sleep(0.5)
            return "Opened Chrome with your most recently used Google account."
        if OS == "Darwin":
            if subprocess.run(["open", "-a", name], capture_output=True).returncode == 0:
                return f"Opened {name}."
        elif OS == "Windows":
            try:
                powershell = subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        "Get-StartApps | ConvertTo-Json -Compress",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=8,
                )
                apps = json.loads(powershell.stdout or "[]")
                if isinstance(apps, dict):
                    apps = [apps]
                query = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
                app_match = next(
                    (
                        app for app in apps
                        if query
                        in re.sub(
                            r"[^a-z0-9]+",
                            " ",
                            str(app.get("Name", "")).lower(),
                        ).strip()
                    ),
                    None,
                )
                if app_match:
                    app_id = app_match["AppID"]
                    subprocess.Popen(
                        ["cmd", "/c", "start", "", f"shell:AppsFolder\\{app_id}"]
                    )
                    return f"Opened {app_match['Name']}."
            except Exception:
                pass
            direct = subprocess.run(
                ["cmd", "/c", "start", "", name],
                capture_output=True,
            )
            if direct.returncode == 0:
                return f"Opened {name}."
            pyautogui.press("win")
            time.sleep(0.6)
            pyautogui.write(name, interval=0.04)
            time.sleep(0.8)
            pyautogui.press("enter")
            return f"Opened {name}."
        else:
            executable = shutil.which(name.lower())
            if executable:
                subprocess.Popen([executable])
                return f"Opened {name}."
    except Exception as error:
        return f"Could not open {name}: {error}"
    return f"I couldn't find an app called {name}."


def get_time() -> str:
    return datetime.datetime.now().strftime("It's %I:%M %p on %A, %d %B.")


def confirm(question: str) -> bool:
    """Ask yes/no before an operation that can change the computer."""
    if _confirm_callback is not None:
        return bool(_confirm_callback(question))
    if _speak is None:
        raise RuntimeError("Tools are not configured with a speech callback.")
    _speak(question)
    try:
        if _voice_mode:
            if _transcribe is None or _record_until_silence is None:
                raise RuntimeError("Voice callbacks are not configured.")
            answer = _transcribe(
                _record_until_silence(max_seconds=6)
            ).lower()
            print(f"You: {answer}")
        else:
            answer = input("(yes/no) ").lower()
    except Exception:
        return False
    if re.search(r"\b(no|nope|don't|dont|stop|cancel|wait)\b", answer):
        return False
    return bool(
        re.search(
            r"\b(yes|yeah|yep|yup|sure|ok|okay|go ahead|do it|confirm)\b",
            answer,
        )
    )


_HOME = Path.home()
_FOLDERS = {
    name: (
        [_HOME / "OneDrive" / name, _HOME / name]
        if name == "Documents"
        else [_HOME / name, _HOME / "OneDrive" / name]
    )
    for name in (
        "Desktop",
        "Documents",
        "Downloads",
        "Pictures",
        "Music",
        "Videos",
    )
}


def _find_file(query: str, limit: int = 1) -> list[str]:
    hits = []
    for paths in _FOLDERS.values():
        for base in paths:
            if not base.exists():
                continue
            for root, dirs, files in os.walk(base):
                dirs[:] = [
                    directory
                    for directory in dirs
                    if not directory.startswith(".")
                    and directory not in ("node_modules", "__pycache__")
                ]
                if len(Path(root).relative_to(base).parts) > 4:
                    dirs[:] = []
                    continue
                for filename in files:
                    if query.lower() in filename.lower():
                        hits.append(os.path.join(root, filename))
                        if len(hits) >= limit:
                            return hits
    return hits


def _open_path(path: str) -> None:
    if OS == "Windows":
        os.startfile(path)
    elif OS == "Darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def open_file(name: str) -> str:
    global _active_folder
    clean_name = name.strip().strip("\"'")
    if os.path.isabs(clean_name):
        path = Path(clean_name)
        if path.is_file():
            _open_path(str(path))
            _active_folder = path.parent
            return f"Opened {path.name}."
        return f"I couldn't find the file at {clean_name}."
    hits = []
    if _active_folder is not None and _active_folder.exists():
        query = name.lower().replace("_", " ").replace("-", " ")
        for root, dirs, files in os.walk(_active_folder):
            dirs[:] = [directory for directory in dirs if not directory.startswith(".")]
            for filename in files:
                normalized = filename.lower().replace("_", " ").replace("-", " ")
                if query in normalized or filename.lower() in query:
                    hits.append(os.path.join(root, filename))
                    if len(hits) >= 1:
                        break
            if hits:
                break
    if not hits:
        hits = _find_file(name)
    if not hits:
        return f"I couldn't find a file named {name}."
    _open_path(hits[0])
    return f"Opened {os.path.basename(hits[0])}."


def open_folder(name: str) -> str:
    global _active_folder
    clean_name = name.strip().strip("\"'")
    if os.path.isabs(clean_name):
        path = Path(clean_name)
        if path.is_dir():
            _open_path(str(path))
            _active_folder = path
            return f"Opened {path.name or str(path)}."
        return f"I couldn't find the folder at {clean_name}."
    if _active_folder is not None and _active_folder.exists():
        direct = _active_folder / clean_name
        if direct.is_dir():
            _open_path(str(direct))
            _active_folder = direct
            return f"Opened {direct.name}."
        query = clean_name.lower().replace("_", " ").replace("-", " ")
        for entry in _active_folder.iterdir():
            normalized = entry.name.lower().replace("_", " ").replace("-", " ")
            if entry.is_dir() and (query in normalized or normalized in query):
                _open_path(str(entry))
                _active_folder = entry
                return f"Opened {entry.name}."
    key = clean_name.capitalize()
    for path in _FOLDERS.get(key, []):
        if path.exists():
            _open_path(str(path))
            _active_folder = path
            return f"Opened your {key} folder."
    if os.path.isabs(name):
        path = Path(name)
        if path.exists():
            _open_path(str(path))
            _active_folder = path if path.is_dir() else path.parent
            return f"Opened {path.name or str(path)}."
    query = name.strip().rstrip("\\/")
    candidates = [
        _HOME / query,
        _HOME / "OneDrive" / query,
    ]
    for path in candidates:
        if path.exists():
            _open_path(str(path))
            _active_folder = path
            return f"Opened {path.name or name}."
    return f"I don't know a folder called {name}."


def close_app(name: str) -> str:
    try:
        if OS == "Windows":
            normalized = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
            executable_names = {
                "chrome": "chrome.exe",
                "google chrome": "chrome.exe",
                "notepad": "notepad.exe",
                "calculator": "CalculatorApp.exe",
                "code": "Code.exe",
                "visual studio code": "Code.exe",
                "youtube": "chrome.exe",
            }
            executable = executable_names.get(normalized, name)
            if not executable.lower().endswith(".exe"):
                executable += ".exe"
            result = subprocess.run(["taskkill", "/IM", executable], capture_output=True)
        elif OS == "Darwin":
            result = subprocess.run(
                ["osascript", "-e", f'quit app "{name}"'], capture_output=True
            )
        else:
            result = subprocess.run(["pkill", "-f", name], capture_output=True)
        return f"Closed {name}." if result.returncode == 0 else f"I couldn't close {name}."
    except Exception as error:
        return f"Could not close {name}: {error}"


def set_volume(action: str) -> str:
    key = {"up": "volumeup", "down": "volumedown", "mute": "volumemute", "unmute": "volumemute"}.get(action)
    if not key:
        return "I can do up, down, mute or unmute."
    for _ in range(1 if action == "mute" else 5):
        pyautogui.press(key)
    return f"Volume {action}."


def type_text(text: str) -> str:
    if _recent_app == "notepad":
        _focus_notepad()
    time.sleep(1)
    pyautogui.write(text, interval=0.02)
    return "Typed it."


def save_file(filename: str) -> str:
    clean_name = os.path.basename(filename.strip().strip("\"'")).strip()
    if not clean_name:
        return "I need a file name."
    if "." not in clean_name:
        clean_name += ".txt"
    documents = next(
        (str(path) for path in _FOLDERS["Documents"] if path.exists()),
        str(_HOME),
    )
    os.makedirs(documents, exist_ok=True)

    if OS == "Windows" and _recent_app == "notepad":
        _focus_notepad()
        pyautogui.hotkey("ctrl", "shift", "s")
        time.sleep(1)
        pyautogui.hotkey("ctrl", "l")
        time.sleep(0.2)
        pyautogui.write(documents, interval=0.02)
        pyautogui.press("enter")
        time.sleep(0.8)
        pyautogui.hotkey("alt", "n")
        time.sleep(0.2)
        pyautogui.hotkey("ctrl", "a")
        pyautogui.write(clean_name, interval=0.02)
        pyautogui.press("enter")
        time.sleep(0.8)
        return f"Saved the file as {clean_name}."
    return f"I couldn't save the file. Open Notepad first."


def clear_text() -> str:
    if _recent_app == "notepad":
        _focus_notepad()
        time.sleep(0.3)
        pyautogui.hotkey("ctrl", "a")
        pyautogui.press("backspace")
        return "Cleared the text in Notepad."
    return "Open Notepad first."


def scroll_page(action: str) -> str:
    action = action.lower().strip()
    if action in {"down", "up"}:
        if OS == "Windows":
            try:
                import win32gui

                scope = get_active_folder()
                folder_name = scope["name"]
                explorer_hwnd = None

                def find_explorer(hwnd, _):
                    nonlocal explorer_hwnd
                    if not win32gui.IsWindowVisible(hwnd):
                        return
                    title = win32gui.GetWindowText(hwnd)
                    if folder_name and folder_name.lower() in title.lower():
                        explorer_hwnd = hwnd

                win32gui.EnumWindows(find_explorer, None)
                if explorer_hwnd is not None:
                    rect = win32gui.GetWindowRect(explorer_hwnd)
                    try:
                        win32gui.SetForegroundWindow(explorer_hwnd)
                    except Exception:
                        pass
                    pyautogui.moveTo(
                        max(0, (rect[0] + rect[2]) // 2),
                        max(0, (rect[1] + rect[3]) // 2),
                    )
                    time.sleep(0.15)
                else:
                    foreground = win32gui.GetForegroundWindow()
                    if foreground:
                        rect = win32gui.GetWindowRect(foreground)
                        pyautogui.moveTo(
                            max(0, (rect[0] + rect[2]) // 2),
                            max(0, (rect[1] + rect[3]) // 2),
                        )
                        time.sleep(0.15)
            except Exception:
                pass

    if action == "down":
        for _ in range(2):
            pyautogui.scroll(-220)
            time.sleep(0.18)
    elif action == "up":
        for _ in range(2):
            pyautogui.scroll(220)
            time.sleep(0.18)
    elif action == "top":
        pyautogui.press("home")
    elif action == "bottom":
        pyautogui.press("end")
    else:
        return f"I don't know the scroll action {action}."
    return f"Scrolled {action}."


def get_active_folder() -> dict[str, str | None]:
    if _active_folder is not None and _active_folder.exists():
        return {"name": _active_folder.name, "path": str(_active_folder)}
    return {"name": None, "path": None}


def explorer_back() -> str:
    global _active_folder
    if OS == "Windows":
        try:
            import win32gui

            scope = get_active_folder()
            folder_name = scope["name"]
            explorer_hwnd = None

            def find_explorer(hwnd, _):
                nonlocal explorer_hwnd
                if not win32gui.IsWindowVisible(hwnd):
                    return
                title = win32gui.GetWindowText(hwnd)
                if folder_name and folder_name.lower() in title.lower():
                    explorer_hwnd = hwnd

            win32gui.EnumWindows(find_explorer, None)
            if explorer_hwnd is not None:
                win32gui.ShowWindow(explorer_hwnd, 9)
                try:
                    win32gui.SetForegroundWindow(explorer_hwnd)
                except Exception:
                    pass
                time.sleep(0.2)
            pyautogui.hotkey("alt", "left")
            time.sleep(0.3)

            if _active_folder is not None:
                parent = _active_folder.parent
                if parent.exists():
                    _active_folder = parent
            return f"Went back from {_active_folder.name if _active_folder else 'the folder'}."
        except Exception as error:
            return f"Could not go back: {error}"
    pyautogui.hotkey("alt", "left")
    return "Went back."


def explorer_forward() -> str:
    if OS == "Windows":
        try:
            import win32gui

            explorer_hwnds: list[int] = []

            def find_explorer(hwnd, _):
                if win32gui.IsWindowVisible(hwnd):
                    title = win32gui.GetWindowText(hwnd)
                    if "explorer" in title.lower() or "\\" in title:
                        explorer_hwnds.append(hwnd)

            win32gui.EnumWindows(find_explorer, None)
            if explorer_hwnds:
                hwnd = explorer_hwnds[-1]
                win32gui.ShowWindow(hwnd, 9)
                try:
                    win32gui.SetForegroundWindow(hwnd)
                except Exception:
                    pass
                time.sleep(0.2)
            pyautogui.hotkey("alt", "right")
            return "Went forward."
        except Exception as error:
            return f"Could not go forward: {error}"
    pyautogui.hotkey("alt", "right")
    return "Went forward."


def search_in_explorer(query: str) -> str:
    global _last_explorer_query
    clean_query = re.sub(
        r"^(?:the\s+)?(?:file|folder)\s+",
        "",
        query,
        flags=re.IGNORECASE,
    ).strip()
    if not clean_query:
        return "Tell me what to search for."
    _last_explorer_query = clean_query
    if OS != "Windows":
        return "Explorer search is only available on Windows."
    try:
        import win32gui

        scope = get_active_folder()
        target_name = scope["name"]
        explorer_hwnd = None

        def find_explorer(hwnd, _):
            nonlocal explorer_hwnd
            if not win32gui.IsWindowVisible(hwnd):
                return
            title = win32gui.GetWindowText(hwnd)
            if "explorer.exe" in (win32gui.GetWindowModuleFileName(hwnd) if hasattr(win32gui, "GetWindowModuleFileName") else "").lower():
                if target_name and target_name.lower() in title.lower():
                    explorer_hwnd = hwnd
            elif target_name and target_name.lower() in title.lower():
                explorer_hwnd = hwnd

        win32gui.EnumWindows(find_explorer, None)
        if explorer_hwnd is not None:
            win32gui.ShowWindow(explorer_hwnd, 9)
            try:
                win32gui.SetForegroundWindow(explorer_hwnd)
            except Exception:
                pass
            time.sleep(0.25)

        pyautogui.hotkey("ctrl", "e")
        time.sleep(0.25)
        pyautogui.hotkey("ctrl", "a")
        pyautogui.write(clean_query, interval=0.03)
        pyautogui.press("enter")
        return f"Searching in {target_name or 'the open folder'} for {clean_query}."
    except Exception as error:
        return f"Could not search in Explorer: {error}"


def open_visible_search_result(position: str) -> str:
    clean_position = position.lower().strip()
    words = {
        "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
        "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
    }
    if clean_position.isdigit():
        index = int(clean_position)
    else:
        index = words.get(clean_position, 0)
    if index < 1 or index > 10:
        return "Choose an item from first through tenth."
    if _last_explorer_query:
        scope = get_active_folder()
        search_root = (
            Path(scope["path"])
            if scope["path"] and Path(scope["path"]).exists()
            else next(
                (path for path in _FOLDERS["Documents"] if path.exists()),
                Path.home(),
            )
        )
        terms = [
            term
            for term in re.split(r"[\s_-]+", _last_explorer_query.lower())
            if term
        ]
        matches: list[Path] = []
        try:
            for root, dirs, files in os.walk(search_root):
                dirs[:] = [
                    directory for directory in dirs
                    if not directory.startswith(".")
                    and directory not in {"node_modules", "__pycache__", ".git", "venv"}
                ]
                for name in dirs + files:
                    path = Path(root) / name
                    normalized = re.sub(r"[\s_-]+", " ", path.name.lower())
                    if all(term in normalized for term in terms):
                        matches.append(path)
            matches.sort(
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
        except Exception as error:
            return f"Could not resolve the search result: {error}"
        matches = list(dict.fromkeys(matches))[:10]
        if index <= len(matches):
            target = matches[index - 1]
            if target.is_dir():
                return open_folder(str(target))
            _open_path(str(target))
            return f"Opened {target.name}."
    if OS != "Windows":
        return "Visible Explorer results are only available on Windows."
    try:
        import win32gui

        scope = get_active_folder()
        target_name = scope["name"]
        explorer_hwnd = None

        def find_explorer(hwnd, _):
            nonlocal explorer_hwnd
            if not win32gui.IsWindowVisible(hwnd):
                return
            title = win32gui.GetWindowText(hwnd)
            if target_name and target_name.lower() in title.lower():
                explorer_hwnd = hwnd

        win32gui.EnumWindows(find_explorer, None)
        if explorer_hwnd is not None:
            win32gui.ShowWindow(explorer_hwnd, 9)
            try:
                win32gui.SetForegroundWindow(explorer_hwnd)
            except Exception:
                pass
            time.sleep(0.25)
        else:
            pyautogui.hotkey("alt", "tab")
            time.sleep(0.2)

        pyautogui.press("escape")
        time.sleep(0.15)
        pyautogui.press("f6")
        time.sleep(0.15)
        pyautogui.press("f6")
        time.sleep(0.15)
        pyautogui.press("tab")
        time.sleep(0.15)
        pyautogui.hotkey("ctrl", "home")
        time.sleep(0.3)
        for _ in range(index - 1):
            pyautogui.press("down")
            time.sleep(0.08)
        pyautogui.press("enter")
        return f"Opened the {clean_position} visible search result."
    except Exception as error:
        return f"Could not open the visible search result: {error}"


def search_files(query: str) -> str:
    global _search_results, _last_search_query
    clean_query = re.sub(r"^(?:the\s+)?(?:file|folder)\s+", "", query, flags=re.IGNORECASE).strip()
    if not clean_query:
        return "Tell me the file or folder name to search."
    search_root = _active_folder
    if search_root is None or not search_root.exists():
        search_root = next(
            (path for path in _FOLDERS["Documents"] if path.exists()),
            None,
        )
    if search_root is None:
        return "I couldn't find the Documents folder."
    terms = [term for term in re.split(r"[\s_-]+", clean_query.lower()) if term]
    matches: list[Path] = []
    try:
        for root, dirs, files in os.walk(search_root):
            dirs[:] = [
                directory for directory in dirs
                if not directory.startswith(".")
                and directory not in {"node_modules", "__pycache__", ".git", "venv"}
            ]
            for name in dirs + files:
                path = Path(root) / name
                normalized = re.sub(r"[\s_-]+", " ", path.name.lower())
                if all(term in normalized for term in terms) and path not in matches:
                    matches.append(path)
            if len(matches) >= 10:
                break
    except Exception as error:
        return f"Could not search: {error}"
    unique_matches: dict[str, Path] = {}
    for path in matches:
        unique_matches.setdefault(path.name.lower(), path)
    _search_results = sorted(unique_matches.values(), key=lambda path: path.name.lower())[:10]
    _last_search_query = clean_query
    try:
        _search_results_file.write_text(
            json.dumps([str(path) for path in _search_results]),
            encoding="utf-8",
        )
    except Exception:
        pass
    if not _search_results:
        return f"I found no files or folders matching {clean_query}."
    lines = []
    for index, item in enumerate(_search_results, start=1):
        kind = "folder" if item.is_dir() else "file"
        lines.append(f"{index}. {item.name} ({kind}) -> {item.resolve()}")
    return (
        f"Found {len(_search_results)} result(s) for \"{clean_query}\":\n"
        + "\n".join(lines)
        + "\n\nSay \"Open first\", \"Open second\", or the result number to open an item."
    )


def open_search_result(position: str) -> str:
    global _active_folder, _search_results
    if not _search_results and _search_results_file.exists():
        try:
            saved_paths = json.loads(_search_results_file.read_text(encoding="utf-8"))
            _search_results = [Path(saved) for saved in saved_paths if Path(saved).exists()]
        except Exception:
            _search_results = []
    if not _search_results and _last_search_query:
        search_files(_last_search_query)
    words = {
        "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
        "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
    }
    index = words.get(position.lower().strip(), int(position) if position.isdigit() else 0)
    if index < 1 or index > len(_search_results):
        return "Search for a name first, or choose a result from one to ten."
    target = _search_results[index - 1]
    _open_path(str(target))
    if target.is_dir():
        _active_folder = target
    _search_results = []
    try:
        _search_results_file.unlink(missing_ok=True)
    except Exception:
        pass
    return f"Opened {target.name}."


def open_item(position: str, kind: str = "any") -> str:
    if _search_results:
        return open_search_result(position)
    if _active_folder is None or not _active_folder.exists():
        return "Open a folder first."
    words = {
        "first": 1,
        "second": 2,
        "third": 3,
        "fourth": 4,
        "fifth": 5,
        "sixth": 6,
        "seventh": 7,
        "eighth": 8,
        "ninth": 9,
        "tenth": 10,
    }
    index = words.get(position.lower().strip(), 0)
    if position.isdigit():
        index = int(position)
    if index < 1:
        return f"I don't know item number {position}."
    try:
        entries = sorted(
            (entry for entry in _active_folder.iterdir() if not entry.name.startswith(".")),
            key=lambda entry: entry.name.lower(),
        )
        if kind in {"file", "files"}:
            entries = [entry for entry in entries if entry.is_file()]
        elif kind in {"folder", "folders", "directory", "directories"}:
            entries = [entry for entry in entries if entry.is_dir()]
        if index > len(entries):
            return f"There is no {kind} number {index} in {_active_folder.name}."
        target = entries[index - 1]
        _open_path(str(target))
        return f"Opened {target.name}."
    except Exception as error:
        return f"Could not open item number {index}: {error}"


def press_keys(keys: str) -> str:
    parts = [key.strip().lower() for key in keys.split("+") if key.strip()]
    pyautogui.hotkey(*parts)
    return f"Pressed {keys}."


def take_screenshot() -> str:
    folder = next((path for path in _FOLDERS["Pictures"] if path.exists()), _HOME)
    path = folder / f"screenshot_{datetime.datetime.now():%Y%m%d_%H%M%S}.png"
    pyautogui.screenshot(str(path))
    return f"Screenshot saved in {folder.name}."


def capture_screen_image() -> tuple[bytes, int, int, int, int]:
    """Capture an in-memory screen image and remember its coordinate dimensions."""
    global _last_screen_capture_size, _last_screen_capture_at
    image = pyautogui.screenshot()
    screen_width, screen_height = image.size
    image.thumbnail((1440, 1440))
    image_width, image_height = image.size
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=70)
    _last_screen_capture_size = (
        screen_width,
        screen_height,
        image_width,
        image_height,
    )
    _last_screen_capture_at = time.time()
    return buffer.getvalue(), *_last_screen_capture_size


def click_screen(x: int, y: int, target: str) -> str:
    """Click a point identified in the latest live screenshot."""
    if os.getenv("KIRA_SCREEN_CONTEXT", "").strip().lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return "Screen-based clicking is disabled. Enable KIRA_SCREEN_CONTEXT first."
    if _last_screen_capture_size is None or time.time() - _last_screen_capture_at > 90:
        return "The screen image is missing or stale. Ask me to inspect the screen again."
    if not target.strip():
        return "I need the name of the screen target before clicking."

    screen_width, screen_height, image_width, image_height = _last_screen_capture_size
    if not (0 <= x < image_width and 0 <= y < image_height):
        return (
            f"Coordinates ({x}, {y}) are outside the latest screenshot "
            f"({image_width}x{image_height}); nothing was clicked."
        )
    screen_x = round(x * screen_width / image_width)
    screen_y = round(y * screen_height / image_height)
    if not confirm(
        f"Click {target} at screen coordinates ({screen_x}, {screen_y})?"
    ):
        return f"Okay, I didn't click {target}."
    pyautogui.moveTo(screen_x, screen_y, duration=0.15)
    pyautogui.click(screen_x, screen_y)
    return f"Clicked {target}."


def lock_screen() -> str:
    if OS == "Windows":
        import ctypes

        ctypes.windll.user32.LockWorkStation()
    elif OS == "Darwin":
        subprocess.run(["pmset", "displaysleepnow"])
    else:
        subprocess.run(["loginctl", "lock-session"])
    return "Locked."


def power(action: str) -> str:
    if action not in ("sleep", "restart", "shutdown"):
        return "I can sleep, restart or shut down."
    if not confirm(f"Do you really want me to {action} the computer?"):
        return "Okay, cancelled."
    if OS == "Windows":
        command = {
            "sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
            "restart": ["shutdown", "/r", "/t", "5"],
            "shutdown": ["shutdown", "/s", "/t", "5"],
        }[action]
    elif OS == "Darwin":
        command = {
            "sleep": ["pmset", "sleepnow"],
            "restart": ["osascript", "-e", 'tell app "System Events" to restart'],
            "shutdown": ["osascript", "-e", 'tell app "System Events" to shut down'],
        }[action]
    else:
        command = ["systemctl", {"sleep": "suspend", "restart": "reboot", "shutdown": "poweroff"}[action]]
    subprocess.Popen(command)
    return f"Doing {action}."


def run_command(command: str) -> str:
    if not confirm(f"I want to run this command: {command}. Should I go ahead?"):
        return "Okay, I didn't run it."
    try:
        result = subprocess.run(
            command, shell=True, capture_output=True, text=True, timeout=30
        )
        output = (result.stdout or result.stderr).strip().replace("\n", " ")
        return output[:200] or "Command finished."
    except Exception as error:
        return f"Command failed: {error}"


def type_password(label: str) -> str:
    try:
        import keyring

        secret = keyring.get_password(KEYRING_SERVICE, label)
    except Exception as error:
        return f"Keyring problem: {error}"
    if not secret:
        return f"I have no saved password called {label}."
    if not confirm(f"Click the password box now. Should I type the {label} password?"):
        return "Okay, I didn't type it."
    time.sleep(3)
    pyautogui.write(secret, interval=0.03)
    return f"Typed the {label} password."


@_retry_if_closed
def whatsapp_search_contact(contact: str) -> str:
    """Open WhatsApp Web and search for a chat by contact name."""
    if not _port_open():
        subprocess.Popen([
            _chrome_path(),
            f"--remote-debugging-port={CDP_PORT}",
            f"--user-data-dir={PROFILE_DIR}",
            f"--profile-directory={_last_used_chrome_profile()}",
            "--no-first-run",
            "--no-default-browser-check",
            "https://web.whatsapp.com",
        ])
        return f"Opened WhatsApp Web. Searching for {contact} after it finishes loading."

    page = _get_page()
    page.bring_to_front()
    page.goto("https://web.whatsapp.com", wait_until="domcontentloaded", timeout=15000)
    try:
        search = page.locator(
            '[data-testid="chat-list-search"], '
            '[title="Search input textbox"], '
            'div[contenteditable="true"][data-tab="3"]'
        ).first
        search.wait_for(state="visible", timeout=30000)
        search.click()
        search.fill(contact)
        time.sleep(1)
        result = page.get_by_text(contact, exact=True).first
        result.wait_for(state="visible", timeout=10000)
        result.click()
        return f"Opened the WhatsApp chat with {contact}."
    except Exception as error:
        return f"I opened WhatsApp Web, but could not find {contact}: {error}"


def whatsapp_send_message(contact: str, message: str) -> str:
    search_result = whatsapp_search_contact(contact)
    if "could not find" in search_result.lower():
        return search_result
    if not confirm(
        f"Send this WhatsApp message to {contact}: {message}"
    ):
        return f"Cancelled the WhatsApp message to {contact}."
    try:
        page = _get_page()
        compose = page.locator(
            '[data-testid="conversation-compose-box-input"], '
            'footer div[contenteditable="true"][data-tab="10"]'
        ).first
        compose.wait_for(state="visible", timeout=15000)
        compose.fill(message)
        send = page.locator(
            '[data-testid="send"], '
            'button[aria-label="Send"]'
        ).first
        if send.count() > 0:
            send.click()
        else:
            compose.press("Enter")
        return f"Sent the WhatsApp message to {contact}."
    except Exception as error:
        return f"Could not send the WhatsApp message: {error}"


def _load_contacts() -> dict[str, str]:
    """contacts.json looks like {"rahul": "rahul@gmail.com", "రాహుల్": "rahul@gmail.com"}."""
    try:
        data = json.loads(CONTACTS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {str(name).strip().lower(): str(email).strip() for name, email in data.items()}


def _resolve_recipient(to: str) -> str | None:
    """Return an email address from an address or a saved contact name."""
    to = to.strip()
    if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", to):
        return to
    name = re.sub(r"\b(?:garu|anna|akka|sir|madam)\b", "", to, flags=re.IGNORECASE)
    name = name.strip().lower()
    contacts = _load_contacts()
    if name in contacts:
        return contacts[name]
    close = difflib.get_close_matches(name, list(contacts), n=1, cutoff=0.75)
    return contacts[close[0]] if close else None


def _open_url(url: str) -> None:
    """Open a URL in the controlled Chrome (same approach as web_search)."""
    if OS == "Windows":
        if _port_open():
            try:
                page = _get_page()
                page.goto(url, wait_until="domcontentloaded", timeout=15000)
                _remember_tab(page.url, page.title())
                return
            except Exception:
                pass
        subprocess.Popen(
            [
                _chrome_path(),
                f"--remote-debugging-port={CDP_PORT}",
                f"--user-data-dir={PROFILE_DIR}",
                f"--profile-directory={_last_used_chrome_profile()}",
                "--no-first-run",
                "--no-default-browser-check",
                url,
            ]
        )
        _remember_tab(url)
        return
    _get_page().goto(url, wait_until="domcontentloaded", timeout=15000)


def _gmail_compose_fields(page):
    subject = page.locator('input[name="subjectbox"]').last
    body = page.locator(
        'div[aria-label="Message Body"][contenteditable="true"], '
        'div[contenteditable="true"][g_editable="true"]'
    ).last
    return subject, body


def _search_gmail_recipient(page, recipient: str) -> str:
    """Search Gmail's recipient autocomplete and commit one matching contact."""
    recipient_field = page.locator(
        'input[aria-label*="To recipients"], input[name="to"], textarea[name="to"]'
    ).last
    recipient_field.wait_for(state="visible", timeout=15000)
    recipient_field.fill(recipient)

    if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", recipient):
        recipient_field.press("Enter")
        return recipient

    time.sleep(0.8)
    options = page.locator('[role="option"]:visible')
    matches = []
    for index in range(options.count()):
        option = options.nth(index)
        label = " ".join(option.inner_text().split())
        if recipient.casefold() in label.casefold():
            matches.append(option)
    if len(matches) == 1:
        label = matches[0].inner_text()
        email_match = re.search(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+", label)
        matches[0].click()
        return email_match.group(0) if email_match else recipient
    if len(matches) > 1:
        raise RuntimeError(
            f"Gmail found multiple contacts matching {recipient}; please provide an email address."
        )

    address = _resolve_recipient(recipient)
    if address:
        recipient_field.fill(address)
        recipient_field.press("Enter")
        return address
    raise RuntimeError(
        f"Gmail could not find a contact matching {recipient}; please provide their email address."
    )


def _attach_email_file(page, file_path: Path) -> None:
    """Attach a local file to the active Gmail draft."""
    with page.expect_file_chooser(timeout=15000) as chooser_info:
        page.get_by_role("button", name=re.compile(r"attach files", re.IGNORECASE)).click()
    chooser_info.value.set_files(str(file_path))


def compose_email(
    to: str,
    subject: str,
    body: str,
    attachment: str | None = None,
) -> str:
    """Open Gmail's visible Compose window and prepare an editable email draft."""
    global _active_email_draft
    file_path = None
    if attachment:
        try:
            file_path = Path(attachment).expanduser().resolve(strict=True)
        except (OSError, RuntimeError):
            return f"I couldn't find the attachment file: {attachment}"
        if not file_path.is_file():
            return f"The attachment is not a file: {file_path}"

    confirmation = f"Open Gmail Compose and prepare an editable email to {to} with subject '{subject}'?"
    if file_path:
        confirmation += f" Attach {file_path}?"
    confirmation += " You will review or edit the draft and press Send yourself."
    if not confirm(confirmation):
        return "Okay, I didn't open Gmail."

    page = _get_page()
    page.bring_to_front()
    if "mail.google.com" not in page.url:
        page.goto(
            "https://mail.google.com/mail/u/0/#inbox",
            wait_until="domcontentloaded",
            timeout=20000,
        )
    compose = page.get_by_role(
        "button", name=re.compile(r"^compose$", re.IGNORECASE)
    ).first
    compose.wait_for(state="visible", timeout=30000)
    compose.click()
    subject_field, body_field = _gmail_compose_fields(page)
    subject_field.wait_for(state="visible", timeout=15000)
    _active_email_draft = {"page": page}

    try:
        address = _search_gmail_recipient(page, to)
    except Exception as error:
        return f"Gmail Compose is open, but I couldn't select the recipient: {error}"
    subject_field.fill(subject)
    body_field.fill(body)
    if file_path:
        try:
            _attach_email_file(page, file_path)
        except Exception as error:
            return f"Gmail draft is open for review and editing, but I couldn't attach {file_path}: {error}"
        _active_email_draft.update(
            {"recipient": address, "attachment": str(file_path)}
        )
        return "Gmail Compose is open with the recipient and file attached. Review or edit this draft, then press Send."
    _active_email_draft.update({"recipient": address})
    return "Gmail Compose is open with the recipient. Review or edit this draft, then press Send."


def edit_email_draft(
    subject: str | None = None,
    body: str | None = None,
) -> str:
    """Update the active Gmail compose window without opening a new draft."""
    global _active_email_draft
    if not _active_email_draft:
        return "There is no active Kira email draft to edit. Ask me to compose the email first."

    page = _active_email_draft["page"]
    try:
        subject_field, body_field = _gmail_compose_fields(page)
        subject_field.wait_for(state="visible", timeout=5000)
        if subject is not None:
            subject_field.fill(subject)
        if body is not None:
            body_field.fill(body)
    except Exception as error:
        _active_email_draft = None
        return f"I couldn't update the open Gmail draft: {error}. The draft was not recreated."
    return "Updated the current Gmail draft in place. Review it and press Send when ready."


def _resolve_email_attachment(
    attachment: str | None,
    position: str | None,
) -> Path | None:
    if attachment:
        candidate = Path(attachment).expanduser()
        if candidate.is_file():
            return candidate.resolve()
        matches = [
            path for path in _search_results
            if path.is_file() and path.name.casefold() == candidate.name.casefold()
        ]
        if not matches:
            search_files(attachment)
            matches = [
                path for path in _search_results
                if path.is_file() and path.name.casefold() == candidate.name.casefold()
            ]
        if len(matches) == 1:
            return matches[0].resolve()
        if len(matches) > 1:
            raise RuntimeError(
                f"More than one file is named {candidate.name}; specify its full path."
            )

    if position:
        positions = {
            "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
            "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
        }
        index = positions.get(position.strip().lower())
        if index is None and position.strip().isdigit():
            index = int(position.strip())
        if index and 1 <= index <= len(_search_results):
            candidate = _search_results[index - 1]
            if candidate.is_file():
                return candidate.resolve()
            raise RuntimeError(f"The selected result is not a file: {candidate.name}")

    return None


def _find_open_gmail_compose():
    if _context is None:
        _get_page()
    pages = list(_context.pages) if _context is not None else []
    active_page = (
        _active_email_draft.get("page")
        if _active_email_draft
        else None
    )
    if active_page is not None:
        pages = [active_page] + [page for page in pages if page is not active_page]
    open_compose_pages = []
    for page in pages:
        try:
            if page.is_closed() or "mail.google.com" not in page.url:
                continue
            subject_field, body_field = _gmail_compose_fields(page)
            if subject_field.is_visible() and body_field.is_visible():
                if page is active_page:
                    return page
                open_compose_pages.append(page)
        except Exception:
            continue
    if len(open_compose_pages) > 1:
        raise RuntimeError(
            "More than one Gmail compose window is open. Leave only the intended draft open."
        )
    return open_compose_pages[0] if open_compose_pages else None


def attach_file_to_email_draft(
    attachment: str | None = None,
    position: str | None = None,
) -> str:
    """Attach a found local file to the already-open Gmail compose window."""
    global _active_email_draft
    try:
        file_path = _resolve_email_attachment(attachment, position)
    except RuntimeError as error:
        return str(error)
    if file_path is None:
        return "I couldn't identify one file to attach. Give me the exact filename or full path."
    try:
        page = _find_open_gmail_compose()
    except RuntimeError as error:
        return str(error)
    if page is None:
        return "I couldn't find an open Gmail Compose window. I did not open a new draft."
    if not confirm(f"Attach {file_path.name} to the currently open Gmail draft?"):
        return "Okay, I didn't attach the file."
    try:
        page.bring_to_front()
        _attach_email_file(page, file_path)
    except Exception as error:
        return f"I couldn't attach {file_path.name} to the open Gmail draft: {error}"
    if _active_email_draft:
        _active_email_draft.update({"page": page, "attachment": str(file_path)})
    else:
        _active_email_draft = {"page": page, "attachment": str(file_path)}
    return f"Attached {file_path.name} to the currently open Gmail draft. I did not send it."


def _tool(
    name: str,
    description: str,
    properties: dict[str, Any] | None = None,
    required: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties or {},
                "required": required or [],
            },
        },
    }


TOOL_FUNCS: dict[str, ToolFunction] = {
    "play_youtube": play_youtube,
    "search_youtube": search_youtube,
    "youtube_control": youtube_control,
    "web_search": web_search,
    "open_app": open_app,
    "get_time": get_time,
    "open_file": open_file,
    "open_folder": open_folder,
    "close_app": close_app,
    "set_volume": set_volume,
    "set_brightness": set_brightness,
    "type_text": type_text,
    "save_file": save_file,
    "clear_text": clear_text,
    "scroll_page": scroll_page,
    "explorer_back": explorer_back,
    "explorer_forward": explorer_forward,
    "search_in_explorer": search_in_explorer,
    "open_visible_search_result": open_visible_search_result,
    "open_item": open_item,
    "search_files": search_files,
    "open_search_result": open_search_result,
    "press_keys": press_keys,
    "take_screenshot": take_screenshot,
    "click_screen": click_screen,
    "lock_screen": lock_screen,
    "power": power,
    "run_command": run_command,
    "type_password": type_password,
    "whatsapp_search_contact": whatsapp_search_contact,
    "whatsapp_send_message": whatsapp_send_message,
    "compose_email": compose_email,
    "edit_email_draft": edit_email_draft,
    "attach_file_to_email_draft": attach_file_to_email_draft,
}

TOOLS = [
    _tool("play_youtube", "Find and start playing the requested song or video on YouTube. Use when the user wants playback to begin, not just a list of search results. The song argument is the complete title, artist, or video topic.", {"song": {"type": "string", "description": "Full song, artist, or video topic to play."}}, ["song"]),
    _tool("search_youtube", "Search YouTube and show matching results without starting playback. Use when the user wants to browse or choose a video; use play_youtube when they ask to play one.", {"query": {"type": "string", "description": "The complete topic, title, or phrase to search for on YouTube."}}, ["query"]),
    _tool("youtube_control", "Control the currently playing YouTube video: pause, play, mute, unmute, fullscreen, seek forward/back, go to next video, or scroll YouTube results. Do not use for general computer volume or page scrolling. Forward/back moves 10 seconds per count; count defaults to one.", {"action": {"type": "string", "enum": ["pause", "play", "mute", "unmute", "fullscreen", "forward", "back", "next", "scroll_down", "scroll_up", "top", "bottom"], "description": "Requested YouTube playback or results-page action."}, "count": {"type": "integer", "minimum": 1, "maximum": 100, "description": "Number of 10-second seek intervals; only relevant to forward/back."}}, ["action"]),
    _tool("web_search", "Search the web using Google and open the results. Use for general web facts, current information, or topics not specifically intended for YouTube or local files.", {"query": {"type": "string", "description": "The complete web search query, preserving the user's key details."}}, ["query"]),
    _tool("open_app", "Launch an application or website by its name. Use for apps/sites such as Chrome, Notepad, Gmail, or YouTube; use open_file/open_folder when the user specifically asks for a local file or folder.", {"name": {"type": "string", "description": "Application or website name to launch."}}, ["name"]),
    _tool("get_time", "Tell the user the current local time and date. Use only when they ask what time/date it is."),
    _tool("open_file", "Find and open a local file by its full or partial filename. Use for documents/files on the computer, not applications or websites.", {"name": {"type": "string", "description": "Full or partial filename to locate and open."}}, ["name"]),
    _tool("open_folder", "Find and open a local folder by name. Use for directories on the computer, not files, apps, or websites.", {"name": {"type": "string", "description": "Folder name or known special folder such as Downloads."}}, ["name"]),
    _tool("close_app", "Close the named running application. Use only when the user asks to close an app; do not use for closing a file, browser tab, or window unless they clearly mean the application.", {"name": {"type": "string", "description": "Name of the application to close."}}, ["name"]),
    _tool("set_volume", "Change the computer's audio output volume or mute state. Use instead of youtube_control when the request is about system/laptop volume rather than a video.", {"action": {"type": "string", "enum": ["up", "down", "mute", "unmute"], "description": "Increase, decrease, mute, or unmute system audio."}}, ["action"]),
    _tool("set_brightness", "Increase or decrease the laptop display brightness. Each count changes brightness by 10 percentage points; count defaults to one.", {"action": {"type": "string", "enum": ["up", "down"], "description": "Raise or lower display brightness."}, "count": {"type": "integer", "minimum": 1, "maximum": 100, "description": "Number of 10-percentage-point changes."}}, ["action"]),
    _tool("type_text", "Type the exact user-provided text into the currently focused window. Use for literal text entry, not for generating a document or sending a message.", {"text": {"type": "string", "description": "Exact text to type without rewriting."}}, ["text"]),
    _tool("save_file", "Save the currently open Notepad document using the requested filename. Use only when the user asks to save the current document.", {"filename": {"type": "string", "description": "Filename or path to save the current Notepad document as."}}, ["filename"]),
    _tool("clear_text", "Clear all text from the currently open Notepad document. Use only when the user explicitly asks to clear or delete its text."),
    _tool("scroll_page", "Scroll the active non-YouTube page or window up/down, or jump to its top/bottom. Use youtube_control for YouTube.", {"action": {"type": "string", "enum": ["up", "down", "top", "bottom"], "description": "Scroll direction or page position."}}, ["action"]),
    _tool("explorer_back", "Navigate Windows File Explorer to the previously visited folder. Use only for Explorer folder navigation."),
    _tool("explorer_forward", "Navigate Windows File Explorer to the next folder in its history. Use only for Explorer folder navigation."),
    _tool("search_in_explorer", "Search for a file/folder in the currently open Windows Explorer location. Use when the user specifies a local search or current folder; use web_search for internet searches.", {"query": {"type": "string", "description": "Filename or folder name to search for in the current Explorer location."}}, ["query"]),
    _tool("open_visible_search_result", "Open a numbered result currently visible in the Windows Explorer search results. Use only when the user refers to a visible result by position.", {"position": {"type": "string", "description": "Visible result position, such as first or 2."}}, ["position"]),
    _tool("open_item", "Open a numbered file or folder from the top of the most recently opened folder. Use only when the user refers to an item by its position in that folder.", {"position": {"type": "string", "description": "Item position, such as first or 2."}, "kind": {"type": "string", "enum": ["any", "file", "folder"], "description": "Whether the numbered item must be a file, folder, or either."}}, ["position"]),
    _tool("search_files", "Search the computer for files or folders by name. Use for broad local searches across locations; use search_in_explorer when the user limits the search to the currently open Explorer folder, and web_search for web queries. Results include full local paths; when searching for an email attachment, pass the matching path to attach_file_to_email_draft and do not open the file.", {"query": {"type": "string", "description": "Filename or folder name to find on the computer."}}, ["query"]),
    _tool("open_search_result", "Open a numbered result from the assistant's most recent computer-wide file/folder search. Use only when the user selects one of those results by position.", {"position": {"type": "string", "description": "Position of the result, such as first or 2."}}, ["position"]),
    _tool("press_keys", "Press the requested keyboard key or shortcut in the focused window, such as Enter or Ctrl+S. Do not use to type ordinary text.", {"keys": {"type": "string", "description": "Key name or shortcut to press."}}, ["keys"]),
    _tool("take_screenshot", "Capture a screenshot of the current desktop/screen and report the resulting file or image. Use only when the user asks to capture or inspect the screen."),
    _tool("click_screen", "Click one clearly identified target using coordinates from the latest live screenshot. Coordinates must be in screenshot-image pixels; describe the exact visible target and do not guess. The user confirms before the click. Use only when KIRA_SCREEN_CONTEXT is enabled; never use this to click Send or another prohibited action.", {"x": {"type": "integer", "minimum": 0, "description": "Horizontal pixel coordinate in the latest screenshot image."}, "y": {"type": "integer", "minimum": 0, "description": "Vertical pixel coordinate in the latest screenshot image."}, "target": {"type": "string", "description": "Visible control the user explicitly asked to click, e.g. Gmail's Attach files button."}}, ["x", "y", "target"]),
    _tool("lock_screen", "Lock the computer's screen immediately. Use only when the user asks to lock the computer or screen."),
    _tool("power", "Put the computer to sleep, restart it, or shut it down. This is a disruptive action; use only for a clear, explicit user request.", {"action": {"type": "string", "enum": ["sleep", "restart", "shutdown"], "description": "Power operation explicitly requested by the user."}}, ["action"]),
    _tool("run_command", "Run a terminal command on the user's computer. Use only when the user explicitly asks to execute a command; do not infer or construct commands for unrelated requests.", {"command": {"type": "string", "description": "Exact command the user asked to run."}}, ["command"]),
    _tool("type_password", "Retrieve and type a saved password using its label, only when the user explicitly requests it. Never disclose or repeat the password in a response.", {"label": {"type": "string", "description": "Saved credential label explicitly provided by the user."}}, ["label"]),
    _tool("whatsapp_search_contact", "Open WhatsApp Web and find the specified contact or chat without sending a message. Use when the user wants to locate/open a chat.", {"contact": {"type": "string", "description": "Contact or chat name to search for."}}, ["contact"]),
    _tool("whatsapp_send_message", "Send the specified WhatsApp message to a contact after confirmation. Use only when the user explicitly asks to send a message; for composing email use compose_email.", {"contact": {"type": "string", "description": "WhatsApp contact name."}, "message": {"type": "string", "description": "Exact message to send."}}, ["contact", "message"]),
    _tool("compose_email", "Open the visible Gmail inbox, click Compose, search/resolve the recipient in the To field, and fill the subject and body in that same visible compose window. Use only for a new email, never for edits to a current Kira draft. Never click Send: leave the draft for the user to review and send.", {"to": {"type": "string", "description": "Recipient name to search in Gmail contacts, or a full email address."}, "subject": {"type": "string", "description": "Concise subject based on the full user request; do not invent facts."}, "body": {"type": "string", "description": "Complete, polite email body preserving the user's details."}, "attachment": {"type": "string", "description": "Optional exact local path of a file the user explicitly asked to attach."}}, ["to", "subject", "body"]),
    _tool("edit_email_draft", "Edit the subject and/or body in the currently open Kira Gmail Compose window. Use for revisions or additions to the same email; this updates the existing draft in place and must not open another Compose window. Never send the draft.", {"subject": {"type": "string", "description": "Replacement subject; omit to keep the current subject unchanged."}, "body": {"type": "string", "description": "Replacement full body; omit to keep the current body unchanged."}}),
    _tool("attach_file_to_email_draft", "Attach a local file to the already-open Gmail Compose window, including a draft opened manually by the user. Never create a new draft and never send. If the exact local file is unknown, use search_files first; do not open the file just to attach it. Confirm the attachment with the user.", {"attachment": {"type": "string", "description": "Exact full path or unique filename of the local file."}, "position": {"type": "string", "description": "Optional numbered result from the most recent local file search, if the user selected by number."}}),
]


def run_tool(name: str, args: dict[str, Any] | None) -> str:
    function = TOOL_FUNCS.get(name)
    if not function:
        return f"Unknown tool {name}."
    try:
        return function(**(args or {}))
    except Exception as error:
        return f"{name} failed: {error}"
