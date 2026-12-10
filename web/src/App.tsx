import { FormEvent, useEffect, useRef, useState } from "react";

type Role = "user" | "assistant";
type AssistantState = "idle" | "listening" | "thinking" | "acting" | "speaking" | "ready" | "error";

type Turn = { id: string; role: Role; text: string; createdAt: string };
type SearchResult = { index: number; name: string; kind: "file" | "folder"; path: string };
type FolderScope = { name: string | null; path: string | null };

const stateLabel: Record<AssistantState, string> = {
  idle: "Say Hey Kira",
  listening: "Listening",
  thinking: "Thinking",
  acting: "Working",
  speaking: "Speaking",
  ready: "Ready",
  error: "Something went wrong",
};

const femaleVoiceHints = [
  "female", "zira", "aria", "jenny", "samantha", "susan", "heera", "shruti",
  "swara", "lekha", "vani", "neelam", "hazel", "eva", "siri", "ava", "kendra",
  "laura", "tessa", "karen", "moira", "sonia", "priya",
];
const naturalVoiceHints = ["neural", "natural", "online", "premium"];
let activeAudio: HTMLAudioElement | null = null;
let activeAudioUrl: string | null = null;
let activeSpeechRequest: AbortController | null = null;

function isLikelyFemaleVoice(voice: SpeechSynthesisVoice): boolean {
  const name = voice.name.toLowerCase();
  return femaleVoiceHints.some((hint) => name.includes(hint));
}

function pickVoice(lang: string): SpeechSynthesisVoice | undefined {
  const norm = (value: string) => value.replace("_", "-").toLowerCase();
  const voices = window.speechSynthesis.getVoices();
  const exact = voices.filter((voice) => norm(voice.lang) === norm(lang));
  const candidates = exact.length
    ? exact
    : voices.filter((voice) => norm(voice.lang).startsWith(norm(lang).slice(0, 2)));
  return candidates.sort((left, right) => {
    const score = (voice: SpeechSynthesisVoice) => {
      const name = voice.name.toLowerCase();
      return (isLikelyFemaleVoice(voice) ? 100 : 0) +
        naturalVoiceHints.filter((hint) => name.includes(hint)).length * 10;
    };
    return score(right) - score(left);
  })[0];
}

// Turns web addresses in a message into short clickable links that open in a new tab.
function renderText(text: string) {
  return text.split(/(https?:\/\/[^\s]+)/g).map((part, index) => {
    if (!/^https?:\/\//.test(part)) return part;
    let label = part;
    try {
      label = `Open ${new URL(part).hostname.replace(/^www\./, "")}`;
    } catch {
      /* keep the raw text */
    }
    return (
      <a key={index} href={part} target="_blank" rel="noopener noreferrer">
        {label}
      </a>
    );
  });
}

function stopSpeechPlayback() {
  activeSpeechRequest?.abort();
  activeSpeechRequest = null;
  activeAudio?.pause();
  activeAudio = null;
  if (activeAudioUrl) URL.revokeObjectURL(activeAudioUrl);
  activeAudioUrl = null;
}

async function speak(rawText: string, onHint: (message: string) => void) {
  const text = rawText.replace(/https?:\/\/\S+/g, "").trim(); // never read a web address aloud
  if (!text) return;
  const isTelugu = /[\u0C00-\u0C7F]/.test(text);
  const language = isTelugu ? "Telugu" : "English";
  const locale = isTelugu ? "te-IN" : "en-IN";
  stopSpeechPlayback();
  if ("speechSynthesis" in window) window.speechSynthesis.cancel();
  const controller = new AbortController();
  activeSpeechRequest = controller;
  onHint(`Generating Edge-TTS ${language} voice...`);
  try {
    const response = await fetch("/api/speech/synthesize", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
      signal: controller.signal,
    });
    if (!response.ok) {
      let reason = "Edge-TTS speech request failed.";
      try {
        const payload: { detail?: unknown } = await response.json();
        if (typeof payload.detail === "string") reason = payload.detail;
      } catch {
        // Keep the generic reason if the server response is not JSON.
      }
      throw new Error(reason);
    }
    const audioUrl = URL.createObjectURL(await response.blob());
    if (activeSpeechRequest !== controller) {
      URL.revokeObjectURL(audioUrl);
      return;
    }
    activeAudioUrl = audioUrl;
    const audio = new Audio(audioUrl);
    activeAudio = audio;
    audio.onended = () => {
      if (activeAudioUrl === audioUrl) stopSpeechPlayback();
    };
    audio.onerror = () => {
      if (activeAudioUrl === audioUrl) {
        stopSpeechPlayback();
        onHint(`Edge-TTS ${language} audio could not play.`);
      }
    };
    onHint("");
    await audio.play();
  } catch (error) {
    if (!controller.signal.aborted) {
      const reason = (error instanceof Error ? error.message : "Speech generation failed").slice(0, 180);
      const fallbackVoice = "speechSynthesis" in window ? pickVoice(locale) : undefined;
      if (fallbackVoice && "speechSynthesis" in window) {
        const utterance = new SpeechSynthesisUtterance(text);
        utterance.lang = locale;
        utterance.voice = fallbackVoice;
        utterance.rate = 0.96;
        utterance.pitch = 1.05;
        window.speechSynthesis.speak(utterance);
        onHint(`Edge-TTS ${language} voice unavailable (${reason}); using the installed voice.`);
      } else {
        onHint(`Edge-TTS ${language} voice unavailable (${reason}).`);
      }
    }
  } finally {
    if (activeSpeechRequest === controller) activeSpeechRequest = null;
  }
}

export default function App() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [text, setText] = useState("");
  const [state, setState] = useState<AssistantState>("idle");
  const [detail, setDetail] = useState("Say Hey Kira");
  const [confirmation, setConfirmation] = useState<{ id: string; question: string } | null>(null);
  const [searchText, setSearchText] = useState("");
  const [searchResults, setSearchResults] = useState<SearchResult[]>([]);
  const [searchMessage, setSearchMessage] = useState("");
  const [searching, setSearching] = useState(false);
  const [folderScope, setFolderScope] = useState<FolderScope>({ name: null, path: null });
  const [voiceHint, setVoiceHint] = useState("");
  const [voiceOn, setVoiceOn] = useState(true);
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let cancelled = false;
    fetch("/api/folder/status")
      .then((response) => response.ok ? response.json() : null)
      .then((data) => {
        if (!cancelled && data) setFolderScope(data);
      })
      .catch(() => undefined);
    fetch("/api/history")
      .then((response) => {
        if (!response.ok) throw new Error("Could not load conversation");
        return response.json();
      })
      .then((data) => {
        if (!cancelled) setTurns(data.turns ?? []);
      })
      .catch(() => {
        if (!cancelled) setTurns([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    const events = new EventSource("/api/events");
    events.onmessage = (message) => {
      const payload = JSON.parse(message.data);
      const data = payload.data ?? {};
      if (payload.event === "state.changed") {
        setState(data.state ?? "ready");
        setDetail(data.detail ?? stateLabel[data.state as AssistantState] ?? "Ready");
      }
      if (payload.event === "transcript.final") {
        setTurns((old) => [...old, { id: crypto.randomUUID(), role: "user", text: data.text, createdAt: new Date().toISOString() }]);
      }
      if (payload.event === "response.final") {
        setTurns((old) => [...old, { id: crypto.randomUUID(), role: "assistant", text: data.text, createdAt: new Date().toISOString() }]);
      }
      if (payload.event === "speech.say") void speak(data.text ?? "", setVoiceHint);
      if (payload.event === "confirmation.requested") setConfirmation({ id: data.id, question: data.question });
      if (payload.event === "folder.changed") {
        setFolderScope({ name: data.name ?? null, path: data.path ?? null });
      }
    };
    return () => {
      events.close();
    };
  }, []);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [turns, detail]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const value = text.trim();
    if (!value) return;
    setText("");
    setTurns((old) => [...old, { id: crypto.randomUUID(), role: "user", text: value, createdAt: new Date().toISOString() }]);
    setState("thinking");
    setDetail("Thinking");
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: value }),
    });
    if (!response.ok) setState("error");
    const folderResponse = await fetch("/api/folder/status");
    if (folderResponse.ok) setFolderScope(await folderResponse.json());
  }

  async function toggleMic() {
    if (state === "listening") {
      await fetch("/api/voice/cancel", { method: "POST" });
      return;
    }
    const statusResponse = await fetch("/api/voice/status");
    if (statusResponse.ok) {
      const status = await statusResponse.json();
      if (!status.available) {
        setState("error");
        setDetail(status.error ? `Microphone unavailable: ${status.error}` : "Microphone unavailable");
        return;
      }
    }
    setState("listening");
    setDetail("Listening");
    const response = await fetch("/api/voice/start", { method: "POST" });
    if (!response.ok) {
      setState("error");
      setDetail("Could not start voice");
    }
  }

  async function answerConfirmation(approved: boolean) {
    await fetch("/api/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ approved, id: confirmation?.id }),
    });
    setConfirmation(null);
  }

  async function submitSearch(event: FormEvent) {
    event.preventDefault();
    const value = searchText.trim();
    if (!value) return;
    setSearching(true);
    setSearchMessage("");
    try {
      const response = await fetch("/api/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query: value }),
      });
      if (!response.ok) throw new Error("Search failed");
      const data = await response.json();
      setSearchResults(data.results ?? []);
      setFolderScope(data.scope ?? { name: null, path: null });
      setSearchMessage(data.results?.length ? `${data.results.length} result(s) found` : "No matching files or folders");
    } catch {
      setSearchResults([]);
      setSearchMessage("Could not search files");
    } finally {
      setSearching(false);
    }
  }

  useEffect(() => {
    fetch("/api/speech")
      .then((response) => (response.ok ? response.json() : null))
      .then((data) => {
        if (data) setVoiceOn(Boolean(data.enabled));
      })
      .catch(() => undefined);
  }, []);

  async function toggleVoice() {
    const next = !voiceOn;
    setVoiceOn(next);
    setVoiceHint("");
    if (!next) {
      stopSpeechPlayback();
      if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    }
    try {
      await fetch("/api/speech", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: next }),
      });
    } catch {
      /* the button still mutes this page */
    }
  }

  async function openSearchResult(index: number) {
    const response = await fetch("/api/search/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ index }),
    });
    if (!response.ok) return;
    setSearchResults([]);
    setSearchMessage("Opened selected item");
    const folderResponse = await fetch("/api/folder/status");
    if (folderResponse.ok) setFolderScope(await folderResponse.json());
  }

  return (
    <main className={`app state-${state}`}>
      <header className="topbar">
        <a className="brand" href="#" aria-label="Kira home">
          <span className="brand-mark" aria-hidden="true">
            <svg viewBox="0 0 32 32"><path d="M9 8v16m0-8 12-8m-8 10 9 6" /></svg>
          </span>
          <span className="brand-copy"><strong>Kira</strong><small>PERSONAL ASSISTANT</small></span>
        </a>
        <form className="document-search" onSubmit={submitSearch}>
          <svg className="search-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.8" cy="10.8" r="6.3" /><path d="m16 16 4.2 4.2" /></svg>
          {folderScope.name && (
            <span className="search-scope" title={folderScope.path ?? undefined}>
              {folderScope.name}
            </span>
          )}
          <input
            value={searchText}
            onChange={(event) => setSearchText(event.target.value)}
            placeholder="Search files or folders"
            aria-label="Search Documents"
          />
          <button type="submit" disabled={!searchText.trim() || searching} aria-label="Search">
            Search
          </button>
        </form>
        <div className="topbar-right">
          <button
            type="button"
            className="voice-toggle"
            onClick={toggleVoice}
            aria-pressed={!voiceOn}
            aria-label={voiceOn ? "Mute Kira's voice" : "Turn on Kira's voice"}
            title={voiceOn ? "Voice replies are on. Click to mute." : "Voice replies are off. Click to turn on."}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              {voiceOn
                ? <path d="M3 9v6h4l5 4V5L7 9H3Zm12.5-.5a5 5 0 0 1 0 7l1.4 1.4a7 7 0 0 0 0-9.8l-1.4 1.4Zm2.8-2.8a9 9 0 0 1 0 12.6l1.4 1.4a11 11 0 0 0 0-15.4l-1.4 1.4Z" />
                : <path d="M3 9v6h4l5 4V5L7 9H3Zm13 0 5 6m0-6-5 6" />}
            </svg>
          </button>
          <span className="header-status"><span className="status-dot" />{state === "idle" || state === "ready" ? "Ready" : stateLabel[state]}</span>
        </div>
      </header>

      {(searchResults.length > 0 || searchMessage) && (
        <section className="search-results" aria-live="polite">
          <div className="search-summary">
            {folderScope.name ? `Searching in ${folderScope.name}` : "Search results"}
            {searchMessage ? ` - ${searchMessage}` : ""}
          </div>
          {searchResults.map((result) => (
            <button className="search-result" key={result.path} onClick={() => openSearchResult(result.index)}>
              <span className="result-number">{result.index}</span>
              <span className="result-info">
                <strong>{result.name}</strong>
                <small>{result.kind}</small>
              </span>
              <span className="open-label">Open</span>
            </button>
          ))}
        </section>
      )}

      <section className="conversation" aria-label="Conversation">
        {turns.length === 0 && (
          <div className="empty">
            <div className="assistant-art">
              <svg className="pearl-orb" viewBox="0 0 280 280" role="img" aria-label="Kira's iridescent assistant orb">
                  <defs>
                    <radialGradient id="pearl-base" cx="47%" cy="37%" r="67%">
                      <stop offset="0" stopColor="#fff" />
                      <stop offset=".48" stopColor="#fbfcfc" />
                      <stop offset=".76" stopColor="#e9f1f2" />
                      <stop offset=".91" stopColor="#d8e9eb" />
                      <stop offset="1" stopColor="#f4eaf3" />
                    </radialGradient>
                    <linearGradient id="pearl-ribbon" x1="0" y1="0" x2="1" y2="1">
                      <stop stopColor="#f5c5e1" />
                      <stop offset=".35" stopColor="#b5ecf2" />
                      <stop offset=".7" stopColor="#fff" />
                      <stop offset="1" stopColor="#c8d6ff" />
                    </linearGradient>
                    <linearGradient id="pearl-edge" x1="0" y1="0" x2="1" y2="1">
                      <stop stopColor="#fff" />
                      <stop offset=".28" stopColor="#d4f1f4" />
                      <stop offset=".62" stopColor="#f3d9ec" />
                      <stop offset="1" stopColor="#c9dbf3" />
                    </linearGradient>
                    <radialGradient id="pearl-shine" cx="35%" cy="20%" r="75%">
                      <stop stopColor="#fff" stopOpacity=".98" />
                      <stop offset=".55" stopColor="#fff" stopOpacity=".4" />
                      <stop offset="1" stopColor="#fff" stopOpacity="0" />
                    </radialGradient>
                    <filter id="pearl-blur"><feGaussianBlur stdDeviation="5" /></filter>
                    <clipPath id="pearl-clip">
                      <path d="M143 23c18 1 30 14 43 25 15 13 27 28 32 47 5 18 2 34 8 52 6 18 2 32-10 48-12 17-28 25-47 34-18 9-35 15-54 9-20-6-38-16-52-31-15-16-25-35-27-56-2-20 1-41 10-59 9-19 25-34 44-46 17-11 34-24 53-23Z" />
                    </clipPath>
                  </defs>
                  <ellipse className="orb-shadow" cx="141" cy="245" rx="67" ry="12" />
                  <path className="orb-body" d="M143 23c18 1 30 14 43 25 15 13 27 28 32 47 5 18 2 34 8 52 6 18 2 32-10 48-12 17-28 25-47 34-18 9-35 15-54 9-20-6-38-16-52-31-15-16-25-35-27-56-2-20 1-41 10-59 9-19 25-34 44-46 17-11 34-24 53-23Z" />
                  <g clipPath="url(#pearl-clip)">
                    <ellipse cx="117" cy="76" rx="79" ry="52" fill="url(#pearl-shine)" filter="url(#pearl-blur)" />
                    <path d="M54 84c15-30 30-45 54-59 7-4 16 1 13 9-8 22-24 35-33 56-10 23-10 53-22 74-5 10-17 9-20-2-7-25-4-55 8-78Z" fill="url(#pearl-ribbon)" opacity=".72" />
                    <path d="M94 30c-16 21-26 41-29 66-4 28 4 57 21 78 7 9 2 21-10 19-16-3-28-19-34-33-12-30-10-65 5-94 10-19 27-35 47-44Z" fill="#fff" opacity=".53" />
                    <path d="M128 19c-10 27-12 51-6 78 6 27 23 50 26 78 1 12-10 20-20 12-22-17-38-40-44-67-9-40 4-81 34-108 5-5 13 1 10 7Z" fill="url(#pearl-edge)" opacity=".8" />
                    <path d="M170 27c-13 21-18 43-16 67 2 25 12 47 8 72-2 12-13 15-21 6-16-19-25-42-25-66 0-35 15-68 42-91 6-5 16 5 12 12Z" fill="#fff" opacity=".54" />
                    <path d="M203 54c-15 18-22 37-23 61-1 22 6 44 2 66-2 11-12 14-20 7-15-15-23-37-23-59 0-31 13-59 37-80 10-9 36-8 27 5Z" fill="url(#pearl-ribbon)" opacity=".5" />
                    <path d="M217 85c-14 16-21 34-20 55 1 21 10 39 5 58-2 9-12 11-18 4-13-14-19-34-18-53 1-29 14-55 36-72 8-6 22 0 15 8Z" fill="#fff" opacity=".66" />
                    <path d="M54 87c13-23 31-42 53-57M75 203c-18-17-29-39-33-63m78 96c20-17 28-39 29-62M188 201c14-13 23-29 29-47" fill="none" stroke="url(#pearl-edge)" strokeWidth="3" strokeLinecap="round" opacity=".85" />
                  </g>
                  <path className="orb-outline" d="M143 23c18 1 30 14 43 25 15 13 27 28 32 47 5 18 2 34 8 52 6 18 2 32-10 48-12 17-28 25-47 34-18 9-35 15-54 9-20-6-38-16-52-31-15-16-25-35-27-56-2-20 1-41 10-59 9-19 25-34 44-46 17-11 34-24 53-23Z" />
                  <ellipse cx="112" cy="71" rx="50" ry="27" fill="url(#pearl-shine)" opacity=".8" />
                </svg>
            </div>
          </div>
        )}
        {turns.map((turn) => (
          <article className={`turn ${turn.role}`} key={turn.id}>
            <div className="bubble">{renderText(turn.text)}</div>
          </article>
        ))}
        {confirmation && (
          <aside className="confirmation" role="alert">
            <p>{confirmation.question}</p>
            <div>
              <button onClick={() => answerConfirmation(false)}>Cancel · కాదు</button>
              <button className="confirm" onClick={() => answerConfirmation(true)}>Confirm · అవును</button>
            </div>
          </aside>
        )}
        <div ref={endRef} />
      </section>

      <footer className="bottom">
        <div className="status" role="status" aria-live="polite"><span className="status-pulse" />{voiceHint || detail}</div>
        <form className="composer" onSubmit={submit}>
          <button type="button" className="mic" onClick={toggleMic} aria-label={state === "listening" ? "Stop listening" : "Start listening"} title={state === "listening" ? "Stop listening" : "Talk to Kira"}>
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M12 14a3 3 0 0 0 3-3V5a3 3 0 1 0-6 0v6a3 3 0 0 0 3 3Zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-3.08A7 7 0 0 0 19 11h-2Z" />
            </svg>
          </button>
          <span className="composer-divider" />
          <input
            value={text}
            onChange={(event) => setText(event.target.value)}
            placeholder="Ask Kira"
            aria-label="Message Kira"
            maxLength={2000}
          />
          <button className="send-button" type="submit" aria-label="Send message" disabled={!text.trim()}>
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 20v-6l15-2-15-2V4l18 8-18 8Z" /></svg>
          </button>
        </form>
        <div className="composer-footnote"><span>✦</span> Kira can make mistakes. Check important information.</div>
      </footer>
    </main>
  );
}
