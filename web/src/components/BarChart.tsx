import type { Chart } from "../types";
import { formatShort } from "../format";

/** Horizontal bars built by code from facts. Data is solid ink; our estimate is hatched.
 *  All rows share one grid, so every bar is drawn on the same scale. A bar with no value
 *  says "no data" and is never drawn as zero. In a simple chart (no groups, no ranks) the
 *  zeros are listed on one line instead of as empty bars, to keep answers short. */
export function BarChart({ chart }: { chart: Chart }) {
  const est = chart.view === "estimate";
  // A year-by-year series keeps every year in place, zeros included.
  const simple = !chart.series && chart.bars.every((b) => !b.group && b.rank == null);
  const zeros = simple ? chart.bars.filter((b) => b.value === 0) : [];
  const bars = simple ? chart.bars.filter((b) => b.value !== 0) : chart.bars;
  const max = Math.max(0, ...bars.map((b) => b.value ?? 0));
  let lastGroup: string | null | undefined;
  return (
    <figure className="min-w-0">
      <figcaption className="mb-2 text-[13px] font-medium text-ink">{chart.title}</figcaption>
      {/* Phone: name and value on one line, the bar full width below. Wider: one shared grid
          (subgrid), label | bar | value. Either way every track has the same width. */}
      <div className="grid grid-cols-1 gap-y-2 text-[13px] sm:grid-cols-[minmax(0,10rem)_minmax(0,1fr)_auto] sm:gap-x-2 sm:gap-y-1.5">
        {bars.map((b) => {
          const pct = b.value && max ? Math.max(1.5, (b.value / max) * 100) : 0;
          const heading = b.group && b.group !== lastGroup;
          lastGroup = b.group;
          return [
            heading && (
              <div key={`g-${b.fact_id}`} className="mt-2 text-xs font-medium text-muted first:mt-0 sm:col-span-3">{b.group}</div>
            ),
            <div key={b.fact_id} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2 gap-y-1 sm:col-span-3 sm:grid-cols-subgrid">
              <span className="truncate text-muted" title={b.label}>
                {b.rank != null && <span className="mr-1.5 inline-block min-w-[1.25rem] text-right tabular-nums text-faint">{b.rank}</span>}
                {b.label}
              </span>
              <span className={`col-start-2 row-start-1 whitespace-nowrap text-right tabular-nums sm:col-start-3 ${b.value === null ? "text-faint" : ""}`}>
                {formatShort(b.value, b.unit)}
              </span>
              <span className="relative col-span-2 h-2.5 overflow-hidden rounded-[2px] bg-track sm:col-span-1 sm:col-start-2 sm:row-start-1 sm:h-3" aria-hidden="true">
                {b.value !== null && (
                  <span className={`absolute inset-y-0 left-0 rounded-[2px] ${est ? "hatch" : "bg-data"}`}
                        style={{ width: `${pct}%` }} />
                )}
              </span>
            </div>,
          ];
        })}
      </div>
      {zeros.length > 0 && (
        <p className="mt-2 text-xs text-muted">Zero in the data: {zeros.map((b) => b.label).join(", ")}</p>
      )}
    </figure>
  );
}
