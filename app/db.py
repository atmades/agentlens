"""Storage for reports.

DATABASE_URL set (e.g. Neon Postgres)  -> reports persist across restarts and deploys.
DATABASE_URL not set                   -> local SQLite file (fine for development; wiped on Render redeploys).
The rest of the app only calls save_report / get_report / recent_reports and doesn't care which one is used.
"""
import json, os, sqlite3, time
from contextlib import contextmanager
from pathlib import Path

DATABASE_URL = os.getenv("DATABASE_URL", "")
USE_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))
SQLITE_PATH = os.getenv("DB_PATH", str(Path(__file__).parent.parent / "agentlens.db"))
PH = "%s" if USE_PG else "?"  # SQL placeholder differs between drivers

SCHEMA = """CREATE TABLE IF NOT EXISTS audits(
    id TEXT PRIMARY KEY, url TEXT NOT NULL, score INTEGER NOT NULL,
    created DOUBLE PRECISION NOT NULL, report TEXT NOT NULL)"""


@contextmanager
def connect():
    if USE_PG:
        import psycopg
        con = psycopg.connect(DATABASE_URL, connect_timeout=10)
    else:
        con = sqlite3.connect(SQLITE_PATH)
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init():
    with connect() as con:
        con.execute(SCHEMA)
        con.execute("CREATE INDEX IF NOT EXISTS audits_created ON audits(created DESC)")


def save_report(rid: str, report: dict):
    with connect() as con:
        con.execute(f"INSERT INTO audits(id,url,score,created,report) VALUES({PH},{PH},{PH},{PH},{PH})",
                    (rid, report["url"], report["score"], time.time(), json.dumps(report, ensure_ascii=False)))


def get_report(rid: str) -> dict | None:
    with connect() as con:
        row = con.execute(f"SELECT report FROM audits WHERE id={PH}", (rid,)).fetchone()
    return json.loads(row[0]) if row else None


def recent_reports(limit: int = 8) -> list[dict]:
    with connect() as con:
        rows = con.execute(f"SELECT id,url,score,created FROM audits ORDER BY created DESC LIMIT {int(limit)}").fetchall()
    return [{"id": r[0], "url": r[1], "score": r[2], "created": r[3]} for r in rows]
