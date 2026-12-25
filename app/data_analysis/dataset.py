import json
import re
import time
import uuid

from asyncmy.cursors import DictCursor

from app.config import settings
from app.data_analysis.sql_guard import guard_sql
from app.db import get_mysql_pool


TABLE_NAME_RE = re.compile(r"^dataset_[0-9a-f]{16}$")


def _load_json(value):
    # asyncmy 对 JSON 列可能直接返回已解析对象，也可能返回字符串
    if isinstance(value, (str, bytes)):
        try:
            return json.loads(value or "[]")
        except Exception:
            return []
    return value or []


def _quote_ident(name: str) -> str:
    return "`" + str(name).replace("`", "``") + "`"


def _new_table_name() -> str:
    return "dataset_" + uuid.uuid4().hex[:16]


async def create_dataset_table(tenant_id: str, user_id: str, document_id: str,
                               columns: list[str], rows: list[dict],
                               dataset_id: str | None = None) -> str | None:
    columns = [str(c) for c in (columns or []) if str(c).strip()]
    if not columns:
        return None

    table_name = _new_table_name()
    schema = [{"name": c, "type": "TEXT"} for c in columns]
    now = time.time()
    dataset_id = dataset_id or str(uuid.uuid4())

    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            col_sql = ", ".join(f"{_quote_ident(c)} TEXT NULL" for c in columns)
            await cur.execute(f"CREATE TABLE IF NOT EXISTS {_quote_ident(table_name)} ({col_sql}) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4")
            if rows:
                placeholders = ",".join(["%s"] * len(columns))
                sql = f"INSERT INTO {_quote_ident(table_name)} VALUES ({placeholders})"
                values = [[row.get(c) for c in columns] for row in rows]
                await cur.executemany(sql, values)
            await cur.execute(
                """INSERT INTO dataset_tables
                   (id, tenant_id, user_id, document_id, table_name, schema_json, row_count, status, created_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,'active',%s)""",
                (dataset_id, tenant_id, user_id, document_id, table_name,
                 json.dumps(schema, ensure_ascii=False), len(rows), now),
            )
    return dataset_id


async def list_datasets(tenant_id: str, user_id: str) -> list[dict]:
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(
                "SELECT * FROM dataset_tables WHERE tenant_id=%s AND user_id=%s AND status='active' ORDER BY created_at DESC",
                (tenant_id, user_id),
            )
            rows = await cur.fetchall()
    for row in rows:
        row["schema_json"] = _load_json(row["schema_json"])
    return rows


async def get_dataset(tenant_id: str, user_id: str, dataset_id: str) -> dict | None:
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(
                "SELECT * FROM dataset_tables WHERE id=%s AND tenant_id=%s AND user_id=%s AND status='active'",
                (dataset_id, tenant_id, user_id),
            )
            row = await cur.fetchone()
    if row:
        row["schema_json"] = _load_json(row["schema_json"])
    return row


async def execute_readonly_sql(tenant_id: str, user_id: str, dataset_id: str, sql: str) -> list[dict]:
    dataset = await get_dataset(tenant_id, user_id, dataset_id)
    if not dataset:
        raise ValueError("dataset not found")
    table_name = dataset["table_name"]
    if not TABLE_NAME_RE.match(table_name):
        raise ValueError("invalid dataset table name")

    sql = guard_sql(sql, settings.sql_limit)
    sql = sql.replace("{table}", _quote_ident(table_name))

    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(sql)
            rows = await cur.fetchall()
    return rows[: settings.sql_limit]


async def drop_dataset_table(tenant_id: str, user_id: str, document_id: str):
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(
                "SELECT * FROM dataset_tables WHERE tenant_id=%s AND user_id=%s AND document_id=%s AND status='active'",
                (tenant_id, user_id, document_id),
            )
            rows = await cur.fetchall()
            for row in rows:
                table_name = row["table_name"]
                if TABLE_NAME_RE.match(table_name):
                    await cur.execute(f"DROP TABLE IF EXISTS {_quote_ident(table_name)}")
                await cur.execute(
                    "UPDATE dataset_tables SET status='deleted' WHERE id=%s",
                    (row["id"],),
                )
