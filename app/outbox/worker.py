import asyncio
from app.config import settings
from app.db import (
    init_mysql, init_qdrant, close_mysql, close_qdrant, get_mysql_pool,
)
from app.observability import setup_logging, log, OUTBOX_PENDING, OUTBOX_RETRY
from app.outbox.repository import claim_batch, mark_done, mark_failed
from app.rag.indexer import delete_document_vectors, delete_kb_vectors, index_chunks
from app.rag.store import update_document_status
from app.data_analysis.dataset import create_dataset_table, drop_dataset_table
from app.rag.faq import delete_faq_vectors, index_faq_chunk
from app.rag.graph import index_document_entities


async def handle_index_document(payload: dict):
    chunks = payload.get("chunks") or []
    await index_chunks(chunks, payload.get("embedding_model_id"))
    await update_document_status(
        payload["tenant_id"],
        payload["document_id"],
        "ready",
        chunk_count=len(chunks),
    )


async def handle_delete_document(payload: dict):
    await delete_document_vectors(payload["tenant_id"], payload["user_id"], payload["document_id"])
    await drop_dataset_table(payload["tenant_id"], payload["user_id"], payload["document_id"])
    await update_document_status(payload["tenant_id"], payload["document_id"], "deleted")


async def handle_delete_kb(payload: dict):
    tenant_id = payload["tenant_id"]
    user_id = payload["user_id"]
    await delete_kb_vectors(tenant_id, user_id, payload["kb_id"])
    # dataset_tables 关联的是 document_id，逐个删掉动态表和登记行
    for document_id in payload.get("document_ids") or []:
        await drop_dataset_table(tenant_id, user_id, document_id)


async def handle_build_dataset(payload: dict):
    await create_dataset_table(
        payload["tenant_id"],
        payload["user_id"],
        payload["document_id"],
        payload.get("columns") or [],
        payload.get("rows") or [],
        payload.get("dataset_id"),
    )


async def handle_index_faq(payload: dict):
    await index_faq_chunk(payload)


async def handle_delete_faq(payload: dict):
    await delete_faq_vectors(payload["tenant_id"], payload["user_id"], payload["faq_id"])


async def handle_extract_entities(payload: dict):
    await index_document_entities(
        payload["tenant_id"],
        payload["user_id"],
        payload["kb_id"],
        payload["document_id"],
        payload.get("chunks") or [],
    )


HANDLERS = {
    "index_document": handle_index_document,
    "delete_document": handle_delete_document,
    "delete_knowledge_base": handle_delete_kb,
    "build_dataset_table": handle_build_dataset,
    "index_faq": handle_index_faq,
    "delete_faq_vectors": handle_delete_faq,
    "extract_entities": handle_extract_entities,
}

async def process_once() -> int:
    events = await claim_batch(settings.outbox_batch_size)
    for ev in events:
        handler = HANDLERS.get(ev["event_type"])
        if not handler:
            await mark_done(ev["id"])
            continue
        try:
            await handler(ev["payload"])
            await mark_done(ev["id"])
        except Exception as e:
            OUTBOX_RETRY.labels(event_type=ev["event_type"]).inc()
            log.exception("outbox failed", extra={"task_id": ev["id"]})
            await mark_failed(ev["id"], str(e), ev["retry_count"], ev["max_retry"])
    return len(events)

async def run_worker_loop():
    setup_logging(settings.log_level)
    await init_mysql()
    await init_qdrant()
    log.info("worker started")
    try:
        while True:
            try:
                await process_once()
                pool = get_mysql_pool()
                async with pool.acquire() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute(
                            "SELECT COUNT(*) FROM weknora_outbox WHERE status='pending'"
                        )
                        row = await cur.fetchone()
                        OUTBOX_PENDING.set(row[0] if row else 0)
            except Exception:
                log.exception("worker loop error")
            await asyncio.sleep(settings.outbox_poll_interval)
    finally:
        await close_qdrant()
        await close_mysql()

if __name__ == "__main__":
    asyncio.run(run_worker_loop())