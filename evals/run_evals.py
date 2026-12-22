"""Run the agent eval set against a deployed Worker and report pass/fail per check.

    uv run python evals/run_evals.py [--base URL] [--only id,id] [--dev-vars .dev.vars]

The admin token (env ADMIN_TOKEN, or read from .dev.vars) passes the site password gate and
skips the per-address rate limit;
every question still counts against the daily cap of model calls. Results go to
evals/results/latest.json. Standard library only."""

import argparse
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "src"))
from app.agent.grounding import unit_problems  # noqa: E402  (the same check the agent runs)

MAX_DATA_SENTENCES, MAX_ESTIMATE_SENTENCES = 3, 2
DEFAULT_BASE = "https://weather-risk-agent.royboker15.workers.dev"


def admin_token(dev_vars: str) -> str | None:
    if os.environ.get("ADMIN_TOKEN"):
        return os.environ["ADMIN_TOKEN"]
    p = pathlib.Path(dev_vars)
    if p.exists():
        for line in p.read_text().splitlines():
            if line.startswith("ADMIN_TOKEN="):
                return line.split("=", 1)[1].strip()
    return None


def ask(base: str, token: str | None, message: str, session_id: str | None) -> tuple[int, dict, float]:
    headers = {"content-type": "application/json", "user-agent": "weather-risk-evals"}
    if token:
        headers["x-admin-token"] = token
    body = {"message": message, **({"session_id": session_id} if session_id else {})}
    req = urllib.request.Request(f"{base}/api/chat", data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=240) as r:
            return r.status, json.load(r), time.time() - t0
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read().decode())
        except ValueError:
            data = {}
        return e.code, data, time.time() - t0


ABBREV = re.compile(r"\b(St|Ft|Mt|vs|approx|e\.g|i\.e|U\.S|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.")


def sentences(text: str | None) -> int:
    """Sentence count; decimals and common abbreviations (St. Louis, U.S.) don't split."""
    if not text or not text.strip():
        return 0
    t = ABBREV.sub(lambda m: m.group(0).replace(".", ""), text.strip())
    return len([x for x in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", t) if x.strip()])


def find_fact(facts: list[dict], spec: dict) -> dict | None:
    for f in facts:
        if spec["label"] in f["label"] and (not spec.get("area") or f["label"].startswith(spec["area"])):
            return f
    return None


def check_case(case: dict, status: int, resp: dict) -> list[tuple[str, bool, str]]:
    e, checks = case["expect"], []

    def add(name, ok, detail=""):
        checks.append((name, bool(ok), detail))

    add("http 200", status == 200, str(status))
    if status != 200:
        return checks
    a, g = resp["answer"], resp["grounding"]
    used = [t["name"] for t in resp["tools"] if t["ok"]]
    add("grounded, no fallback", g["ok"] and not g["fallback"],
        "; ".join(g.get("problems") or []) or ", ".join(g.get("unmatched_numbers") or []))
    if "tools" in e:
        if e["tools"]:
            missing = [t for t in e["tools"] if t not in used]
            add("tools used", not missing, f"used {used}")
        else:
            add("no tools", not used, f"used {used}")
    if "answer_type" in e:
        add("answer type", a["answer_type"] in e["answer_type"], a["answer_type"])
    if "estimate" in e:
        add("estimate block" if e["estimate"] else "no estimate block",
            (a.get("estimate") is not None) == e["estimate"])
    for block, key in (("data", "facts"), ("estimate", "estimate_facts")):
        facts = (a.get(block) or {}).get("facts", [])
        for spec in e.get(key, []):
            f = find_fact(facts, spec)
            tol = spec.get("tol", 0.006)
            ok = f is not None and f["value"] is not None and abs(f["value"] - spec["value"]) <= tol
            add(f"{block} fact '{spec.get('area', '')}{spec['label']}' = {spec['value']}", ok,
                f"got {f['value'] if f else 'not cited'}")
    # Checks on what code produced (the trace, the charts, every fact made), not on wording.
    for tool, want in (e.get("tool_args") or {}).items():
        calls = [t["args"] for t in resp["tools"] if t["ok"] and t["name"] == tool]
        add(f"{tool} called with {want}",
            any(all(c.get(k) == v for k, v in want.items()) for c in calls), f"calls {calls}")
    for spec in e.get("charts", []):
        cs = [c for c in resp.get("charts", []) if spec.get("title_contains", "") in c["title"]
              and (not spec.get("series") or c.get("series"))]
        c = cs[0] if cs else None
        ok = c is not None and len(c["bars"]) >= spec.get("min_bars", 2)
        if ok and "first_bar" in spec:
            b = c["bars"][0]
            ok = b["label"] == spec["first_bar"] and (
                "value" not in spec or abs((b["value"] or 0) - spec["value"]) <= spec.get("tol", 0.006))
        add(f"chart '{spec.get('title_contains', '')}'"
            + (f" led by {spec['first_bar']}" if "first_bar" in spec else "")
            + (f", {spec.get('min_bars')}+ bars" if "min_bars" in spec else ""), ok,
            f"got {[(x['label'], x['value']) for x in c['bars'][:3]] if c else 'no chart'}")
    for spec in e.get("made_facts", []):
        f = find_fact(resp.get("facts", []), spec)
        ok = f is not None and f["value"] is not None and abs(f["value"] - spec["value"]) <= spec.get("tol", 0.006)
        add(f"fact made '{spec['label']}' = {spec['value']}", ok,
            f"got {f['value'] if f else 'not made'}")
    if "limit_contains" in e:
        add(f"limits mention '{e['limit_contains']}'",
            any(e["limit_contains"] in x for x in a.get("limits", [])))
    if e.get("unknowns"):
        add("unknowns listed", len(a.get("unknowns", [])) > 0)
    if "assumption_contains" in e:
        add(f"assumption mentions '{e['assumption_contains']}'",
            any(e["assumption_contains"] in x for x in a.get("assumptions", [])))
    if "coverage_reason_contains" in e:
        add(f"data coverage mentions '{e['coverage_reason_contains']}'",
            any(e["coverage_reason_contains"] in x
                for x in (a.get("data_coverage") or {}).get("reasons", [])))
    ranks = [f for blk in ("data", "estimate") for f in (a.get(blk) or {}).get("facts", [])
             if f["unit"].startswith("rank")]
    if ranks:
        add("hub ranks carry the sample-hubs note", bool(a.get("hub_note")))
    data_s = sentences(a["data"]["summary"])
    add(f"data summary <= {MAX_DATA_SENTENCES} sentences", data_s <= MAX_DATA_SENTENCES,
        f"{data_s} sentences")
    if a.get("estimate"):
        est_s = sentences(a["estimate"]["summary"])
        add(f"estimate summary <= {MAX_ESTIMATE_SENTENCES} sentences",
            est_s <= MAX_ESTIMATE_SENTENCES, f"{est_s} sentences")
    text = " ".join([a["headline"], a["data"]["summary"], (a.get("estimate") or {}).get("summary") or ""])
    wrong = unit_problems(text)
    add("units (event-days only for ice storm, inland flood, heat wave)", not wrong, "; ".join(wrong))
    add("no 'company's hubs' (they are 30 sample hubs)", "company's" not in text.lower())
    if "headline_or_summary_contains_any" in e:
        words = e["headline_or_summary_contains_any"]
        text = (a["headline"] + " " + a["data"]["summary"]).lower()
        add(f"headline or summary mentions one of {words}", any(w in text for w in words))
    return checks


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.environ.get("AGENT_BASE_URL", DEFAULT_BASE))
    ap.add_argument("--only", default="")
    ap.add_argument("--dev-vars", default=".dev.vars")
    ap.add_argument("--label", default="", help="results file name (default latest or partial)")
    args = ap.parse_args()
    token = admin_token(args.dev_vars)
    if not token:
        print("note: no admin token: the API needs the site password or ADMIN_TOKEN, so every "
              "case will get 401")
    cases = json.loads((HERE / "cases.json").read_text())
    if args.only:
        keep = set(args.only.split(","))
        cases = [c for c in cases if c["id"] in keep]
    results, total_ok = [], 0
    for case in cases:
        sid, status, resp, secs, turn = None, 0, {}, 0.0, 0
        for turn, msg in enumerate(case["turns"], 1):
            status, resp, secs = ask(args.base, token, msg, sid)
            sid = resp.get("session_id", sid)
            if status != 200:
                break
        checks = check_case(case, status, resp)
        ok = all(c[1] for c in checks)
        total_ok += ok
        calls = resp.get("timings_ms", {}).get("model_calls")
        ans = resp.get("answer") or {}
        lengths = {"data_sentences": sentences((ans.get("data") or {}).get("summary")),
                   "estimate_sentences": sentences((ans.get("estimate") or {}).get("summary")),
                   "data_chars": len((ans.get("data") or {}).get("summary") or ""),
                   "estimate_chars": len((ans.get("estimate") or {}).get("summary") or "")}
        print(f"{'PASS' if ok else 'FAIL'}  {case['id']}  ({secs:.1f}s, {calls} model calls, "
              f"data {lengths['data_sentences']} sentences / estimate "
              f"{lengths['estimate_sentences']})")
        for name, passed, detail in checks:
            if not passed:
                print(f"      x {name}  {detail}")
        results.append({"id": case["id"], "ok": ok, "seconds": round(secs, 1), "status": status,
                        "turn": turn, "error": resp.get("error"),
                        "checks": [{"name": n, "ok": p, "detail": d} for n, p, d in checks],
                        "headline": (resp.get("answer") or {}).get("headline"),
                        "tools": [t["name"] for t in resp.get("tools", [])],
                        "model_calls": calls, **lengths,
                        "calls_detail": resp.get("model_calls", []),
                        "grounding": resp.get("grounding"),
                        "data_summary": (ans.get("data") or {}).get("summary"),
                        "estimate_summary": (ans.get("estimate") or {}).get("summary")})
    print(f"\n{total_ok}/{len(cases)} cases pass")
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    name = args.label or ("partial" if args.only else "latest")
    (out / f"{name}.json").write_text(json.dumps({"base": args.base, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                                 "passed": total_ok, "total": len(cases),
                                                 "results": results}, indent=1))
    return 0 if total_ok == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
