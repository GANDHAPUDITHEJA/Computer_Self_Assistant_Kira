# Kira - a voice assistant for your laptop

Kira lets you control your laptop by talking or typing, in **English, Telugu, or a mix of both
(Tenglish)**. Say "play Kesariya on YouTube", "ఈ రోజు పెట్రోల్ రేటు సెర్చ్ చెయ్యి" or "email Rahul that
I will be late", and Kira does it: it opens Chrome, plays the song, searches Google, or writes a
polite Gmail draft using your details for a saved contact to review and send.

It runs on your own computer. Speech recognition and speech output are local by default;
reasoning can use Groq, Gemini, OpenRouter, or local Ollama.

---

## 1. How it works

```
  You speak or type
          |
          v
  [1] Speech-to-text          Local faster-whisper by default. Skipped for typed text.
          |
          v
  [2] Full-request reasoning  Groq -> Gemini -> OpenRouter -> Ollama (first one that works).
                |                 The LLM receives the complete request and chooses tools
                |                 from their descriptions; tool results guide follow-up steps.
          v
  [3] Confirmation            Asked first for risky actions: shutdown/restart, shell
          |                   commands, typing a password, WhatsApp messages, email.
          v
  [4] Tool runs               Chrome / YouTube, apps, keyboard and mouse, files,
          |                   volume, Gmail draft ...
          v
  [5] Reply                   Shown as text and spoken with an installed local voice.
```

  The old regex shortcut router is disabled by default. Set
  `KIRA_LEGACY_DIRECT_ROUTER=true` in `.env` only if you specifically want those
  shortcuts instead of model-first interpretation.

**Three ways to use it**

| Mode | What you get |
|---|---|
| Web UI (recommended) | A page in your browser with a chat, mic button, confirm buttons and a speaker button to mute Kira's voice. |
| Terminal | Type commands, or add `--voice` to use the microphone and the wake word "Kira". |
| Docker | The web UI with typed chat only. Searches and YouTube come back as clickable links. It cannot control your laptop. |

**Wake word.** In voice mode say "Hey Kira" (the older word "Jarvis" also works). Kira finds the
wake word by transcribing short recordings. Local Whisper is the default, and its model warms up
in the background when the UI or terminal voice mode starts. Set `STT=groq` only if you prefer
cloud speech recognition. Voice requests get a brief local acknowledgment after transcription;
the console reports STT and assistant-turn durations. Actual latency varies with CPU, network,
and whether local or cloud screen vision is enabled.

**Live screen context.** Set `KIRA_SCREEN_CONTEXT=true` and configure
`OLLAMA_VISION_MODEL` to an installed vision-capable Ollama model. Each assistant
turn then includes a fresh in-memory screenshot for that local Ollama model only;
screen-enabled turns do not fall back to cloud LLM providers. When asked to click
a visible control, Kira uses screenshot coordinates, asks before clicking, then
captures the updated screen before choosing the next action. For a faster, single-call
cloud vision-plus-tool flow, explicitly also set `KIRA_CLOUD_SCREEN_CONTEXT=true`,
choose `KIRA_SCREEN_CLOUD_PROVIDER=groq` or `gemini`, and configure that provider's
screen-capable tool-calling model. In cloud mode, the screenshot is sent only to that
selected provider and is not retried through another provider. Leave cloud mode off
to keep screenshots local.

**Safety.** Risky actions always ask first. For email, Kira brings Gmail forward, clicks Compose,
searches the recipient in Gmail, and fills the open draft. Follow-up edits update that same open
draft. Kira never clicks Send; review and send it yourself. The built-in voice paths use
local speech recognition and installed voices; no audio or reply text is sent to a speech
service by default. The server only listens on your own computer (`127.0.0.1`) and rejects
requests from other sites.

---

## 2. Tech stack

| Layer | Technology |
|---|---|
| Languages | Python 3.10 or newer (3.12 is what it was tested with), TypeScript |
| Web UI | React + TypeScript, built with Vite |
| Backend API | FastAPI + Uvicorn; live updates to the page over Server-Sent Events (`/api/events`) |
| Speech-to-text | Local `faster-whisper` by default, optional Groq cloud Whisper; microphone via `sounddevice` + `numpy` |
| Understanding | An LLM with tool calling through the OpenAI-compatible API (`openai` SDK): Groq, Gemini, OpenRouter, Ollama (local) or any custom endpoint, tried in order |
| Request routing | Model-first tool selection using the complete request; optional legacy regex shortcuts |
| Text-to-speech | Local installed voices: browser speech synthesis in the UI and `pyttsx3` in the terminal. |
| Browser control | Your installed Google Chrome, controlled with Playwright over the Chrome DevTools Protocol (port 9222) |
| Desktop control | `pyautogui` (keyboard, mouse, screenshots); `pywin32` for window focus (Windows only) |
| Secrets and config | `keyring` (your system's credential store) for saved passwords; `python-dotenv` for `.env` |
| Packaging | Docker (Ubuntu 24.04, `tini`, Xvfb) and docker-compose |
| Tests | `pytest` |

### Project layout

```
assistant_fast.py     Entry point: voice loop, speech-to-text, router, LLM provider chain
assistant_ui.py       FastAPI server for the web UI (chat, voice, confirm, events)
tools.py              The tools Kira can call (about 30): YouTube, search, apps, files,
                      keyboard, volume, WhatsApp, Gmail draft, ...
commands.py           Telugu/Tenglish normaliser used by the optional legacy router
web/                  React + Vite web UI (src/App.tsx, src/styles.css)
tests/                pytest tests
Dockerfile, docker-compose.yml, requirements-docker.txt, .dockerignore
requirements.txt      Python dependencies for running on your own computer
.env.example          Settings template (copy to .env)
contacts.example.json Email contacts template (copy to contacts.json)
```

---

## 3. How to run it

### A. Windows 10/11 (recommended, all features)

You need: **Python 3.10+**, **Node.js 22** (nodejs.org), and **Google Chrome**.
You do not need to run `playwright install`: Kira uses your own Chrome.

Open PowerShell in the project folder:

```
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt

copy .env.example .env
copy contacts.example.json contacts.json
```

Then:

1. Add a Groq API key after `GROQ_API_KEY=` for cloud reasoning (get one at console.groq.com).
   Local Whisper and installed system voices handle speech by default.
2. Optionally add `GEMINI_API_KEY` and a model name in `GEMINI_MODEL` to enable Gemini reasoning.
3. Open `contacts.json` and put in your real contacts (used by the email feature).
4. Start the web UI:

```
cd web
npm install
npm run dev
```

5. Open **http://127.0.0.1:5173** in Chrome. `npm run dev` starts the backend for you.
6. Try: type `play Kesariya on YouTube`. The first time, Kira opens its own Chrome window:
   **sign in to Google/YouTube in that window once**. The login is remembered.

Other ways to start it (from the project folder, with the venv active):

```
python assistant_fast.py                     (terminal, type commands)
python assistant_fast.py --voice             (terminal, microphone and wake word)
python assistant_fast.py --ui                (backend only; the page is at http://127.0.0.1:8000
                                              after you run `npm run build` in web/)
python assistant_fast.py --save-password gmail    (store a password in the credential store)
```

To skip Node at run time, build the UI once with `cd web && npm run build`; after that
`python assistant_fast.py --ui` serves it at http://127.0.0.1:8000.

### B. macOS or Linux (partly working, not tested by me)

The browser tools (YouTube, search, Gmail draft) and the typing/keyboard tools should work. The
window-focus helpers and some system tools were written for Windows, so expect gaps.

```
python3 -m venv venv
source venv/bin/activate        # important: the UI starts the backend with "python"
pip install -r requirements.txt
cp .env.example .env
cp contacts.example.json contacts.json
cd web && npm install && npm run dev
```

- **Linux** also needs: `sudo apt install python3-tk libportaudio2 espeak-ng` and Google Chrome.
- **macOS** asks for permission the first time: allow Microphone, Accessibility and Screen
  Recording for your terminal (System Settings > Privacy & Security).

### C. Docker (typed-chat demo only)

A container cannot see your microphone, screen, apps or your own Chrome, so this is **not** the
full assistant. You get the web UI with typed chat, LLM answers and spoken replies from your
browser. Searches, YouTube songs, website shortcuts and Gmail drafts come back as a clickable link
that opens in **your** browser. Anything that needs your computer (open apps, volume, WhatsApp,
files) replies that it only works when Kira runs on your own computer.

```
copy .env.example .env          (then add your Groq key)
docker compose up --build -d
```

Open **http://localhost:8000**. Check health with `docker compose ps` (it should say `healthy`
after about 40 seconds) and logs with `docker compose logs -f`. Stop it with `docker compose down`.

Without compose:

```
docker build -t kira-assistant .
docker run --rm -p 127.0.0.1:8000:8000 --env-file .env kira-assistant
```

Keep `127.0.0.1:` in the port mapping so the page stays private to your computer. Your `.env`,
`contacts.json` and Chrome profile are never copied into the image.

---

## 4. Settings (`.env`)

| Setting | Meaning |
|---|---|
| `PROVIDER_ORDER` | LLMs to try in order. Default `groq,gemini,openrouter,ollama`. |
| `KIRA_LEGACY_DIRECT_ROUTER` | `false` (default): LLM interprets the full prompt before tools run. Set `true` to opt into the older regex shortcut router. |
| `GROQ_API_KEY`, `GROQ_MODEL` | Groq key and model (default `llama-3.3-70b-versatile`). |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | Optional Google AI Studio key and model. The chosen model must support function calling. |
| `GROQ_SCREEN_MODEL`, `GEMINI_SCREEN_MODEL` | Optional vision-capable tool-calling models for cloud screen mode. Set the one matching `KIRA_SCREEN_CLOUD_PROVIDER`. |
| `OPENROUTER_API_KEY`, `OPENROUTER_MODEL` | OpenRouter key and model (default `openrouter/free`). |
| `OLLAMA_MODEL` | Local Ollama model (default `qwen2.5:7b`). Needs Ollama running on your PC. |
| `OLLAMA_VISION_MODEL` | Installed local Ollama vision model, required for live screen context. |
| `OLLAMA_TIMEOUT` | Local Ollama request timeout in seconds (default `180`), allowing time for large models to load and analyze screenshots. |
| `KIRA_SCREEN_CONTEXT` | `false` (default) or `true`. Enables a fresh screenshot for each turn. Stays local unless cloud screen mode is explicitly enabled. |
| `KIRA_CLOUD_SCREEN_CONTEXT` | `false` (default). Set `true` together with `KIRA_SCREEN_CONTEXT=true` to send screenshots to one selected cloud provider. |
| `KIRA_SCREEN_CLOUD_PROVIDER` | `groq` (default) or `gemini`. Cloud screen images are sent only to this provider, with no provider fallback. |
| `CUSTOM_BASE_URL`, `CUSTOM_API_KEY`, `CUSTOM_MODEL` | Any OpenAI-compatible server. Use `PROVIDER_ORDER=custom`. |
| `STT` | `local` (default, faster-whisper on your PC) or `groq` (cloud). |
| `GROQ_STT_MODEL` | Cloud speech model. `whisper-large-v3` is slower but better for Telugu. |
| `STT_LANGUAGE` | Empty (default) = auto-detect; use `te` for Telugu-only or `en` for English-only speech. |
| `STT_PROMPT` | Hint words for Kira, common commands, and app names to improve transcription. |
| `LOCAL_WHISPER_SIZE` | `base`, `small` (default) or `medium` for local speech recognition. |
| `SPEAK_REPLIES` | `true` (default) or `false`. `false` turns Kira's spoken replies off in the terminal and the web UI; replies still appear as text. |
| `KIRA_FAST_ACK` | `true` (default) speaks a brief local acknowledgment while Kira processes a voice request. |
| `CHROME_PROFILE_DIR` | Folder for the Chrome profile Kira controls (default in `.env.example`: `kira_chrome_profile`). |
| `CHROME_PATH` | Only if Kira cannot find Chrome by itself. |

## 5. Turning Kira's voice off

- **Web UI:** click the speaker button at the top right of the page. It switches between voice on and voice off, and takes effect immediately.
- **Always off:** put `SPEAK_REPLIES=false` in `.env` and restart Kira (in Docker: `docker compose up -d --force-recreate`).
- **Terminal:** the same `.env` setting. Replies are still printed on screen.

This only silences Kira's replies. You can still speak to Kira with the microphone.
The web UI uses only installed local browser voices; install a local voice for a language if
the page reports that none is available.

## 6. Things you can say

- "play Kesariya on YouTube" / "అరిజిత్ సింగ్ పాట ప్లే చెయ్యి"
- "search petrol rate today" / "ఈ రోజు పెట్రోల్ రేటు సెర్చ్ చెయ్యి" (opens Google)
- "open youtube" / "యూట్యూబ్ ఓపెన్ చెయ్యి", "open gmail", "open whatsapp web"
- "pause", "mute", "volume up" / "వాల్యూమ్ పెంచు"
- "find resume" or "search file budget" (files on your laptop; plain "search ..." means Google)
- "email Rahul that I will be late tomorrow" (asks first, opens Gmail Compose, searches Rahul, and prepares the draft)
- "change the subject to Running late" (updates the currently open Kira draft instead of opening another)
- "email Rahul this report is attached, attach C:\\Users\\Me\\report.pdf" (opens Compose with the file attached)
- "attach resume.teja.zip to the email draft" (searches for the file and attaches it to the already-open Gmail draft)
- Anything else: the LLM works out what to do, in English or Telugu.

Email uses `contacts.json`, for example `{"rahul": "rahul@example.com", "రాహుల్": "rahul@example.com"}`.

## 7. Privacy

- With `STT=local`, microphone audio stays on your computer. With `STT=groq`, audio is sent to Groq.
- Text commands and tool results go to the selected reasoning provider. Screenshots stay local
  unless both `KIRA_SCREEN_CONTEXT=true` and `KIRA_CLOUD_SCREEN_CONTEXT=true`; cloud screenshots
  go only to `KIRA_SCREEN_CLOUD_PROVIDER`, without fallback to another provider.
- Speech output uses installed local voices. For fully local reasoning too, use
  `STT=local` and `PROVIDER_ORDER=ollama`.
- Passwords are kept in your system's credential store, typed only after you confirm, and the
  assistant is told never to say them.
- `.env`, `contacts.json` and the Chrome profile folder hold private data and are git-ignored.

## 8. Tests

```
pip install -r requirements.txt
python -m pytest tests
```

## 9. Troubleshooting

| Problem | What to do |
|---|---|
| Chrome opens but Kira cannot control it, or "Chrome did not start" | Chrome 136+ ignores the debugging port on its normal profile. Make sure `.env` has `CHROME_PROFILE_DIR=kira_chrome_profile`, close the Chrome window Kira opened, and try again. To check, open http://127.0.0.1:9222/json/version while Kira's Chrome is open: it should show text. |
| "Chrome not found. Set CHROME_PATH in .env" | Install Google Chrome, or set `CHROME_PATH` to `chrome.exe`. In Docker this message is replaced by links. |
| "No Telugu voice found" in the page | Install a Telugu voice: Windows Settings > Time & language > Speech. Replies still show as text. |
| Voice sounds robotic or is not female | Kira prefers a matching installed female voice, but voice quality and available voices depend on Windows/browser. Install a natural female voice under Windows Settings > Time & language > Speech, then restart Chrome/Kira. |
| No sound from replies | Check the speaker button at the top right is not muted, and that `SPEAK_REPLIES` is not `false`. Click anywhere on the page once; Chrome only speaks after you interact with it. |
| Microphone does not work | Allow microphone access for Chrome and Windows. Docker cannot use your microphone. |
| "Sorry, I couldn't reach any AI provider" | Check the API keys in `.env`, then restart. After editing `.env` in Docker, run `docker compose up -d --force-recreate`. |
| Port 8000 already in use | Stop the other program, or start with `--port 8001` (the `npm run dev` UI expects 8000). |
| `pip install` fails | Activate the venv first (`(venv)` in the prompt) and use Python 3.10 or newer. |
| Docker shows `unhealthy` | Run `docker compose logs --tail 60` and read the last lines. |

## 10. Limits

- **Windows is the main target.** macOS and Linux are partly supported and less tested.
- Browser control needs Google Chrome installed.
- Telugu speech recognition accuracy varies with accent and noise. Risky actions ask first, so
  a misheard command is caught before it does harm.
- Voice input and laptop control do not work in Docker.
- Kira edits the current Gmail compose window and can attach a specifically named local file, but never clicks Send.