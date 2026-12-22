import type { ApiError, StreamEvent } from "./types";

/** "in" when the site cookie is valid, "out" when the server asks for the password. */
export async function checkSession(): Promise<"in" | "out" | "error"> {
  try {
    const r = await fetch("/api/session");
    return r.ok ? "in" : r.status === 401 ? "out" : "error";
  } catch {
    return "error";
  }
}

/** Send the shared password. On success the server sets an HttpOnly cookie; the password is
 *  never stored by the page. Returns null on success, or the message to show. */
export async function login(password: string): Promise<string | null> {
  let r: Response;
  try {
    r = await fetch("/api/login", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ password }),
    });
  } catch {
    return "The server can't be reached. Check your internet connection and try again.";
  }
  if (r.ok) return null;
  try {
    const body = await r.json();
    if (typeof body.message === "string") return body.message;
  } catch { /* not JSON */ }
  return `The server answered with HTTP ${r.status}.`;
}

export async function logout(): Promise<void> {
  try { await fetch("/api/logout", { method: "POST" }); } catch { /* signed out locally anyway */ }
}

/** POST a question and call onEvent for each server-sent event. A refused request (429, 503)
 *  and a dropped connection both arrive as an "error" event, so the caller has one path. */
export async function streamChat(message: string, sessionId: string | null,
                                 onEvent: (e: StreamEvent) => void): Promise<void> {
  let r: Response;
  try {
    r = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ message, session_id: sessionId }),
    });
  } catch {
    onEvent({ type: "error", status: 0, error: "network",
              message: "Check your internet connection, then ask again." });
    return;
  }
  if (!r.ok || !r.body) {
    let body: Partial<ApiError> = {};
    try { body = await r.json(); } catch { /* not JSON */ }
    const detail = Array.isArray((body as { detail?: unknown }).detail)
      ? "The question can't be empty or longer than 2,000 characters." : undefined;
    onEvent({ type: "error", status: r.status, error: body.error ?? `http_${r.status}`,
              message: body.message ?? detail ?? `The server answered with HTTP ${r.status}.`,
              retry_after_s: body.retry_after_s });
    return;
  }
  const reader = r.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finished = false;
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let cut;
      while ((cut = buffer.indexOf("\n\n")) >= 0) {
        const chunk = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        const line = chunk.split("\n").find((l) => l.startsWith("data: "));
        if (!line) continue;
        const event = JSON.parse(line.slice(6)) as StreamEvent;
        if (event.type === "done") finished = true;
        onEvent(event);
      }
    }
  } catch {
    /* connection dropped: reported below */
  }
  if (!finished) {
    onEvent({ type: "error", status: 0, error: "interrupted",
              message: "The connection dropped before the answer arrived. Please ask again." });
  }
}
