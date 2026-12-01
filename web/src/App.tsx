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

function pickVoice(lang: string): SpeechSynthesisVoice | undefined {
  const norm = (value: string) => value.replace("_", "-").toLowerCase();
  const voices = window.speechSynthesis.getVoices();
  return (
    voices.find((voice) => norm(voice.lang) === norm(lang)) ??
    voices.find((voice) => norm(voice.lang).startsWith(norm(lang).slice(0, 2)))
  );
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

// Speaks a reply with a Telugu voice for Telugu text and an English voice otherwise.
function speak(rawText: string, onHint: (message: string) => void) {
  const text = rawText.replace(/https?:\/\/\S+/g, "").trim(); // never read a web address aloud
  if (!text || !("speechSynthesis" in window)) return;
  const lang = /[\u0C00-\u0C7F]/.test(text) ? "te-IN" : "en-IN";
  const voice = pickVoice(lang);
  if (!voice && lang === "te-IN") {
    onHint("No Telugu voice found. Add Telugu in Windows Settings > Time & language > Speech.");
    return;
  }
  onHint("");
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = lang;
  if (voice) utterance.voice = voice;
  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(utterance);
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
      if (payload.event === "speech.say") speak(data.text ?? "", setVoiceHint);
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
    if (!next && "speechSynthesis" in window) window.speechSynthesis.cancel();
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
            <section className="welcome-card">
              <div className="welcome-copy">
                <span className="eyebrow"><span /> YOUR PERSONAL ASSISTANT</span>
                <h1>A little help<br />goes a long way.</h1>
                <p>Hi, I’m Kira. Ask me a question, find a file, or tell me what you need to get done.</p>
                <div className="welcome-note"><span className="sparkle">✦</span> Here whenever you need me</div>
              </div>
              <div className="assistant-art" aria-hidden="true">
                <div className="art-glow" />
                <div className="art-orbit orbit-one" />
                <div className="art-orbit orbit-two" />
                <div className="art-spark spark-one">✦</div>
                <div className="art-spark spark-two">✧</div>
                <svg className="robot-illustration" viewBox="0 0 360 280">
                  <defs>
                    <linearGradient id="laptop" x1="0" x2="1" y1="0" y2="1"><stop stopColor="#8295ff" /><stop offset="1" stopColor="#5869d8" /></linearGradient>
                    <linearGradient id="robot" x1="0" x2="1" y1="0" y2="1"><stop stopColor="#fff" /><stop offset="1" stopColor="#dce4ff" /></linearGradient>
                    <linearGradient id="screen" x1="0" x2="1"><stop stopColor="#263b93" /><stop offset="1" stopColor="#384da7" /></linearGradient>
                    <filter id="soft-shadow" x="-30%" y="-30%" width="160%" height="180%"><feGaussianBlur stdDeviation="9" /></filter>
                  </defs>
                  <ellipse cx="183" cy="238" rx="125" ry="15" fill="#192c80" opacity=".22" filter="url(#soft-shadow)" />
                  <path d="M68 207h231l17 18H48l20-18Z" fill="url(#laptop)" />
                  <path d="M79 210h207l8 9H69l10-9Z" fill="#cbd5ff" opacity=".78" />
                  <path d="M48 225h268l-19 9H65l-17-9Z" fill="#3449a6" />
                  <path d="M134 210h98l-8 7h-82l-8-7Z" fill="#6579df" />
                  <rect x="95" y="146" width="177" height="62" rx="8" fill="#5269d2" opacity=".34" />
                  <rect x="105" y="154" width="156" height="49" rx="5" fill="url(#screen)" opacity=".8" />
                  <path d="M117 166h43m-43 8h71m-71 8h53" stroke="#90a5ff" strokeWidth="3" strokeLinecap="round" opacity=".8" />
                  <circle cx="239" cy="167" r="9" fill="#a5f2ee" opacity=".85" />
                  <path d="M168 151c-13 9-22 26-23 42l-16 13c-5 4-12-1-10-7l10-36c5-18 17-28 34-33Z" fill="url(#robot)" />
                  <path d="M185 151c16 8 24 21 29 38l28-22c5-4 12 0 10 6l-12 30c-3 7-10 11-18 10l-39-5c-17-2-29-14-31-30l-3-15 17-18Z" fill="url(#robot)" />
                  <rect x="144" y="72" width="107" height="87" rx="37" fill="url(#robot)" />
                  <rect x="152" y="80" width="91" height="69" rx="30" fill="#30469d" />
                  <circle cx="179" cy="111" r="5" fill="#b9f4f1" />
                  <circle cx="216" cy="111" r="5" fill="#b9f4f1" />
                  <path d="M181 127c7 9 24 9 32 0" fill="none" stroke="#b9f4f1" strokeWidth="3.5" strokeLinecap="round" />
                  <path d="M142 102h-9a9 9 0 0 0 0 18h10m110-18h9a9 9 0 0 1 0 18h-10" fill="none" stroke="#e8edff" strokeWidth="8" strokeLinecap="round" />
                  <circle cx="207" cy="84" r="3" fill="#96a9ff" />
                </svg>
                <div className="art-tag"><span className="tag-spark">✦</span> Ready to help</div>
              </div>
            </section>
            <div className="suggestions">
              <div className="suggestions-heading"><span>TRY ASKING</span><span className="suggestion-line" /></div>
              <div className="suggestion-grid">
                {[
                  ["⌕", "Find a document", "Search files on my computer"],
                  ["✧", "Help me plan", "Break down a task into steps"],
                  ["↗", "Look something up", "Get a quick answer online"],
                ].map(([icon, title, prompt]) => (
                  <button className="suggestion-card" key={title} onClick={() => setText(prompt)}>
                    <span className="suggestion-icon">{icon}</span>
                    <span className="suggestion-text"><strong>{title}</strong><small>{prompt}</small></span>
                    <span className="suggestion-arrow">↗</span>
                  </button>
                ))}
              </div>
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
