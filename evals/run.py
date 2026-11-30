"""Run the golden set against a deployed AgentLens: baseline (/api/audit) vs agent (/api/agent-audit).

    python evals/run.py --base https://agentlens.maxim-nikitin.com [--only galleriaarben.ru] [--no-agent]

Writes evals/results/<timestamp>.json and prints a markdown summary. Pauses between agent runs to stay inside
the free LLM tier (tokens per minute) and the API rate limit.
"""
import argparse, datetime, json, pathlib, sys, time
import httpx

HERE = pathlib.Path(__file__).parent


def get(report: dict, path: str):
    cur = report
    for part in path.split("."):
        if part == "checks" and isinstance(cur, dict) and "checks" in cur and isinstance(cur["checks"], list):
            cur = {c["id"]: c["status"] for c in cur["checks"]}
            continue
        cur = cur.get(part) if isinstance(cur, dict) else None
    return cur


def judge(report: dict, exp: list, agent_mode: bool):
    path, op, val = exp
    if path.startswith("agent.") and not agent_mode:
        return None  # not applicable
    got = get(report, path)
    ok = {"eq": lambda: got == val, "in": lambda: got in val, "gte": lambda: (got or 0) >= val, "truthy": lambda: bool(got),
          "falsy": lambda: not got, "contains": lambda: val in (got or [] if isinstance(got, list) else str(got or ""))}[op]()
    return {"path": path, "op": op, "want": val, "got": got if not isinstance(got, (dict, list)) or len(json.dumps(got)) < 120 else "…", "ok": ok}


def run(base: str, only: str | None, agent: bool):
    cases = json.loads((HERE / "cases.json").read_text())["cases"]
    out = []
    with httpx.Client(timeout=120) as c:
        for case in cases:
            if only and case["url"] != only:
                continue
            for mode in (["baseline", "agent"] if agent else ["baseline"]):
                t = time.time()
                r = c.post(f"{base}/api/{'agent-audit' if mode == 'agent' else 'audit'}", json={"url": case["url"]})
                rep = r.json() if r.status_code == 200 else {}
                res = [x for x in (judge(rep, e, mode == "agent") for e in case["expect"]) if x]
                ag = rep.get("agent") or {}
                out.append({"url": case["url"], "mode": mode, "http": r.status_code, "score": rep.get("score"), "seconds": round(time.time() - t, 1),
                            "passed": sum(x["ok"] for x in res), "total": len(res), "misses": [x for x in res if not x["ok"]],
                            "agent": {"steps": len(ag.get("steps", [])), "stopped": (ag.get("stopped") or "")[:60]} if mode == "agent" else None})
                print(f"{case['url']:<30} {mode:<8} {out[-1]['passed']}/{out[-1]['total']}  score={rep.get('score')}  {out[-1]['seconds']}s", file=sys.stderr)
                if mode == "agent":
                    time.sleep(25)
    return out


def summary(rows: list) -> str:
    lines = ["| Store | Mode | Expectations | Score | Time | Agent steps / stop |", "|---|---|---|---|---|---|"]
    for r in rows:
        a = r["agent"] or {}
        lines.append(f"| {r['url']} | {r['mode']} | {r['passed']}/{r['total']} | {r['score']} | {r['seconds']}s | {a.get('steps', '')} {a.get('stopped', '')} |")
    for mode in ("baseline", "agent"):
        rs = [r for r in rows if r["mode"] == mode]
        if rs:
            p, t = sum(r["passed"] for r in rs), sum(r["total"] for r in rs)
            lines.append(f"\n**{mode}: {p}/{t} expectations ({round(100 * p / t)}%)**")
    misses = [f"- {r['url']} ({r['mode']}): `{m['path']}` want {m['op']} {m['want']!r}, got {m['got']!r}" for r in rows for m in r["misses"]]
    return "\n".join(lines + (["\nMisses:"] + misses if misses else []))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="https://agentlens.maxim-nikitin.com")
    ap.add_argument("--only")
    ap.add_argument("--no-agent", action="store_true")
    a = ap.parse_args()
    rows = run(a.base.rstrip("/"), a.only, not a.no_agent)
    stamp = datetime.datetime.utcnow().strftime("%Y%m%d-%H%M")
    (HERE / "results" / f"{stamp}.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False))
    print(summary(rows))
