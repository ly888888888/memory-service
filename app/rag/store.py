import json
import time
import uuid

from asyncmy.cursors import DictCursor

from app.db import get_mysql_pool


def _dump(value) -> str:
    return json.dumps(value or {}, ensure_ascii=False)


def _load(value):
    if isinstance(value, (str, bytes)):
        try:
            return json.loads(value)
        except Exception:
            return {}
    return value or {}


async def create_kb(tenant_id: str, user_id: str, name: str, embedding_model_id: str,
                    kb_type: str = "document", rerank_model_id: str | None = None,
                    description: str = "", config: dict | None = None) -> str:
    kb_id = str(uuid.uuid4())
    now = time.time()
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """INSERT INTO knowledge_bases
                   (id, tenant_id, user_id, name, description, kb_type, embedding_model_id,
                    rerank_model_id, config, status, created_at, updated_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'active',%s,%s)""",
                (kb_id, tenant_id, user_id, name, description, kb_type, embedding_model_id,
                 rerank_model_id, _dump(config), now, now),
            )
    return kb_id


async def list_kbs(tenant_id: str, user_id: str) -> list[dict]:
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(
                "SELECT * FROM knowledge_bases WHERE tenant_id=%s AND user_id=%s AND status='active' ORDER BY created_at DESC",
                (tenant_id, user_id),
            )
            rows = await cur.fetchall()
    for row in rows:
        row["config"] = _load(row.get("config"))
    return rows


async def get_kb(tenant_id: str, user_id: str, kb_id: str) -> dict | None:
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(
                "SELECT * FROM knowledge_bases WHERE id=%s AND tenant_id=%s AND user_id=%s AND status='active'",
                (kb_id, tenant_id, user_id),
            )
            row = await cur.fetchone()
    if row:
        row["config"] = _load(row.get("config"))
    return row


async def update_kb(tenant_id: str, user_id: str, kb_id: str, **fields) -> bool:
    allowed = {"name", "description", "kb_type", "embedding_model_id", "rerank_model_id", "config"}
    sets = []
    values = []
    for key in allowed:
        if key in fields:
            sets.append(f"{key}=%s")
            value = _dump(fields[key]) if key == "config" else fields[key]
            values.append(value)
    if not sets:
        return False
    sets.append("updated_at=%s")
    values.append(time.time())
    values.extend([kb_id, tenant_id, user_id])

    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"UPDATE knowledge_bases SET {','.join(sets)} WHERE id=%s AND tenant_id=%s AND user_id=%s",
                tuple(values),
            )
            return cur.rowcount > 0


async def delete_kb(tenant_id: str, user_id: str, kb_id: str) -> bool:
    """删库时把 MySQL 侧数据一并标记，否则文档、分块、FAQ 还能被检索出来。"""
    pool = get_mysql_pool()
    now = time.time()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE knowledge_bases SET status='deleted', updated_at=%s WHERE id=%s AND tenant_id=%s AND user_id=%s",
                (now, kb_id, tenant_id, user_id),
            )
            if cur.rowcount == 0:
                return False
            await cur.execute(
                "UPDATE documents SET status='deleted', updated_at=%s WHERE tenant_id=%s AND user_id=%s AND kb_id=%s",
                (now, tenant_id, user_id, kb_id),
            )
            await cur.execute(
                "UPDATE chunks SET status='deleted', updated_at=%s WHERE tenant_id=%s AND user_id=%s AND kb_id=%s",
                (now, tenant_id, user_id, kb_id),
            )
            await cur.execute(
                "UPDATE faqs SET status='deleted', updated_at=%s WHERE tenant_id=%s AND user_id=%s AND kb_id=%s",
                (now, tenant_id, user_id, kb_id),
            )
            # 图谱三表没有 status 列，直接删行，避免关系查询还能命中旧库
            for table in ("entities", "entity_relations", "chunk_entities"):
                await cur.execute(
                    f"DELETE FROM {table} WHERE tenant_id=%s AND user_id=%s AND kb_id=%s",
                    (tenant_id, user_id, kb_id),
                )
            return True


async def list_active_kb_ids(tenant_id: str, user_id: str) -> list[str]:
    """向量检索用：只放行仍是 active 的知识库。"""
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT id FROM knowledge_bases WHERE tenant_id=%s AND user_id=%s AND status='active'",
                (tenant_id, user_id),
            )
            rows = await cur.fetchall()
    return [row[0] for row in rows]


async def list_kb_document_ids(tenant_id: str, user_id: str, kb_id: str) -> list[str]:
    """删库后供异步清理 dataset 动态表使用。"""
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT id FROM documents WHERE tenant_id=%s AND user_id=%s AND kb_id=%s",
                (tenant_id, user_id, kb_id),
            )
            rows = await cur.fetchall()
    return [row[0] for row in rows]


async def create_document(tenant_id: str, user_id: str, kb_id: str, title: str, source_type: str,
                          content_hash: str | None = None,
                          metadata: dict | None = None) -> str:
    document_id = str(uuid.uuid4())
    now = time.time()
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """INSERT INTO documents
                   (id, tenant_id, user_id, kb_id, title, source_type, content_hash,
                    status, chunk_count, metadata, created_at, updated_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,'pending',0,%s,%s,%s)""",
                (document_id, tenant_id, user_id, kb_id, title, source_type, content_hash,
                 _dump(metadata), now, now),
            )
    return document_id


async def update_document_status(tenant_id: str, document_id: str, status: str,
                                 chunk_count: int | None = None,
                                 error: str | None = None):
    now = time.time()
    fields = ["status=%s", "updated_at=%s"]
    values = [status, now]
    if chunk_count is not None:
        fields.append("chunk_count=%s")
        values.append(chunk_count)
    if error:
        fields.append("metadata=JSON_SET(COALESCE(metadata,'{}'), '$.error', %s)")
        values.append(error[:1000])
    values.extend([document_id, tenant_id])

    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                f"UPDATE documents SET {','.join(fields)} WHERE id=%s AND tenant_id=%s",
                tuple(values),
            )


async def list_documents(tenant_id: str, user_id: str, kb_id: str) -> list[dict]:
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(
                "SELECT * FROM documents WHERE tenant_id=%s AND user_id=%s AND kb_id=%s AND status!='deleted' ORDER BY created_at DESC",
                (tenant_id, user_id, kb_id),
            )
            rows = await cur.fetchall()
    for row in rows:
        row["metadata"] = _load(row.get("metadata"))
    return rows


async def get_document(tenant_id: str, user_id: str, document_id: str) -> dict | None:
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(
                "SELECT * FROM documents WHERE id=%s AND tenant_id=%s AND user_id=%s AND status!='deleted'",
                (document_id, tenant_id, user_id),
            )
            row = await cur.fetchone()
    if row:
        row["metadata"] = _load(row.get("metadata"))
    return row


async def delete_document(tenant_id: str, user_id: str, document_id: str) -> bool:
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE documents SET status='deleting', updated_at=%s WHERE id=%s AND tenant_id=%s AND user_id=%s",
                (time.time(), document_id, tenant_id, user_id),
            )
            return cur.rowcount > 0


async def insert_chunks(chunks: list[dict]) -> list[str]:
    if not chunks:
        return []
    now = time.time()
    # 先生成全部 id，才能把前后 chunk 的引用一起写进 MySQL
    chunk_ids = [str(uuid.uuid4()) for _ in chunks]
    for i, item in enumerate(chunks):
        item["id"] = chunk_ids[i]
        item["pre_chunk_id"] = chunk_ids[i - 1] if i > 0 else None
        item["next_chunk_id"] = chunk_ids[i + 1] if i + 1 < len(chunk_ids) else None

    rows = [
        (item["id"], item["tenant_id"], item["user_id"], item["kb_id"], item["document_id"],
         item["chunk_index"], item["content"], item.get("start_at", 0),
         item.get("end_at", 0), item["pre_chunk_id"], item["next_chunk_id"],
         item.get("source_type", "document"), _dump(item.get("metadata")), now, now)
        for item in chunks
    ]
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.executemany(
                """INSERT INTO chunks
                   (id, tenant_id, user_id, kb_id, document_id, chunk_index, content,
                    start_at, end_at, pre_chunk_id, next_chunk_id,
                    source_type, metadata, status, created_at, updated_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'active',%s,%s)""",
                rows,
            )
    return chunk_ids


async def get_chunks_by_ids(tenant_id: str, user_id: str, chunk_ids: list[str]) -> list[dict]:
    if not chunk_ids:
        return []
    placeholders = ",".join(["%s"] * len(chunk_ids))
    sql = (
        f"SELECT * FROM chunks WHERE tenant_id=%s AND user_id=%s AND status='active' AND id IN ({placeholders})"
    )
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(sql, (tenant_id, user_id, *chunk_ids))
            rows = await cur.fetchall()
    for row in rows:
        row["metadata"] = _load(row.get("metadata"))
    return rows


async def get_chunks_by_document(tenant_id: str, user_id: str, document_id: str,
                                 limit: int = 50) -> list[dict]:
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(
                """SELECT * FROM chunks
                   WHERE tenant_id=%s AND user_id=%s AND document_id=%s AND status='active'
                   ORDER BY chunk_index LIMIT %s""",
                (tenant_id, user_id, document_id, limit),
            )
            rows = await cur.fetchall()
    for row in rows:
        row["metadata"] = _load(row.get("metadata"))
    return rows


async def delete_chunks_by_document(tenant_id: str, user_id: str, document_id: str) -> int:
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE chunks SET status='deleted', updated_at=%s WHERE tenant_id=%s AND user_id=%s AND document_id=%s",
                (time.time(), tenant_id, user_id, document_id),
            )
            return cur.rowcount


async def get_embedding_model_for_kbs(tenant_id: str, user_id: str, kb_ids: list[str]) -> str | None:
    """多个知识库只在同一 embedding 模型时返回该模型，否则返回 None。"""
    if not kb_ids:
        return None
    placeholders = ",".join(["%s"] * len(kb_ids))
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(
                f"SELECT DISTINCT embedding_model_id FROM knowledge_bases "
                f"WHERE tenant_id=%s AND user_id=%s AND status='active' AND id IN ({placeholders})",
                (tenant_id, user_id, *kb_ids),
            )
            rows = await cur.fetchall()
    models = {row["embedding_model_id"] for row in rows}
    return models.pop() if len(models) == 1 else None


async def kb_stats(tenant_id: str, user_id: str, kb_id: str) -> dict:
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(
                """SELECT
                     (SELECT COUNT(*) FROM documents WHERE tenant_id=%s AND user_id=%s AND kb_id=%s AND status!='deleted') AS documents,
                     (SELECT COUNT(*) FROM chunks WHERE tenant_id=%s AND user_id=%s AND kb_id=%s AND status='active') AS chunks,
                     (SELECT COUNT(*) FROM faqs WHERE tenant_id=%s AND user_id=%s AND kb_id=%s AND status='active') AS faqs""",
                (tenant_id, user_id, kb_id, tenant_id, user_id, kb_id, tenant_id, user_id, kb_id),
            )
            return await cur.fetchone()
