import json
import time
import uuid

from asyncmy.cursors import DictCursor

from app.config import settings
from app.db import get_mysql_pool
from app.outbox.repository import enqueue
from app.rag import store
from app.rag.indexer import index_chunks


def _dump(value) -> str:
    return json.dumps(value or [], ensure_ascii=False)


def _load(value):
    if isinstance(value, (str, bytes)):
        try:
            return json.loads(value)
        except Exception:
            return []
    return value or []


async def create_faq(tenant_id: str, user_id: str, kb_id: str, question: str, answer: str,
                     similar_questions: list[str] | None = None,
                     negative_questions: list[str] | None = None,
                     tags: list[str] | None = None,
                     embedding_model_id: str | None = None,
                     category: str = "", reply_all: bool = False,
                     disabled: bool = False, no_recommend: bool = False) -> str:
    faq_id = str(uuid.uuid4())
    now = time.time()
    similar_questions = similar_questions or []
    negative_questions = negative_questions or []
    tags = tags or []
    if not embedding_model_id:
        embedding_model_id = await store.get_embedding_model_for_kbs(tenant_id, user_id, [kb_id])

    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """INSERT INTO faqs
                   (id, tenant_id, user_id, kb_id, question, answer, similar_questions,
                    negative_questions, tags, category, reply_all, disabled,
                    no_recommend, status, created_at, updated_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'active',%s,%s)""",
                (faq_id, tenant_id, user_id, kb_id, question, answer, _dump(similar_questions),
                 _dump(negative_questions), _dump(tags), category or "",
                 int(reply_all), int(disabled), int(no_recommend), now, now),
            )

    # 停用的 FAQ 只留记录，不进向量库
    if disabled:
        return faq_id

    content = f"问题：{question}\n" + (
        "相似问法：" + "；".join(similar_questions) + "\n" if similar_questions else ""
    ) + f"答案：{answer}"
    chunk = {
        "tenant_id": tenant_id,
        "user_id": user_id,
        "kb_id": kb_id,
        "document_id": faq_id,
        "chunk_index": 0,
        "content": content,
        "start_at": 0,
        "end_at": len(content),
        "source_type": "faq",
        "metadata": {
            "faq_id": faq_id,
            "answer": answer,
            "question": question,
            "tags": tags,
            "negative_questions": negative_questions,
            "category": category or "",
            "reply_all": bool(reply_all),
            "no_recommend": bool(no_recommend),
            # 禁止被推荐时不给 FAQ 加分，但仍允许精确检索命中
            "faq_score_boost": 1.0 if no_recommend else 1.15,
        },
    }
    chunk_ids = await store.insert_chunks([chunk])
    chunk_id = chunk_ids[0]
    chunk["id"] = chunk_id

    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        await enqueue(conn, "index_faq", {
            "tenant_id": tenant_id,
            "user_id": user_id,
            "kb_id": kb_id,
            "faq_id": faq_id,
            "chunk": chunk,
            "embedding_model_id": embedding_model_id or settings.default_embedding_model,
        })
    return faq_id


async def list_faqs(tenant_id: str, user_id: str, kb_id: str) -> list[dict]:
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(
                "SELECT * FROM faqs WHERE tenant_id=%s AND user_id=%s AND kb_id=%s AND status='active' ORDER BY created_at DESC",
                (tenant_id, user_id, kb_id),
            )
            rows = await cur.fetchall()
    for row in rows:
        for key in ("similar_questions", "negative_questions", "tags"):
            row[key] = _load(row.get(key))
        for key in ("reply_all", "disabled", "no_recommend"):
            row[key] = bool(row.get(key))
    return rows


async def delete_faq(tenant_id: str, user_id: str, faq_id: str):
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE faqs SET status='deleted', updated_at=%s WHERE id=%s AND tenant_id=%s AND user_id=%s",
                (time.time(), faq_id, tenant_id, user_id),
            )
            await enqueue(conn, "delete_faq_vectors", {
                "tenant_id": tenant_id,
                "user_id": user_id,
                "faq_id": faq_id,
            })
    await store.delete_chunks_by_document(tenant_id, user_id, faq_id)


async def index_faq_chunk(payload: dict):
    # 单条 FAQ 走 chunk，复制知识库时一批 FAQ 分块走 chunks
    chunks = payload.get("chunks")
    if not chunks:
        chunk = payload.get("chunk")
        chunks = [chunk] if chunk else []
    if chunks:
        await index_chunks(chunks, payload.get("embedding_model_id"))


async def exact_match_faq(tenant_id: str, user_id: str, question: str,
                          kb_ids: list[str] | None = None,
                          document_ids: list[str] | None = None) -> dict | None:
    """问题和 FAQ 标准问法完全一致、且该 FAQ 允许全部回复时，答案原样返回。

    只查 MySQL，不走向量检索、不调模型。停用、已删除的 FAQ 不参与。
    """
    # BINARY 保证字节级一致：区分大小写和尾部空格，不受 collation 影响
    sql = ("SELECT * FROM faqs WHERE tenant_id=%s AND user_id=%s AND BINARY question=%s "
           "AND status='active' AND disabled=0 AND reply_all=1")
    params: list = [tenant_id, user_id, question.strip()]
    if kb_ids:
        sql += f" AND kb_id IN ({','.join(['%s'] * len(kb_ids))})"
        params.extend(kb_ids)
    if document_ids:
        sql += f" AND id IN ({','.join(['%s'] * len(document_ids))})"
        params.extend(document_ids)
    sql += " ORDER BY created_at DESC LIMIT 1"

    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(sql, params)
            row = await cur.fetchone()
    if row:
        for key in ("similar_questions", "negative_questions", "tags"):
            row[key] = _load(row.get(key))
        for key in ("reply_all", "disabled", "no_recommend"):
            row[key] = bool(row.get(key))
    return row


async def delete_faq_vectors(tenant_id: str, user_id: str, faq_id: str):
    from qdrant_client.models import FieldCondition, Filter, MatchValue

    from app.db import get_qdrant

    qdrant = get_qdrant()
    flt = Filter(must=[
        FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id)),
        FieldCondition(key="user_id", match=MatchValue(value=user_id)),
        FieldCondition(key="document_id", match=MatchValue(value=faq_id)),
    ])
    await qdrant.delete(
        collection_name=settings.chunk_qdrant_collection,
        points_selector=flt,
    )
