# Kira - a voice assistant for your laptop

Kira lets you control your laptop by talking or typing, in **English, Telugu, or a mix of both
(Tenglish)**. Say "play Kesariya on YouTube", "ఈ రోజు పెట్రోల్ రేటు సెర్చ్ చెయ్యి" or "email Rahul that
I will be late", and Kira does it: it opens Chrome, plays the song, searches Google, or writes a
polite Gmail draft using your details for a saved contact to review and send.

It runs on your own computer. The language models and speech recognition can be free
(Groq / OpenRouter free tiers, or fully local with Ollama and Whisper).

---

## 1. How it works

```
  You speak or type
          |
          v
  [1] Speech-to-text          Whisper (Groq cloud, or local). Skipped for typed text.
          |
          v
  [2] Telugu / Tenglish       commands.py rewrites common Telugu commands into the
      normaliser              English forms the router understands.
          |
          v
  [3] Fast router             Regex shortcuts for common commands (play, search, open,
          |                   volume ...). Instant, and uses no LLM.
          | no match
          v
  [4] LLM with tool calling   Groq -> OpenRouter -> Ollama (first one that works).
          |                   The LLM picks a tool and fills in its arguments.
          v
  [5] Confirmation            Asked first for risky actions: shutdown/restart, shell
          |                   commands, typing a password, WhatsApp messages, email.
          v
  [6] Tool runs               Chrome / YouTube, apps, keyboard and mouse, files,
          |                   volume, Gmail draft ...
          v
  [7] Reply                   Shown as text and spoken aloud (Edge-TTS Neerja for English
                              and Shruti for Telugu).
```

**Three ways to use it**

| Mode | What you get |
|---|---|
| Web UI (recommended) | A page in your browser with a chat, mic button, confirm buttons and a speaker button to mute Kira's voice. |
| Terminal | Type commands, or add `--voice` to use the microphone and the wake word "Kira". |
| Docker | The web UI with typed chat only. Searches and YouTube come back as clickable links. It cannot control your laptop. |

**Wake word.** In voice mode say "Hey Kira" (the older word "Jarvis" also works). Kira finds the
wake word by transcribing short recordings, so it keeps making speech-to-text requests while it
listens. On a free cloud tier this can hit rate limits; use `STT=local` to avoid that.

**Safety.** Risky actions always ask first. Gmail is never sent for you: Kira opens a pre-filled
draft and you press Send. Edge-TTS sends assistant reply text to the Hugging Face Space to create
English or Telugu audio; microphone audio is not sent to the Space. The server only listens on your own
computer (`127.0.0.1`) and rejects requests from other sites.

---

## 2. Tech stack

| Layer | Technology |
|---|---|
| Languages | Python 3.10 or newer (3.12 is what it was tested with), TypeScript |
| Web UI | React + TypeScript, built with Vite |
| Backend API | FastAPI + Uvicorn; live updates to the page over Server-Sent Events (`/api/events`) |
| Speech-to-text | Whisper: Groq cloud (`whisper-large-v3-turbo` by default) or local `faster-whisper`; microphone via `sounddevice` + `numpy` |
| Understanding | An LLM with tool calling through the OpenAI-compatible API (`openai` SDK): Groq, OpenRouter, Ollama (local) or any custom endpoint, tried in order |
| Command shortcuts | Regex router in `assistant_fast.py` + Telugu normaliser in `commands.py` |
| Text-to-speech | Edge-TTS via the Hugging Face Space: en-IN-NeerjaNeural for English and te-IN-ShrutiNeural for Telugu. |
| Browser control | Your installed Google Chrome, controlled with Playwright over the Chrome DevTools Protocol (port 9222) |
| Desktop control | `pyautogui` (keyboard, mouse, screenshots); `pywin32` for window focus (Windows only) |
| Secrets and config | `keyring` (your system's credential store) for saved passwords; `python-dotenv` for `.env`; `HF_TOKEN` for Edge-TTS |
| Packaging | Docker (Ubuntu 24.04, `tini`, Xvfb) and docker-compose |
| Tests | `pytest` |

### Project layout

```
assistant_fast.py     Entry point: voice loop, speech-to-text, router, LLM provider chain
assistant_ui.py       FastAPI server for the web UI (chat, voice, confirm, events)
tools.py              The tools Kira can call (about 30): YouTube, search, apps, files,
                      keyboard, volume, WhatsApp, Gmail draft, ...
commands.py           Telugu/Tenglish normaliser and the file-vs-web search decision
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

1. Open `.env` in Notepad and paste a free Groq key after `GROQ_API_KEY=` (get one at
   console.groq.com). The same key powers the LLM and the speech recognition.
2. Add a Hugging Face access token after `HF_TOKEN=` for Edge-TTS English and Telugu speech. Create
   one at https://huggingface.co/settings/tokens; the token is required to call the Space.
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
| `PROVIDER_ORDER` | LLMs to try in order. Default `groq,openrouter,ollama`. |
| `GROQ_API_KEY`, `GROQ_MODEL` | Groq key and model (default `llama-3.3-70b-versatile`). |
| `OPENROUTER_API_KEY`, `OPENROUTER_MODEL` | OpenRouter key and model (default `openrouter/free`). |
| `OLLAMA_MODEL` | Local Ollama model (default `qwen2.5:7b`). Needs Ollama running on your PC. |
| `CUSTOM_BASE_URL`, `CUSTOM_API_KEY`, `CUSTOM_MODEL` | Any OpenAI-compatible server. Use `PROVIDER_ORDER=custom`. |
| `STT` | `groq` (cloud) or `local` (faster-whisper on your PC). Without a Groq key it falls back to local. |
| `GROQ_STT_MODEL` | Cloud speech model. `whisper-large-v3` is slower but better for Telugu. |
| `STT_LANGUAGE` | Empty (default) = auto-detect; use `te` for Telugu-only or `en` for English-only speech. |
| `STT_PROMPT` | Hint words for Kira, common commands, and app names to improve transcription. |
| `LOCAL_WHISPER_SIZE` | `base`, `small` (default) or `medium` for local speech recognition. |
| `SPEAK_REPLIES` | `true` (default) or `false`. `false` turns Kira's spoken replies off in the terminal and the web UI; replies still appear as text. |
| `HF_TOKEN` | Hugging Face access token required by the Edge-TTS Space for Neerja English and Shruti Telugu speech. Create one at https://huggingface.co/settings/tokens, add it to `.env`, and never commit it. |
| `CHROME_PROFILE_DIR` | Folder for the Chrome profile Kira controls (default in `.env.example`: `kira_chrome_profile`). |
| `CHROME_PATH` | Only if Kira cannot find Chrome by itself. |

## 5. Turning Kira's voice off

- **Web UI:** click the speaker button at the top right of the page. It switches between voice on and voice off, and takes effect immediately.
- **Always off:** put `SPEAK_REPLIES=false` in `.env` and restart Kira (in Docker: `docker compose up -d --force-recreate`).
- **Terminal:** the same `.env` setting. Replies are still printed on screen.

This only silences Kira's replies. You can still speak to Kira with the microphone.

## 6. Things you can say

- "play Kesariya on YouTube" / "అరిజిత్ సింగ్ పాట ప్లే చెయ్యి"
- "search petrol rate today" / "ఈ రోజు పెట్రోల్ రేటు సెర్చ్ చెయ్యి" (opens Google)
- "open youtube" / "యూట్యూబ్ ఓపెన్ చెయ్యి", "open gmail", "open whatsapp web"
- "pause", "mute", "volume up" / "వాల్యూమ్ పెంచు"
- "find resume" or "search file budget" (files on your laptop; plain "search ..." means Google)
- "email Rahul that I will be late tomorrow" (asks first, then opens a Gmail draft)
- Anything else: the LLM works out what to do, in English or Telugu.

Email uses `contacts.json`, for example `{"rahul": "rahul@example.com", "రాహుల్": "rahul@example.com"}`.

## 7. Privacy

- With `STT=groq`, your audio goes to Groq. Your text commands and tool results go to the LLM
  provider you use (Groq, OpenRouter, or your custom server).
- For everything on your own computer, use `STT=local` and `PROVIDER_ORDER=ollama`.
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
- Kira opens Gmail drafts but never sends email by itself.