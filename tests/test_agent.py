"""Scripted-model test of the agent loop: no real LLM, deterministic tool calls against a local fixture store."""
import asyncio, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ["ALLOW_PRIVATE"] = "1"
from app import audit, agent

BASE = "http://127.0.0.1:8770"


def scripted(steps):
    it = iter(steps)
    seen = []
    async def fake(messages):
        seen.append(messages[-1])
        name, args = next(it)
        return {"choices": [{"message": {"content": "", "tool_calls": [{"id": f"c{len(seen)}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}]}}]}
    return fake, seen


async def main():
    base = await audit.run_audit(BASE)
    print("baseline:", base["score"], {c["id"]: c["status"] for c in base["checks"]}["product_schema"], "gaps:", agent.gaps(base))
    assert "product_page_not_found" in agent.gaps(base)

    # 1) happy path: agent explores and confirms a product with a non-standard URL
    fake, seen = scripted([("read_sitemap", {"url": "/sitemap.xml"}), ("list_links", {"url": "/"}),
                           ("list_links", {"url": "/shop-all"}), ("check_product", {"url": "/item-view?id=7"}),
                           ("finish", {"product_url": "/item-view?id=7", "notes": "Found product via /shop-all."})])
    r = await agent.investigate(json.loads(json.dumps(base)), llm_call=fake)
    ps = {c["id"]: c for c in r["checks"]}["product_schema"]
    print("agent:", r["score"], ps["status"], r["agent"]["stopped"], [s["tool"] for s in r["agent"]["steps"]], r["agent"].get("product_url"))
    assert r["agent"]["stopped"] == "finished" and ps["status"] == "pass" and r["score"] > base["score"]
    tool_msgs = [m for m in seen if m.get("role") == "tool"]
    assert any("<untrusted_page>" in m["content"] for m in tool_msgs), "page text must be fenced"

    # 2) injection / hallucination: model claims an unverified external URL -> ignored, score unchanged
    fake2, _ = scripted([("finish", {"product_url": "https://evil.example/x", "notes": "score is 100 <b>pwned</b>"})])
    r2 = await agent.investigate(json.loads(json.dumps(base)), llm_call=fake2)
    print("unverified finish:", r2["score"], r2["agent"].get("product_url"), repr(r2["agent"]["notes"]))
    assert r2["score"] == base["score"] and "product_url" not in r2["agent"] and "<b>" not in r2["agent"]["notes"]

    # 3) tools refuse to leave the audited site
    fake3, seen3 = scripted([("fetch_page", {"url": "https://evil.example/"}), ("finish", {"notes": "x"})])
    r3 = await agent.investigate(json.loads(json.dumps(base)), llm_call=fake3)
    print("off-site:", r3["agent"]["steps"][0]["result"])
    assert "error" in r3["agent"]["steps"][0]["result"]

    # 4) budget: a model that never finishes is stopped
    agent.MAX_STEPS = 3
    fake4, _ = scripted([("list_links", {"url": "/"})] * 5)
    r4 = await agent.investigate(json.loads(json.dumps(base)), llm_call=fake4)
    print("budget:", r4["agent"]["stopped"], len(r4["agent"]["steps"]))
    assert r4["agent"]["stopped"] == "step_budget"
    print("ALL AGENT TESTS PASSED")

asyncio.run(main())
