import type { Fact } from "./types";

const nf = new Intl.NumberFormat("en-US", { maximumFractionDigits: 3 });

/** A fact's value with its unit, as code rounded it. No value is "no data", never 0. */
export function formatValue(value: number | null, unit: string): string {
  if (value === null || value === undefined) return "no data";
  const rank = unit.match(/^rank of (\d+)$/);
  if (rank) return `${nf.format(value)} of ${rank[1]}`;
  if (unit === "%") return `${nf.format(value)}%`;
  if (unit === "times") return `${nf.format(value)}×`;
  if (unit === "percentage points") return `${nf.format(value)} pts`;
  return `${nf.format(value)} ${unit}`;
}

/** Short units for chart labels. */
export function shortUnit(unit: string): string {
  return unit
    .replace("heavy-snow-day equivalents/yr", "snow-day eq./yr")
    .replace("events/yr", "events/yr")
    .replace("per year", "/yr");
}

/** [number part, unit part] for table cells, so long units can sit on their own line. */
export function valueParts(value: number | null, unit: string): [string, string] {
  if (value === null || value === undefined) return ["no data", ""];
  const rank = unit.match(/^rank of (\d+)$/);
  if (rank) return [`${nf.format(value)} of ${rank[1]}`, "rank"];
  if (unit === "%") return [`${nf.format(value)}%`, ""];
  if (unit === "times") return [`${nf.format(value)}×`, ""];
  if (value === 1 && SINGULAR[unit]) return ["1", SINGULAR[unit]];
  return [nf.format(value), unit.replace("heavy-snow-day equivalents/yr", "heavy-snow-day eq./yr")];
}

const SINGULAR: Record<string, string> = { declarations: "declaration", days: "day", hubs: "hub",
                                           counties: "county", states: "state" };

export function formatShort(value: number | null, unit: string): string {
  if (value === null || value === undefined) return "no data";
  const u = value === 1 && SINGULAR[unit] ? SINGULAR[unit] : shortUnit(unit);
  return `${nf.format(value)} ${u}`;
}

export function formatNumber(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined) return "no data";
  return value.toLocaleString("en-US", { maximumFractionDigits: digits });
}

export function sourceLine(f: Fact): string {
  return f.period ? `${f.source}, ${f.period.replace("..", " to ")}` : f.source;
}

const PLACE = (p: unknown): string => {
  const o = (p ?? {}) as { city?: string; state?: string };
  return o.state ? `${o.city}, ${o.state}` : o.city ?? "the place";
};
const GROUPS = (g: unknown): string =>
  Array.isArray(g) && g.length ? ` for ${g.join(", ")}` : "";

/** What a tool call does, in the analyst's words. */
export function toolLabel(name: string, args: Record<string, unknown>): string {
  switch (name) {
    case "rank_hubs":
      return `Ranking the ${args.region ? `${args.region} ` : ""}sample hubs${
        typeof args.hazard === "string" ? ` by ${args.hazard.replace("_", " ")}` : GROUPS(args.hazard_groups)}`;
    case "place_score":
      return `Scoring ${PLACE(args.place)}${GROUPS(args.hazard_groups)}`;
    case "compare_places":
      return `Comparing ${(Array.isArray(args.places) ? args.places : []).map(PLACE).join(" and ")}`;
    case "weather_stat":
      return `Counting days at the weather station for ${PLACE(args.place)}`;
    case "area_hazard": {
      const areas = (Array.isArray(args.areas) ? args.areas : []) as { region?: string; states?: string[] }[];
      return `Averaging counties in ${areas.map((a) => a.region ?? (a.states ?? []).join(", ")).join(" and ")}`;
    }
    case "investment_shortlist":
      return "Building the investment shortlist";
    case "disaster_history":
      return `Loading FEMA disaster declarations for ${PLACE(args.place)}`;
    case "weather_by_year":
      return `Counting each year at the weather station for ${PLACE(args.place)}`;
    case "hubs_weather":
      return `Ranking the sample hubs by ${String(args.metric ?? "weather").replaceAll("_", " ")} in ${args.year ?? "one year"}`;
    case "unscored_hazards":
      return `Loading FEMA heat wave and wildfire figures for ${PLACE(args.place)}`;
    case "describe_method":
      return "Reading how the scores are made";
    default:
      return name;
  }
}

export const STAGE_LABEL: Record<string, string> = {
  planning: "Choosing what to look up",
  writing: "Writing the explanation and checking its numbers",
  repairing: "Rewriting: a number or unit in the text didn't match the facts",
  more_data: "Looking up more data",
};
