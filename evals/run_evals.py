"""Run the agent eval set against a deployed Worker and report pass/fail per check.

    uv run python evals/run_evals.py [--base URL] [--only id,id] [--dev-vars .dev.vars]

The admin token (env ADMIN_TOKEN, or read from .dev.vars) skips the per-address rate limit;
every question still counts against the daily cap of model calls. Results go to
evals/results/latest.json. Standard library only."""

import argparse
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).parent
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
    if e.get("unknowns"):
        add("unknowns listed", len(a.get("unknowns", [])) > 0)
    if "assumption_contains" in e:
        add(f"assumption mentions '{e['assumption_contains']}'",
            any(e["assumption_contains"] in x for x in a.get("assumptions", [])))
    if "uncertainty_reason_contains" in e:
        add(f"uncertainty mentions '{e['uncertainty_reason_contains']}'",
            any(e["uncertainty_reason_contains"] in x for x in a["uncertainty"]["reasons"]))
    if "headline_or_summary_contains_any" in e:
        text = (a["headline"] + " " + a["data"]["summary"]).lower()
        add("says snow is per city", any(w in text for w in e["headline_or_summary_contains_any"]))
    return checks


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.environ.get("AGENT_BASE_URL", DEFAULT_BASE))
    ap.add_argument("--only", default="")
    ap.add_argument("--dev-vars", default=".dev.vars")
    args = ap.parse_args()
    token = admin_token(args.dev_vars)
    if not token:
        print("note: no admin token, so the per-address rate limit applies (6 a minute)")
    cases = json.loads((HERE / "cases.json").read_text())
    if args.only:
        keep = set(args.only.split(","))
        cases = [c for c in cases if c["id"] in keep]
    results, total_ok = [], 0
    for case in cases:
        sid, status, resp, secs = None, 0, {}, 0.0
        for msg in case["turns"]:
            status, resp, secs = ask(args.base, token, msg, sid)
            sid = resp.get("session_id", sid)
            if status != 200:
                break
        checks = check_case(case, status, resp)
        ok = all(c[1] for c in checks)
        total_ok += ok
        calls = resp.get("timings_ms", {}).get("model_calls")
        print(f"{'PASS' if ok else 'FAIL'}  {case['id']}  ({secs:.1f}s, {calls} model calls)")
        for name, passed, detail in checks:
            if not passed:
                print(f"      x {name}  {detail}")
        results.append({"id": case["id"], "ok": ok, "seconds": round(secs, 1), "status": status,
                        "checks": [{"name": n, "ok": p, "detail": d} for n, p, d in checks],
                        "headline": (resp.get("answer") or {}).get("headline"),
                        "tools": [t["name"] for t in resp.get("tools", [])],
                        "model_calls": calls})
    print(f"\n{total_ok}/{len(cases)} cases pass")
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    (out / ("partial.json" if args.only else "latest.json")).write_text(json.dumps({"base": args.base, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                                 "passed": total_ok, "total": len(cases),
                                                 "results": results}, indent=1))
    return 0 if total_ok == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
