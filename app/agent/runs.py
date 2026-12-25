import json

from asyncmy.cursors import DictCursor

from app.db import get_mysql_pool

COLUMNS = """id, session_id, question, answer, steps_json, references_json, model_id, created_at"""


def _loads(value):
    if value is None or isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return value


def _row(row: dict) -> dict:
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "question": row["question"],
        "answer": row["answer"],
        "steps": _loads(row["steps_json"]),
        "references": _loads(row["references_json"]),
        "model_id": row["model_id"],
        "created_at": row["created_at"],
    }


async def list_agent_runs(tenant_id: str, user_id: str,
                          session_id: str | None = None, limit: int = 20) -> list[dict]:
    sql = f"SELECT {COLUMNS} FROM agent_runs WHERE tenant_id=%s AND user_id=%s"
    values: list = [tenant_id, user_id]
    if session_id:
        sql += " AND session_id=%s"
        values.append(session_id)
    sql += " ORDER BY created_at DESC LIMIT %s"
    values.append(max(1, min(limit, 100)))

    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(sql, tuple(values))
            rows = await cur.fetchall()
    return [_row(row) for row in rows]


async def get_agent_run(tenant_id: str, user_id: str, run_id: str) -> dict | None:
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(
                f"SELECT {COLUMNS} FROM agent_runs WHERE id=%s AND tenant_id=%s AND user_id=%s",
                (run_id, tenant_id, user_id),
            )
            row = await cur.fetchone()
    return _row(row) if row else None
