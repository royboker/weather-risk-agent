import { useState } from "react";
import type { Fact, View } from "../types";
import { sourceLine, valueParts } from "../format";

const FIRST_ROWS = 5;

/** Facts from code. First: the main rows (marked by code) that the checked text cites, or
 *  before the text arrives, the main rows. "Show all" adds every other fact from the same
 *  lookups. A fact repeated by a second lookup (same label, value and unit) is listed once. */
export function FactsTable({ facts: raw, cited, view }: { facts: Fact[]; cited: string[] | null; view: View }) {
  const [all, setAll] = useState(false);
  const seen = new Set<string>();
  const facts = raw.filter((f) => {
    const k = `${f.label}|${f.value}|${f.unit}`;
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
  if (!facts.length) return null;
  const citedSet = new Set(cited ?? []);
  const isCited = (f: Fact) => citedSet.has(f.id) || raw.some((r) => citedSet.has(r.id) && r.label === f.label && r.value === f.value);
  let primary = facts.filter((f) => f.main && (!cited || isCited(f)));
  if (!primary.length && cited) primary = facts.filter(isCited);
  if (!primary.length) primary = facts;
  primary = primary.slice(0, FIRST_ROWS);
  const rest = facts.filter((f) => !primary.includes(f));
  const est = view === "estimate";
  return (
    <div className="min-w-0">
      <table className="w-full border-collapse text-[13px]">
        <caption className="sr-only">{est ? "Our estimate: facts from code" : "Data: facts from code"}</caption>
        <thead>
          <tr className="text-left text-xs text-muted">
            <th scope="col" className="pb-1.5 font-medium">{est ? "Estimate facts" : "Facts"}, from code</th>
            <th scope="col" className="pb-1.5 text-right font-medium">Value</th>
          </tr>
        </thead>
        <tbody>{primary.map((f) => <Row key={f.id} f={f} est={est} />)}</tbody>
        {all && rest.length > 0 && (
          <tbody>
            <tr><td colSpan={2} className="pt-4 pb-1 text-xs text-muted">Other facts from the same lookups</td></tr>
            {rest.map((f) => <Row key={f.id} f={f} est={est} />)}
          </tbody>
        )}
      </table>
      {rest.length > 0 && (
        <button type="button" onClick={() => setAll(!all)} aria-expanded={all}
                className={`mt-2 text-[13px] font-medium underline-offset-2 hover:underline ${est ? "text-est-ink" : "text-data"}`}>
          {all ? "Show fewer facts" : `Show all ${facts.length} facts`}
        </button>
      )}
    </div>
  );
}

function Row({ f, est }: { f: Fact; est: boolean }) {
  const [num, unit] = valueParts(f.value, f.unit);
  return (
    <tr className={`border-t align-top ${est ? "border-est/25" : "border-rule"}`}>
      <td className="py-1.5 pr-3">
        <div>{f.label}</div>
        {/* On a phone the source is one line (tap for the rest); wider screens show it all. */}
        <div className="line-clamp-1 text-xs text-faint sm:line-clamp-none" title={sourceLine(f) + (f.note ? `. ${f.note}` : "")}>
          {sourceLine(f)}{f.note ? `. ${f.note}` : ""}
        </div>
      </td>
      <td className="py-1.5 text-right tabular-nums">
        <div className={`whitespace-nowrap font-medium ${f.value === null ? "text-faint" : ""}`}>{num}</div>
        {unit && unit !== "rank" && <div className="whitespace-nowrap text-xs text-muted">{unit}</div>}
      </td>
    </tr>
  );
}
