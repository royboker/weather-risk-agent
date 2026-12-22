export interface Step {
  key: string;
  label: string;
  state: "active" | "done" | "error";
  ms?: number;
  error?: string | null;
}

/** What the agent is doing, as it happens. */
export function Steps({ steps, live = false }: { steps: Step[]; live?: boolean }) {
  return (
    <ol className="space-y-1 text-[13px]" aria-live={live ? "polite" : undefined}>
      {steps.map((s) => (
        <li key={s.key} className="flex items-start gap-2">
          <Icon state={s.state} />
          <span className={s.state === "active" ? "text-ink" : "text-muted"}>
            {s.label}
            {s.state === "done" && s.ms !== undefined && <span className="text-faint"> {(s.ms / 1000).toFixed(1)} s</span>}
            {s.error && <span className="text-alert"> ({s.error})</span>}
          </span>
        </li>
      ))}
    </ol>
  );
}

function Icon({ state }: { state: Step["state"] }) {
  if (state === "active")
    return <span className="pulse mt-[7px] h-2 w-2 shrink-0 rounded-full bg-data" aria-label="in progress" />;
  if (state === "error")
    return (
      <svg className="mt-[3px] h-3.5 w-3.5 shrink-0 text-alert" viewBox="0 0 16 16" aria-label="failed">
        <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      </svg>
    );
  return (
    <svg className="mt-[3px] h-3.5 w-3.5 shrink-0 text-ok" viewBox="0 0 16 16" aria-label="done">
      <path d="M3 8.5l3 3 7-7" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
