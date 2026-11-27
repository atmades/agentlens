import json, os, sqlite3, time, uuid
from collections import defaultdict
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .audit import AuditError, run_audit

ROOT = Path(__file__).parent
DB = os.getenv("DB_PATH", str(ROOT.parent / "agentlens.db"))
app = FastAPI(title="AgentLens API", version="1.0")


def db():
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS audits(id TEXT PRIMARY KEY, url TEXT, score INT, created REAL, report TEXT)")
    return con


class AuditIn(BaseModel):
    url: str


_hits: dict[str, list[float]] = defaultdict(list)


def rate_limit(ip: str, limit=10, window=60):
    now = time.time()
    _hits[ip] = [t for t in _hits[ip] if now - t < window]
    if len(_hits[ip]) >= limit:
        raise HTTPException(429, "Слишком много запросов, подождите минуту")
    _hits[ip].append(now)


async def llm_answer(report: dict) -> str | None:
    """Опционально: как ИИ-ассистент ответит покупателю по данным, которые он видит. Любой OpenAI-совместимый API."""
    key = os.getenv("LLM_API_KEY")
    if not key:
        return None
    seen = {"store": report["url"], "product": report["product"],
            "problems": [c["title"] + ": " + c["detail"] for c in report["checks"] if c["status"] != "pass"]}
    prompt = ("Ты — ИИ-шопинг-ассистент. Покупатель спрашивает: «Стоит ли купить здесь этот товар, сколько стоит и есть ли в наличии?». "
              "Отвечай ТОЛЬКО по данным ниже, которые ты смог извлечь с сайта; если данных нет — честно скажи, чего не хватает. "
              "3–4 предложения, по-русски.\n" + json.dumps(seen, ensure_ascii=False)[:3000])
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.post(os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1") + "/chat/completions",
                             headers={"Authorization": f"Bearer {key}"},
                             json={"model": os.getenv("LLM_MODEL", "llama-3.1-8b-instant"), "max_tokens": 250, "temperature": 0.2,
                                   "messages": [{"role": "user", "content": prompt}]})
            return r.json()["choices"][0]["message"]["content"].strip()
    except Exception:
        return None


@app.post("/api/audit")
async def create_audit(body: AuditIn, request: Request):
    rate_limit(request.headers.get("x-forwarded-for", request.client.host).split(",")[0])
    try:
        report = await run_audit(body.url)
    except AuditError as e:
        raise HTTPException(400, str(e))
    report["agent_answer"] = await llm_answer(report)
    rid = uuid.uuid4().hex[:10]
    report["id"] = rid
    with db() as con:
        con.execute("INSERT INTO audits VALUES(?,?,?,?,?)", (rid, report["url"], report["score"], time.time(), json.dumps(report, ensure_ascii=False)))
    return report


@app.get("/api/audit/{rid}")
def get_audit(rid: str):
    with db() as con:
        row = con.execute("SELECT report FROM audits WHERE id=?", (rid,)).fetchone()
    if not row:
        raise HTTPException(404, "Отчёт не найден")
    return json.loads(row[0])


@app.get("/api/recent")
def recent():
    with db() as con:
        rows = con.execute("SELECT id,url,score,created FROM audits ORDER BY created DESC LIMIT 8").fetchall()
    return [{"id": r[0], "url": r[1], "score": r[2], "created": r[3]} for r in rows]


@app.get("/healthz")
def health():
    return {"ok": True}


@app.get("/")
@app.get("/r/{rid}")
def index(rid: str | None = None):
    return FileResponse(ROOT / "static" / "index.html")
