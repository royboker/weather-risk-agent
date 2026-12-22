import { useState, type FormEvent } from "react";
import { login } from "../api";

/** The password page. One shared password for the site; the server checks it and sets a
 *  signed cookie, so this page keeps nothing. */
export function Login({ onSignedIn }: { onSignedIn: () => void }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!password || sending) return;
    setSending(true);
    const problem = await login(password);
    setSending(false);
    if (problem) {
      setError(problem);
      setPassword("");
    } else {
      onSignedIn();
    }
  }

  return (
    <main className="mx-auto max-w-[420px] px-4 pt-16 sm:pt-24">
      <h1 className="text-[26px] leading-tight font-semibold tracking-[-0.01em]">Enter the site password</h1>
      <p className="mt-2 text-[15px] text-muted">This site is private. The password was sent with the link.</p>
      <form onSubmit={submit} className="mt-6">
        <label htmlFor="password" className="text-[13px] font-medium">Password</label>
        <input id="password" type="password" autoComplete="current-password" autoFocus required
               value={password} onChange={(e) => setPassword(e.target.value)}
               aria-invalid={error ? true : undefined} aria-describedby={error ? "password-error" : undefined}
               className="mt-1 block h-11 w-full rounded-md border border-rule bg-surface px-3 text-[16px] focus:border-data focus:outline-none" />
        {error && <p id="password-error" role="alert" className="mt-2 text-[14px] text-alert">{error}</p>}
        <button type="submit" disabled={!password || sending}
                className="mt-4 h-11 w-full rounded-md bg-data px-4 text-[15px] font-medium text-white hover:bg-data/90 disabled:opacity-50">
          {sending ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </main>
  );
}
