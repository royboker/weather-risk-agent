export type View = "data" | "estimate";

export interface Fact {
  id: string;
  label: string;
  value: number | null;
  unit: string;
  view: View;
  method: "published" | "measured" | "computed";
  source: string;
  period?: string | null;
  note?: string | null;
  main: boolean;
}

export interface ChartBar { label: string; value: number | null; unit: string; fact_id: string; group?: string | null; rank?: number | null }
export interface Chart { id: string; title: string; view: View; unit: string; bars: ChartBar[]; series?: boolean }

export interface ToolTrace { name: string; args: Record<string, unknown>; ok: boolean; ms: number; error?: string | null }

export interface ChatAnswer {
  answer_type: string;
  headline: string;
  premise_check?: string | null;
  data: { summary: string; facts: Fact[]; sources: string[] };
  estimate?: { summary: string; basis: string; facts: Fact[]; uncertainty: string[] } | null;
  assumptions: string[];
  limits: string[];
  unknowns: string[];
  data_coverage?: { level: "good" | "partial" | "poor"; reasons: string[] } | null;
  hub_note?: string | null;
  follow_ups: string[];
}

export interface ChatResponse {
  session_id: string;
  answer: ChatAnswer;
  grounding: { ok: boolean; repaired: boolean; fallback: boolean; problems: string[] };
  tools: ToolTrace[];
  timings_ms: Record<string, number>;
  model: string;
  facts: Fact[];
  charts: Chart[];
}

export interface ApiError { status: number; error: string; message: string; retry_after_s?: number }

export type StreamEvent =
  | { type: "session"; session_id: string }
  | { type: "status"; stage: "planning" | "writing" | "repairing" | "more_data" }
  | { type: "tool_start"; name: string; args: Record<string, unknown> }
  | ({ type: "tool_done" } & ToolTrace)
  | { type: "facts"; facts: Fact[]; charts: Chart[]; hub_note?: string | null }
  | { type: "answer"; response: ChatResponse }
  | ({ type: "error" } & ApiError)
  | { type: "done" };
