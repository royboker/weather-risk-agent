import { useEffect, useRef, useState } from "react";
import { checkSession, logout, streamChat } from "./api";
import { AnswerTurn, type Turn } from "./components/AnswerTurn";
import { Composer } from "./components/Composer";
import { Login } from "./components/Login";
import type { Step } from "./components/Steps";
import { STAGE_LABEL, toolLabel } from "./format";
import type { StreamEvent } from "./types";

// The four questions from the brief, then two more of the kinds the agent answers.
const EXAMPLES = [
  "Which hubs in the Midwest are most exposed to winter disruption?",
  "Compare Miami and Houston in terms of hurricane and flood exposure.",
  "What percentage of days in Denver last year had snowfall?",
  "Why is the Dallas hub's weather disruption risk high?",
  "Which hubs should we prioritize for investment?",
  "How likely is a tornado in the eastern US compared to Texas?",
];

const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** Apply one stream event to a turn. */
function step(t: Turn, e: StreamEvent): Turn {
  const close = (steps: Step[], state: Step["state"] = "done") =>
    steps.map((s) => (s.state === "active" ? { ...s, state } : s));
  switch (e.type) {
    case "status":
      return { ...t, steps: [...close(t.steps), { key: `s${t.steps.length}`, label: STAGE_LABEL[e.stage] ?? e.stage, state: "active" }] };
    case "tool_start":
      return { ...t, steps: [...close(t.steps), { key: `s${t.steps.length}`, label: toolLabel(e.name, e.args), state: "active" }] };
    case "tool_done": {
      const steps = [...t.steps];
      const i = steps.map((s) => s.state).lastIndexOf("active");
      if (i >= 0) steps[i] = { ...steps[i], state: e.ok ? "done" : "error", ms: e.ms, error: e.ok ? null : e.error };
      return { ...t, steps };
    }
    case "facts":
      return { ...t, facts: e.facts, charts: e.charts, hubNote: e.hub_note ?? null };
    case "answer":
      return { ...t, status: "done", response: e.response, steps: close(t.steps) };
    case "error":
      return { ...t, status: "error", error: e, steps: close(t.steps, "error") };
    default:
      return t;
  }
}

export default function App() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const session = useRef<string | null>(null);
  const input = useRef<HTMLTextAreaElement | null>(null);
  // Nothing is drawn until the server says whether the site cookie is valid: no flash of the chat.
  const [access, setAccess] = useState<"checking" | "in" | "out" | "error">("checking");

  useEffect(() => { checkSession().then(setAccess); }, []);

  async function ask(question: string) {
    const q = question.trim();
    if (!q || busy) return;
    const id = `turn-${Date.now()}`;
    const started = performance.now();
    setTurns((ts) => [...ts, { id, question: q, status: "running", steps: [], facts: [], charts: [] }]);
    setDraft("");
    setBusy(true);
    requestAnimationFrame(() =>
      document.getElementById(id)?.scrollIntoView({ behavior: reducedMotion() ? "auto" : "smooth", block: "start" }));
    await streamChat(q, session.current, (e) => {
      if (e.type === "error" && e.error === "login_required") setAccess("out");
      if (e.type === "session") session.current = e.session_id;
      if (e.type === "answer") session.current = e.response.session_id;
      setTurns((ts) => ts.map((t) => {
        if (t.id !== id) return t;
        const next = step(t, e);
        return e.type === "answer" ? { ...next, ms: Math.round(performance.now() - started) } : next;
      }));
    });
    setBusy(false);
  }

  async function signOut() {
    await logout();
    setTurns([]);
    session.current = null;
    setAccess("out");
  }

  function reset() {
    setTurns([]);
    session.current = null;
    window.scrollTo({ top: 0 });
  }

  return (
    <div className="min-h-screen pb-28">
      <header className="border-b border-rule bg-surface">
        <div className="mx-auto flex h-14 max-w-[1200px] items-center justify-between px-4 sm:px-6">
          <div className="flex items-center gap-2.5">
            <svg className="h-5 w-5" viewBox="0 0 16 16" aria-hidden="true">
              <rect width="16" height="16" rx="3" fill="#1F5F8B" />
              <path d="M3 11h3V7H3zm3.5 0h3V4h-3zm3.5 0h3V8h-3z" fill="#fff" />
            </svg>
            <span className="font-semibold">Hub weather risk</span>
          </div>
          {access === "in" && (
            <nav className="flex items-center gap-4 text-[14px]">
              {turns.length > 0 && (
                <button type="button" onClick={reset} disabled={busy} className="text-muted hover:text-ink disabled:opacity-50">
                  New conversation
                </button>
              )}
              <button type="button" onClick={signOut} disabled={busy} className="text-muted hover:text-ink disabled:opacity-50">
                Sign out
              </button>
            </nav>
          )}
        </div>
      </header>

      {access === "out" && <Login onSignedIn={() => setAccess("in")} />}
      {access === "error" && (
        <main className="mx-auto max-w-[420px] px-4 pt-16 sm:pt-24" role="alert">
          <h1 className="text-[22px] font-semibold">The server can't be reached</h1>
          <p className="mt-2 text-muted">Check your internet connection, then try again.</p>
          <button type="button" onClick={() => { setAccess("checking"); checkSession().then(setAccess); }}
                  className="mt-4 h-11 rounded-md bg-data px-4 text-[15px] font-medium text-white hover:bg-data/90">
            Try again
          </button>
        </main>
      )}
      {access === "in" && (<>
      <main className="mx-auto max-w-[1200px] px-4 sm:px-6">
        {turns.length === 0 ? (
          <section className="mx-auto max-w-[760px] pt-7 pb-8 sm:pt-20">
            <h1 className="text-[28px] leading-tight font-semibold tracking-[-0.01em] sm:text-[36px]">
              Which places face the most weather hazards?
            </h1>
            <p className="mt-3 max-w-[60ch] text-[16px] text-muted">
              Ask about any US city, state or region. The numbers come from NOAA and FEMA, and the AI only explains them.
            </p>
            <div className="mt-6 grid gap-2 sm:grid-cols-2">
              {EXAMPLES.map((q) => (
                <button key={q} type="button" onClick={() => ask(q)} disabled={busy}
                        className="rounded-md border border-rule bg-surface px-3.5 py-2.5 text-left text-[14px] hover:border-data hover:text-data disabled:opacity-50">
                  {q}
                </button>
              ))}
            </div>
          </section>
        ) : (
          <div className="space-y-6 pt-6 pb-8">
            {turns.map((t) => <AnswerTurn key={t.id} turn={t} busy={busy} onAsk={ask} />)}
          </div>
        )}
      </main>

      <Composer value={draft} onChange={setDraft} onSubmit={() => ask(draft)} busy={busy} inputRef={input} />
      </>)}
    </div>
  );
}
