import asyncio, json, time
from app.db import get_mysql_pool

async def enqueue(conn, event_type: str, payload: dict, max_retry: int = 5) -> int:
    now = time.time()
    async with conn.cursor() as cur:
        # 导入大批量 FAQ 时，会和 worker 的 claim_batch 抢 weknora_outbox 的锁；
        # 死锁时 InnoDB 已回滚本次 INSERT，直接重试即可
        for attempt in range(3):
            try:
                await cur.execute(
                    """INSERT INTO weknora_outbox
                       (tenant_id, event_type, payload, status, retry_count, max_retry, created_at, updated_at)
                       VALUES (%s,%s,%s,'pending',0,%s,%s,%s)""",
                    (payload.get("tenant_id", "default"), event_type,
                     json.dumps(payload, ensure_ascii=False), max_retry, now, now),
                )
                return cur.lastrowid
            except Exception as e:
                code = e.args[0] if e.args else None
                if attempt == 2 or code not in (1213, 1205):
                    raise
                await asyncio.sleep(0.05 * (attempt + 1))

async def claim_batch(batch_size: int = 50) -> list[dict]:
    pool = get_mysql_pool()
    now = time.time()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("BEGIN")
            try:
                await cur.execute(
                    """SELECT id, event_type, payload, retry_count, max_retry
                       FROM weknora_outbox
                       WHERE status='pending' AND retry_count < max_retry
                       ORDER BY id ASC LIMIT %s
                       FOR UPDATE SKIP LOCKED""",
                    (batch_size,),
                )
                rows = await cur.fetchall()
                if not rows:
                    await cur.execute("COMMIT")
                    return []
                ids = [r[0] for r in rows]
                placeholders = ",".join(["%s"] * len(ids))
                await cur.execute(
                    f"UPDATE weknora_outbox SET status='processing', updated_at=%s "
                    f"WHERE id IN ({placeholders})",
                    (now, *ids),
                )
                await cur.execute("COMMIT")
            except Exception:
                await cur.execute("ROLLBACK")
                raise
    return [
        {
            "id": r[0],
            "event_type": r[1],
            "payload": json.loads(r[2]) if isinstance(r[2], (str, bytes)) else r[2],
            "retry_count": r[3],
            "max_retry": r[4],
        }
        for r in rows
    ]

async def mark_done(event_id: int):
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE weknora_outbox SET status='done', updated_at=%s WHERE id=%s",
                (time.time(), event_id),
            )

async def mark_failed(event_id: int, error: str, retry_count: int, max_retry: int):
    pool = get_mysql_pool()
    new_status = "failed" if retry_count + 1 >= max_retry else "pending"
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """UPDATE weknora_outbox
                   SET status=%s, retry_count=retry_count+1, last_error=%s, updated_at=%s
                   WHERE id=%s""",
                (new_status, error[:2000], time.time(), event_id),
            )