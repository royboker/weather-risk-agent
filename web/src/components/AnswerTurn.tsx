import type { ReactNode } from "react";
import type { ApiError, Chart, ChatResponse, Fact, View } from "../types";
import { BarChart } from "./BarChart";
import { FactsTable } from "./FactsTable";
import { Steps, type Step } from "./Steps";

export interface Turn {
  id: string;
  question: string;
  status: "running" | "done" | "error";
  steps: Step[];
  facts: Fact[];
  charts: Chart[];
  hubNote?: string | null;
  response?: ChatResponse;
  error?: ApiError;
  ms?: number;
}

export function AnswerTurn({ turn, busy, onAsk }: { turn: Turn; busy: boolean; onAsk: (q: string) => void }) {
  const r = turn.response;
  const a = r?.answer;
  const facts = r?.facts ?? turn.facts;
  const charts = r?.charts ?? turn.charts;
  const of = (v: View) => [facts.filter((f) => f.view === v), charts.filter((c) => c.view === v)] as const;
  const [dataFacts, dataCharts] = of("data");
  const [estFacts, estCharts] = of("estimate");
  const fallback = r?.grounding.fallback;
  const noFacts = facts.length === 0 && charts.length === 0;
  const showData = (!!a && !noFacts) || dataFacts.length > 0;
  const showEstimate = a ? !!a.estimate : estFacts.length > 0 || estCharts.length > 0;
  const lookups = (r?.tools ?? []).length;
  const hubNote = a ? a.hub_note : turn.hubNote;
  const stopped = turn.status === "error"; // the figures came, the explanation never will

  return (
    <article id={turn.id} className="scroll-mt-20 rounded-md border border-rule bg-surface p-4 sm:p-6"
             aria-busy={turn.status === "running"}>
      <p className="text-[14px] font-medium text-muted">{turn.question}</p>

      {turn.status === "running" && (
        <div className="mt-3"><Steps steps={turn.steps} live /></div>
      )}
      {turn.status === "error" && turn.error && (
        <ErrorNote error={turn.error} onRetry={busy ? undefined : () => onAsk(turn.question)} />
      )}

      {a && (
        <>
          <h2 className="mt-2 max-w-[70ch] text-[19px] font-semibold leading-snug sm:text-[22px]">{a.headline}</h2>
          {r!.grounding.ok && !fallback && !noFacts && (
            <p className="mt-1.5 flex items-center gap-1.5 text-[13px] text-ok">
              <svg className="h-3.5 w-3.5" viewBox="0 0 16 16" aria-hidden="true">
                <path d="M3 8.5l3 3 7-7" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
              Numbers in the text were checked against the figures from code
            </p>
          )}
          {fallback && (
            <p className="mt-2 max-w-[70ch] rounded-md bg-page px-3 py-2 text-[14px] text-muted">
              The written explanation didn't pass the number check, so only the figures from code are shown.
            </p>
          )}
          {noFacts && <p className="mt-3 max-w-[70ch]">{a.data.summary}</p>}
          {a.premise_check && <p className="mt-3 max-w-[70ch] border-l-2 border-rule pl-3 text-[14px]">{a.premise_check}</p>}
        </>
      )}

      {showData && (
        <ViewRow view="data" summary={fallback ? FALLBACK_NOTE : a?.data.summary} facts={dataFacts} charts={dataCharts}
                 cited={a ? a.data.facts.map((f) => f.id) : null} note={hubNote} stopped={stopped}
                 extra={a && (
                   <>
                     {a.data.sources.length > 0 && <Sources sources={a.data.sources} />}
                     {a.data_coverage && <Coverage coverage={a.data_coverage} />}
                   </>
                 )} />
      )}
      {showEstimate && (
        <ViewRow view="estimate" summary={fallback ? FALLBACK_NOTE : a?.estimate?.summary} facts={estFacts} charts={estCharts}
                 cited={a?.estimate ? a.estimate.facts.map((f) => f.id) : null} stopped={stopped}
                 extra={a?.estimate && (
                   <>
                     <p className="mt-2 text-xs text-est-ink/80">{sentenceCase(a.estimate.basis.replace(/^Our estimate, not measured:\s*/i, ""))}</p>
                     {a.estimate.uncertainty.length > 0 && (
                       <div className="mt-3 text-[13px]">
                         <h4 className="font-semibold text-est-ink">Uncertainty of this estimate</h4>
                         <ul className="mt-1 list-disc space-y-0.5 pl-5 text-est-ink/90">
                           {a.estimate.uncertainty.map((x) => <li key={x}>{x}</li>)}
                         </ul>
                       </div>
                     )}
                   </>
                 )} />
      )}

      {a && <Notes r={r!} />}

      {a && a.follow_ups.length > 0 && (
        <div className="mt-5">
          <h3 className="text-[13px] font-medium text-muted">Ask next</h3>
          <div className="mt-2 flex flex-wrap gap-2">
            {a.follow_ups.map((q) => (
              <button key={q} type="button" disabled={busy} onClick={() => onAsk(q)}
                      className="rounded-md border border-rule px-3 py-1.5 text-left text-[13px] hover:border-data hover:text-data disabled:opacity-50">
                {q}
              </button>
            ))}
          </div>
        </div>
      )}

      {r && (
        <details className="mt-5 text-[13px] text-muted">
          <summary>How this was answered: {lookups} {lookups === 1 ? "lookup" : "lookups"} in {((turn.ms ?? r.timings_ms.request ?? 0) / 1000).toFixed(1)} s</summary>
          <div className="mt-2"><Steps steps={turn.steps} /></div>
        </details>
      )}
    </article>
  );
}

const FINAL = "The figures here are final: they come from code, not from the language model.";

function ViewRow({ view, summary, facts, charts, cited, extra, note, stopped }: {
  view: View; summary?: string; facts: Fact[]; charts: Chart[]; cited: string[] | null; extra?: ReactNode;
  note?: string | null; stopped?: boolean;
}) {
  const est = view === "estimate";
  const waiting = stopped
    ? `No explanation: the request stopped before it was written.${est ? "" : ` ${FINAL}`}`
    : `The explanation is being written.${est ? "" : ` ${FINAL}`}`;
  return (
    <section className={`relative mt-5 grid gap-5 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)] lg:gap-8 ${
      est ? "rounded-md bg-est-soft py-4 pr-4 pl-5 sm:py-5 sm:pr-5 sm:pl-6" : "border-t border-rule pt-5"}`}>
      {est && <span aria-hidden="true" className="hatch-edge absolute top-0 bottom-0 left-0 w-1.5 rounded-l-md" />}
      <div className="min-w-0 lg:sticky lg:top-4 lg:self-start">
        <h3 className={`text-[13px] font-semibold ${est ? "text-est-ink" : "text-data"}`}>
          {est ? "Our estimate, not measured" : "From the data"}
        </h3>
        {summary
          ? <p className="mt-1.5 max-w-[65ch]">{summary}</p>
          : <p className="mt-1.5 max-w-[60ch] text-muted">{waiting}</p>}
        {extra}
      </div>
      <div className="min-w-0 space-y-5">
        {note && <p className="text-[13px] text-muted">{note}</p>}
        {charts.map((c) => <BarChart key={c.id} chart={c} />)}
        <FactsTable facts={facts} cited={cited} view={view} />
      </div>
    </section>
  );
}

function Sources({ sources }: { sources: string[] }) {
  if (sources.length <= 3) return <p className="mt-2 text-xs text-faint">Sources: {sources.join("; ")}</p>;
  return (
    <details className="mt-2 text-xs text-faint">
      <summary>Sources: {sources[0]} and {sources.length - 1} more</summary>
      <ul className="mt-1 list-disc space-y-0.5 pl-4">{sources.slice(1).map((s) => <li key={s}>{s}</li>)}</ul>
    </details>
  );
}

const sentenceCase = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

// On a fallback the code-built summary only lists the facts, which the table already shows.
const FALLBACK_NOTE = "No written explanation: the figures are in the table.";

// Data coverage: how complete the data is. Good is green; partial and poor are flagged.
const COVERAGE_DOT: Record<string, string> = { good: "bg-ok", partial: "bg-faint", poor: "bg-alert" };

function Coverage({ coverage }: { coverage: NonNullable<ChatResponse["answer"]["data_coverage"]> }) {
  return (
    <div className="mt-3 text-[13px]">
      <h4 className="flex items-center gap-2 font-semibold">
        <span className={`h-2 w-2 rounded-full ${COVERAGE_DOT[coverage.level]}`} aria-hidden="true" />
        Data coverage: {coverage.level}
      </h4>
      {coverage.reasons.length > 0 && (
        <ul className="mt-1 list-disc space-y-0.5 pl-5 text-muted">{coverage.reasons.map((x) => <li key={x}>{x}</li>)}</ul>
      )}
    </div>
  );
}

function Notes({ r }: { r: ChatResponse }) {
  const a = r.answer;
  const more = a.limits.length + a.unknowns.length;
  if (a.assumptions.length === 0 && more === 0) return null;
  return (
    <div className="mt-5 border-t border-rule pt-4 text-[14px]">
      {a.assumptions.length > 0 && (
        <div>
          <h3 className="text-[13px] font-semibold">Assumptions</h3>
          <ul className="mt-1 list-disc space-y-0.5 pl-5 text-muted">{a.assumptions.map((x) => <li key={x}>{x}</li>)}</ul>
        </div>
      )}
      {more > 0 && (
        <details className="mt-4">
          <summary className="text-[13px] font-semibold">Limits and what the data can't tell you ({more})</summary>
          <ul className="mt-2 list-disc space-y-1 pl-5 text-muted">
            {a.limits.map((x) => <li key={x}>{x}</li>)}
            {a.unknowns.map((x) => <li key={x}>{x}</li>)}
          </ul>
        </details>
      )}
    </div>
  );
}

const ERROR_TITLE: Record<string, string> = {
  rate_limited: "Too many questions in a minute",
  login_required: "Your sign-in has expired",
  daily_cap: "Today's question limit is reached",
  model_unavailable: "The language model isn't answering",
  network: "The server can't be reached",
  interrupted: "The answer was cut off",
  internal_error: "Something went wrong on the server",
};

function ErrorNote({ error, onRetry }: { error: ApiError; onRetry?: () => void }) {
  return (
    <div role="alert" className="mt-3 rounded-md border border-alert/30 bg-alert-soft px-4 py-3 text-[14px]">
      <p className="font-semibold text-alert">{ERROR_TITLE[error.error] ?? "The question couldn't be answered"}</p>
      <p className="mt-0.5 text-ink">{error.message}</p>
      {onRetry && error.error !== "daily_cap" && (
        <button type="button" onClick={onRetry} className="mt-2 text-[13px] font-medium text-data underline-offset-2 hover:underline">
          Ask again
        </button>
      )}
    </div>
  );
}
