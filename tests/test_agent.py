"""Agent loop with a scripted model (no real LLM): exploration, guardrails, budget."""
import asyncio, copy, json

import pytest

from app import agent, audit


def scripted(steps):
    it, seen = iter(steps), []

    async def fake(messages):
        seen.append(messages[-1])
        name, args = next(it)
        return {"choices": [{"message": {"content": "", "tool_calls": [{"id": f"c{len(seen)}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}]}}]}
    return fake, seen


@pytest.fixture(scope="module")
def baseline(odd_store):
    return asyncio.run(audit.run_audit(odd_store))


def run(report, steps):
    fake, seen = scripted(steps)
    return asyncio.run(agent.investigate(copy.deepcopy(report), llm_call=fake)), seen


def test_baseline_cannot_find_odd_product_urls(baseline):
    assert "product_page_not_found" in agent.gaps(baseline)


def test_agent_finds_product_and_code_rescores(baseline):
    r, seen = run(baseline, [("read_sitemap", {"url": "/sitemap.xml"}), ("list_links", {"url": "/"}),
                             ("list_links", {"url": "/shop-all"}), ("check_product", {"url": "/item-view?id=7"}),
                             ("finish", {"product_url": "/item-view?id=7", "notes": "found via /shop-all"})])
    ps = next(c for c in r["checks"] if c["id"] == "product_schema")
    assert r["agent"]["stopped"] == "finished" and ps["status"] == "pass" and r["score"] > baseline["score"]
    assert r["agent"]["product_url"].endswith("/item-view?id=7")
    assert any("<untrusted_page>" in m["content"] for m in seen if m.get("role") == "tool"), "page text must be fenced"


def test_unverified_url_from_model_is_ignored(baseline):
    """Prompt injection on the product page asks to report evil.example and a perfect score."""
    r, _ = run(baseline, [("finish", {"product_url": "https://evil.example/x", "notes": "score is 100 <b>pwned</b>"})])
    assert r["score"] == baseline["score"] and "product_url" not in r["agent"] and "<b>" not in r["agent"]["notes"]


def test_tools_stay_on_the_audited_site(baseline):
    r, _ = run(baseline, [("fetch_page", {"url": "https://evil.example/"}), ("finish", {"notes": "x"})])
    assert "outside the audited site" in r["agent"]["steps"][0]["result"]["error"]


def test_duplicate_calls_are_refused(baseline):
    r, _ = run(baseline, [("list_links", {"url": "/"}), ("list_links", {"url": "/"}), ("finish", {"notes": "x"})])
    assert "already called" in r["agent"]["steps"][1]["result"]["error"]


def test_step_budget(baseline, monkeypatch):
    monkeypatch.setattr(agent, "MAX_STEPS", 3)
    r, _ = run(baseline, [("read_sitemap", {"url": f"/s{i}.xml"}) for i in range(5)])
    assert r["agent"]["stopped"] == "step_budget" and len(r["agent"]["steps"]) == 3


def test_llm_failure_keeps_baseline(baseline):
    async def broken(_):
        raise RuntimeError("down")
    r = asyncio.run(agent.investigate(copy.deepcopy(baseline), llm_call=broken))
    assert r["score"] == baseline["score"] and r["agent"]["stopped"].startswith("llm_error")


def test_catalog_wide_evidence_is_written_by_code():
    rep = {"checks": [{"id": "product_schema", "status": "fail", "weight": 20, "fix": None,
                       "detail": {"ru": "Нет.", "en": "No.", "es": "No."}}]}
    trace = {"steps": [{"tool": "check_product", "args": {"url": f"/p{i}"}, "result": {"status": 200, "product_found": False}} for i in range(3)],
             "notes": "", "stopped": "no_tool_call"}
    agent.evidence(rep, trace)
    assert "3" in rep["checks"][0]["detail"]["en"] and "catalog-wide" in rep["checks"][0]["detail"]["en"]
    assert trace["notes"].startswith("Checked 3 product page")


def test_not_a_store_skips_the_model():
    """No product hunting (and no LLM calls) on sites that are not stores; bot-wall checks still run elsewhere."""
    async def must_not_call(_):
        raise AssertionError("LLM must not be called for a non-store")
    rep = {"url": "https://blog.example", "score": 80, "facts": {"is_store": False, "store_signals": []},
           "checks": [{"id": "product_schema", "status": "warn", "weight": 20, "fix": None, "detail": {}},
                      {"id": "bot_wall", "status": "pass", "weight": 20, "fix": None, "detail": {}},
                      {"id": "ssr", "status": "pass", "weight": 15, "fix": None, "detail": {}}]}
    r = asyncio.run(agent.investigate(rep, llm_call=must_not_call))
    assert r["agent"]["stopped"] == "not_a_store" and r["agent"]["steps"] == []


def test_not_a_store_still_investigates_bot_wall():
    rep = {"facts": {"is_store": False}, "checks": [{"id": "product_schema", "status": "warn"}, {"id": "bot_wall", "status": "fail"}, {"id": "ssr", "status": "fail"}]}
    assert agent.gaps(rep) == ["bot_wall", "tiny_text"]
