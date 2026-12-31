import base64
import hashlib
import json
import re
import time
import uuid

from asyncmy.cursors import DictCursor
from fastapi import APIRouter, Depends, HTTPException, Request

from app.agent.engine import agent_chat
from app.agent.runs import get_agent_run, list_agent_runs
from app.config import settings
from app.data_analysis.dataset import execute_readonly_sql, get_dataset, list_datasets
from app.db import get_mysql_pool
from app.observability import log
from app.session import ShortTermMemory
from app.mcp.client import get_mcp_manager
from app.models.chat_client import chat_complete
from app.models.registry import list_models
from app.outbox.repository import enqueue
from app.rag import hybrid, store
from app.rag.chat import rag_chat, search_context, strip_think
from app.rag.chunker import chunk_records
from app.rag.faq import create_faq, delete_faq, list_faqs
from app.rag.parsers import decode_content, parse_document, parse_faq_rows
from app.redis_client import get_redis
from app.schemas import (
    AgentChatRequest, DatasetAskRequest, DatasetQueryRequest, DocumentIngestRequest,
    FAQBatchRequest, FAQCreateRequest, IngestResult, KnowledgeBaseCreateRequest,
    KnowledgeBaseUpdateRequest, RAGChatRequest, SearchRequest, WebSearchRequest,
)
from app.security import CurrentUser, get_current_user
from app.websearch.provider import web_search as do_web_search

async def rate_limit(tenant_id: str, user_id: str, endpoint: str):
    key = f"weknora:rl:{tenant_id}:{endpoint}:{user_id}:{int(time.time() // 60)}"
    try:
        r = get_redis()
        n = await r.incr(key)
        if n == 1:
            await r.expire(key, 60)
    except HTTPException:
        raise
    except Exception as e:
        # Redis 不可用时放行，别让限流组件把接口打挂
        log.warning("rate limit skipped: %s", e)
        return
    if n > settings.rate_limit_per_minute:
        raise HTTPException(status_code=429, detail="rate limit exceeded")


async def enforce_rate_limit(request: Request, user: CurrentUser = Depends(get_current_user)):
    endpoint = request.url.path.strip("/").replace("/", ":")
    await rate_limit(user.tenant_id, user.user_id, endpoint)


# 挂到整个 router 上，所有接口一次性接线
router = APIRouter(prefix="/api/v1", dependencies=[Depends(enforce_rate_limit)])


def chunk_items(chunks: list[dict]) -> list[dict]:
    return [
        {
            "id": item["id"],
            "document_id": item.get("document_id", ""),
            "knowledge_base_id": item.get("kb_id", ""),
            "title": item.get("title"),
            "content": item.get("content", ""),
            "score": item.get("final_score", item.get("score")),
            "metadata": item.get("metadata"),
        }
        for item in chunks
    ]


@router.get("/tasks/{task_id}")
async def task_status(task_id: int, user: CurrentUser = Depends(get_current_user)):
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(
                "SELECT id, event_type, status, retry_count, last_error FROM weknora_outbox WHERE id=%s AND tenant_id=%s",
                (task_id, user.tenant_id),
            )
            row = await cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="task not found")
    return row


# ---------------- models ----------------

@router.get("/models")
async def get_models(user: CurrentUser = Depends(get_current_user)):
    from app.models.registry import list_models
    return list_models()


@router.get("/models/{model_id}")
async def get_model(model_id: str, user: CurrentUser = Depends(get_current_user)):
    from app.models.registry import list_models
    for group in list_models().values():
        for item in group:
            if item["id"] == model_id:
                return item
    raise HTTPException(status_code=404, detail="model not found")


# ---------------- knowledge bases ----------------

@router.post("/knowledge-bases")
async def create_knowledge_base(req: KnowledgeBaseCreateRequest, user: CurrentUser = Depends(get_current_user)):
    kb_id = await store.create_kb(
        user.tenant_id,
        user.user_id,
        req.name,
        req.embedding_model_id or settings.default_embedding_model,
        kb_type=req.kb_type,
        rerank_model_id=req.rerank_model_id or settings.default_rerank_model,
        description=req.description or "",
        config=req.config or {},
    )
    return await store.get_kb(user.tenant_id, user.user_id, kb_id)


@router.get("/knowledge-bases")
async def list_knowledge_bases(user: CurrentUser = Depends(get_current_user)):
    return await store.list_kbs(user.tenant_id, user.user_id)


@router.get("/knowledge-bases/{kb_id}")
async def get_knowledge_base(kb_id: str, user: CurrentUser = Depends(get_current_user)):
    kb = await store.get_kb(user.tenant_id, user.user_id, kb_id)
    if not kb:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    return kb


@router.put("/knowledge-bases/{kb_id}")
async def update_knowledge_base(kb_id: str, req: KnowledgeBaseUpdateRequest,
                                user: CurrentUser = Depends(get_current_user)):
    ok = await store.update_kb(user.tenant_id, user.user_id, kb_id, **req.model_dump(exclude_none=True))
    if not ok:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    return {"ok": True}


@router.delete("/knowledge-bases/{kb_id}")
async def delete_knowledge_base(kb_id: str, user: CurrentUser = Depends(get_current_user)):
    # 先取文档 id，删库后 documents 已被标记，异步清向量和 dataset 动态表还要用
    document_ids = await store.list_kb_document_ids(user.tenant_id, user.user_id, kb_id)
    ok = await store.delete_kb(user.tenant_id, user.user_id, kb_id)
    if not ok:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        task_id = await enqueue(conn, "delete_knowledge_base", {
            "tenant_id": user.tenant_id,
            "user_id": user.user_id,
            "kb_id": kb_id,
            "document_ids": document_ids,
        })
    return {"ok": True, "task_id": task_id}


@router.get("/knowledge-bases/{kb_id}/stats")
async def knowledge_base_stats(kb_id: str, user: CurrentUser = Depends(get_current_user)):
    kb = await store.get_kb(user.tenant_id, user.user_id, kb_id)
    if not kb:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    return await store.kb_stats(user.tenant_id, user.user_id, kb_id)


@router.post("/knowledge-bases/{kb_id}/copy")
async def copy_knowledge_base(kb_id: str, user: CurrentUser = Depends(get_current_user)):
    from app.data_analysis.dataset import TABLE_NAME_RE, _quote_ident, create_dataset_table

    kb = await store.get_kb(user.tenant_id, user.user_id, kb_id)
    if not kb:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    tenant_id, user_id = user.tenant_id, user.user_id
    new_id = str(uuid.uuid4())
    now = time.time()
    # (新文档 id, 新分块, 旧文档 id)
    copied = []
    faq_chunks = []
    dataset_jobs = []
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """INSERT INTO knowledge_bases
                   (id,tenant_id,user_id,name,description,kb_type,embedding_model_id,rerank_model_id,config,status,created_at,updated_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'active',%s,%s)""",
                (new_id, tenant_id, user_id, kb["name"] + " (copy)", kb.get("description"),
                 kb["kb_type"], kb["embedding_model_id"], kb.get("rerank_model_id"),
                 json.dumps(kb.get("config") or {}, ensure_ascii=False), now, now),
            )
            await cur.execute(
                "SELECT id, title, source_type, content_hash, metadata FROM documents WHERE tenant_id=%s AND user_id=%s AND kb_id=%s AND status!='deleted'",
                (tenant_id, user_id, kb_id),
            )
            docs = await cur.fetchall()

            CHUNK_INSERT = """INSERT INTO chunks
                   (id,tenant_id,user_id,kb_id,document_id,chunk_index,content,
                    start_at,end_at,source_type,metadata,status,created_at,updated_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'active',%s,%s)"""
            chunk_rows = []
            chunk_count_rows = []

            def _metadata(value):
                if isinstance(value, (str, bytes)):
                    try:
                        value = json.loads(value)
                    except Exception:
                        value = {}
                return value or {}

            # 文档、FAQ、分块各自一次 executemany，避免逐条往返
            doc_map = [(doc[0], str(uuid.uuid4())) for doc in docs]
            if doc_map:
                await cur.executemany(
                    """INSERT INTO documents
                       (id,tenant_id,user_id,kb_id,title,source_type,content_hash,status,chunk_count,metadata,created_at,updated_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,'ready',%s,%s,%s,%s)""",
                    [(new_doc_id, tenant_id, user_id, new_id, doc[1], doc[2], doc[3],
                      0, doc[4], now, now)
                     for doc, (_, new_doc_id) in zip(docs, doc_map)],
                )
            for old_doc_id, new_doc_id in doc_map:
                await cur.execute(
                    """SELECT content, chunk_index, start_at, end_at, source_type, metadata
                       FROM chunks WHERE tenant_id=%s AND user_id=%s AND document_id=%s AND status='active'
                       ORDER BY chunk_index""",
                    (tenant_id, user_id, old_doc_id),
                )
                chunks = []
                for row in await cur.fetchall():
                    metadata = _metadata(row[5])
                    chunk_id = str(uuid.uuid4())
                    chunk_rows.append((chunk_id, tenant_id, user_id, new_id, new_doc_id,
                                       row[1], row[0], row[2], row[3], row[4],
                                       json.dumps(metadata, ensure_ascii=False), now, now))
                    chunks.append({
                        "id": chunk_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "kb_id": new_id,
                        "document_id": new_doc_id,
                        "content": row[0],
                        "source_type": row[4],
                        "metadata": metadata,
                    })
                if chunks:
                    chunk_count_rows.append((len(chunks), new_doc_id, tenant_id))
                copied.append((new_doc_id, chunks, old_doc_id))

            # FAQ 连同它的分块一起复制，精确短路和推荐加分才不会丢
            await cur.execute(
                """SELECT id, question, answer, similar_questions, negative_questions, tags,
                          category, reply_all, disabled, no_recommend
                   FROM faqs WHERE tenant_id=%s AND user_id=%s AND kb_id=%s AND status='active'""",
                (tenant_id, user_id, kb_id),
            )
            src_faqs = await cur.fetchall()
            faq_map = [(row[0], str(uuid.uuid4())) for row in src_faqs]
            copied_faqs = len(faq_map)
            if faq_map:
                await cur.executemany(
                    """INSERT INTO faqs
                       (id,tenant_id,user_id,kb_id,question,answer,similar_questions,
                        negative_questions,tags,category,reply_all,disabled,
                        no_recommend,status,created_at,updated_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'active',%s,%s)""",
                    [(new_faq_id, tenant_id, user_id, new_id, row[1], row[2], row[3], row[4],
                      row[5], row[6], row[7], row[8], row[9], now, now)
                     for row, (_, new_faq_id) in zip(src_faqs, faq_map)],
                )
            for row, (old_faq_id, new_faq_id) in zip(src_faqs, faq_map):
                if row[8]:  # 停用的 FAQ 本来就没建分块
                    continue
                await cur.execute(
                    """SELECT content, chunk_index, start_at, end_at, source_type, metadata
                       FROM chunks WHERE tenant_id=%s AND user_id=%s AND document_id=%s AND status='active'""",
                    (tenant_id, user_id, old_faq_id),
                )
                for c in await cur.fetchall():
                    metadata = dict(_metadata(c[5]))
                    metadata["faq_id"] = new_faq_id
                    chunk_id = str(uuid.uuid4())
                    chunk_rows.append((chunk_id, tenant_id, user_id, new_id, new_faq_id,
                                       c[1], c[0], c[2], c[3], c[4],
                                       json.dumps(metadata, ensure_ascii=False), now, now))
                    faq_chunks.append({
                        "id": chunk_id,
                        "tenant_id": tenant_id,
                        "user_id": user_id,
                        "kb_id": new_id,
                        "document_id": new_faq_id,
                        "content": c[0],
                        "source_type": c[4],
                        "metadata": metadata,
                    })

            if chunk_rows:
                await cur.executemany(CHUNK_INSERT, chunk_rows)
            if chunk_count_rows:
                await cur.executemany(
                    "UPDATE documents SET chunk_count=%s WHERE id=%s AND tenant_id=%s",
                    chunk_count_rows,
                )

            # 结构化数据集按文档重建，读源动态表内容交给 create_dataset_table 建新表
            for new_doc_id, _, old_doc_id in copied:
                await cur.execute(
                    "SELECT table_name, schema_json FROM dataset_tables WHERE tenant_id=%s AND user_id=%s AND document_id=%s AND status='active'",
                    (tenant_id, user_id, old_doc_id),
                )
                for table_name, schema_json in await cur.fetchall():
                    if not TABLE_NAME_RE.match(table_name or ""):
                        continue
                    schema = json.loads(schema_json) if isinstance(schema_json, (str, bytes)) else (schema_json or [])
                    columns = [c["name"] for c in schema]
                    async with conn.cursor(DictCursor) as dcur:
                        await dcur.execute(f"SELECT * FROM {_quote_ident(table_name)}")
                        rows = await dcur.fetchall()
                    dataset_jobs.append((new_doc_id, columns, rows))

    for new_doc_id, columns, rows in dataset_jobs:
        await create_dataset_table(tenant_id, user_id, new_doc_id, columns, rows)

    task_ids = []
    async with pool.acquire() as conn:
        for new_doc_id, chunks, _ in copied:
            if not chunks:
                continue
            payload = {
                "tenant_id": tenant_id,
                "user_id": user_id,
                "kb_id": new_id,
                "document_id": new_doc_id,
                "chunks": chunks,
                "embedding_model_id": kb["embedding_model_id"],
            }
            task_ids.append(await enqueue(conn, "index_document", payload))
            # 图谱三表按新分块重新抽取，不复制旧实体 id
            task_ids.append(await enqueue(conn, "extract_entities", payload))
        if faq_chunks:
            task_ids.append(await enqueue(conn, "index_faq", {
                "tenant_id": tenant_id,
                "user_id": user_id,
                "kb_id": new_id,
                "chunks": faq_chunks,
                "embedding_model_id": kb["embedding_model_id"],
            }))
    return {
        "knowledge_base_id": new_id,
        "copied_documents": len(docs),
        "copied_faqs": copied_faqs,
        "copied_datasets": len(dataset_jobs),
        "task_ids": task_ids,
    }


# ---------------- documents ----------------

@router.post("/knowledge-bases/{kb_id}/documents")
async def ingest_document(kb_id: str, req: DocumentIngestRequest,
                          user: CurrentUser = Depends(get_current_user)):
    kb = await store.get_kb(user.tenant_id, user.user_id, kb_id)
    if not kb:
        raise HTTPException(status_code=404, detail="knowledge base not found")

    filename = req.filename or "document.txt"
    content = req.content
    file_bytes = None
    if req.content_base64:
        try:
            file_bytes = base64.b64decode(req.content_base64)
        except Exception:
            raise HTTPException(status_code=400, detail="invalid content_base64")
        if content is None:
            content = decode_content(file_bytes)

    if req.title:
        filename = req.title

    if not content and not file_bytes:
        raise HTTPException(status_code=400, detail="content or content_base64 is required")

    parsed = parse_document(filename, content, file_bytes)
    if not parsed.records:
        raise HTTPException(status_code=400, detail="no content parsed")

    # FAQ 导出的 CSV/JSON 直接进 FAQ 库，不再当普通文档切块
    faq_rows = parse_faq_rows(parsed.rows)
    if faq_rows:
        faq_ids = []
        for item in faq_rows:
            faq_ids.append(await create_faq(
                user.tenant_id,
                user.user_id, kb_id, item["question"], item["answer"],
                item["similar_questions"], item["negative_questions"],
                [item["category"]] if item["category"] else None,
                kb["embedding_model_id"],
                category=item["category"], reply_all=item["reply_all"],
                disabled=item["disabled"], no_recommend=item["no_recommend"],
            ))
        return IngestResult(
            document_id="", chunk_count=0, task_ids=[],
            faq_count=len(faq_ids), faq_ids=faq_ids,
        )

    raw_hash = hashlib.sha1((content or "").encode("utf-8"))
    if file_bytes:
        raw_hash.update(file_bytes)

    document_id = await store.create_document(
        user.tenant_id, user.user_id, kb_id, parsed.title, parsed.source_type,
        content_hash=raw_hash.hexdigest(), metadata={"columns": parsed.columns},
    )
    await store.update_document_status(user.tenant_id, document_id, "indexing")

    kb_config = kb.get("config") or {}
    chunks = chunk_records(
        parsed.records,
        size=kb_config.get("chunk_size", settings.chunk_size),
        overlap=kb_config.get("chunk_overlap", settings.chunk_overlap),
    )
    for chunk in chunks:
        chunk["tenant_id"] = user.tenant_id
        chunk["user_id"] = user.user_id
        chunk["kb_id"] = kb_id
        chunk["document_id"] = document_id
        chunk["source_type"] = "document"
    await store.insert_chunks(chunks)

    payload = {
        "tenant_id": user.tenant_id,
        "user_id": user.user_id,
        "kb_id": kb_id,
        "document_id": document_id,
        "chunks": chunks,
        "embedding_model_id": kb["embedding_model_id"],
    }
    task_ids = []
    dataset_id = None
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        task_ids.append(await enqueue(conn, "index_document", payload))
        task_ids.append(await enqueue(conn, "extract_entities", payload))
        if parsed.columns and parsed.rows:
            dataset_id = str(uuid.uuid4())
            task_ids.append(await enqueue(conn, "build_dataset_table", {
                "tenant_id": user.tenant_id,
                "user_id": user.user_id,
                "document_id": document_id,
                "columns": parsed.columns,
                "rows": parsed.rows,
                "dataset_id": dataset_id,
            }))

    return IngestResult(
        document_id=document_id,
        chunk_count=len(chunks),
        task_ids=task_ids,
        dataset_id=dataset_id,
    )


@router.get("/knowledge-bases/{kb_id}/documents")
async def list_documents(kb_id: str, user: CurrentUser = Depends(get_current_user)):
    return await store.list_documents(user.tenant_id, user.user_id, kb_id)


@router.get("/documents/{document_id}")
async def get_document(document_id: str, user: CurrentUser = Depends(get_current_user)):
    doc = await store.get_document(user.tenant_id, user.user_id, document_id)
    if not doc:
        raise HTTPException(status_code=404, detail="document not found")
    return doc


@router.delete("/documents/{document_id}")
async def delete_document(document_id: str, user: CurrentUser = Depends(get_current_user)):
    if not await store.delete_document(user.tenant_id, user.user_id, document_id):
        raise HTTPException(status_code=404, detail="document not found")
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        await enqueue(conn, "delete_document", {
            "tenant_id": user.tenant_id,
            "user_id": user.user_id,
            "document_id": document_id,
        })
    return {"ok": True}


@router.post("/documents/{document_id}/reindex")
async def reindex_document(document_id: str, user: CurrentUser = Depends(get_current_user)):
    doc = await store.get_document(user.tenant_id, user.user_id, document_id)
    if not doc:
        raise HTTPException(status_code=404, detail="document not found")
    kb = await store.get_kb(user.tenant_id, user.user_id, doc["kb_id"])
    if not kb:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    chunks = await store.get_chunks_by_document(user.tenant_id, user.user_id, document_id, 1000)
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        task_id = await enqueue(conn, "index_document", {
            "tenant_id": user.tenant_id,
            "user_id": user.user_id,
            "kb_id": doc["kb_id"],
            "document_id": document_id,
            "chunks": chunks,
            "embedding_model_id": kb["embedding_model_id"],
        })
    return {"task_id": task_id}


@router.get("/documents/{document_id}/chunks")
async def list_document_chunks(document_id: str, user: CurrentUser = Depends(get_current_user)):
    return chunk_items(await store.get_chunks_by_document(user.tenant_id, user.user_id, document_id, 1000))


# ---------------- FAQ ----------------

@router.post("/knowledge-bases/{kb_id}/faqs")
async def create_faq_endpoint(kb_id: str, req: FAQCreateRequest,
                              user: CurrentUser = Depends(get_current_user)):
    kb = await store.get_kb(user.tenant_id, user.user_id, kb_id)
    if not kb:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    faq_id = await create_faq(
        user.tenant_id,
        user.user_id, kb_id, req.question, req.answer,
        req.similar_questions, req.negative_questions, req.tags,
        req.embedding_model_id,
        category=req.category or "", reply_all=req.reply_all,
        disabled=req.disabled, no_recommend=req.no_recommend,
    )
    return {"faq_id": faq_id}


@router.post("/knowledge-bases/{kb_id}/faqs/batch")
async def batch_create_faqs(kb_id: str, req: FAQBatchRequest,
                            user: CurrentUser = Depends(get_current_user)):
    kb = await store.get_kb(user.tenant_id, user.user_id, kb_id)
    if not kb:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    ids = []
    for item in req.items:
        ids.append(await create_faq(
            user.tenant_id,
            user.user_id, kb_id, item.question, item.answer,
            item.similar_questions, item.negative_questions, item.tags,
            item.embedding_model_id,
            category=item.category or "", reply_all=item.reply_all,
            disabled=item.disabled, no_recommend=item.no_recommend,
        ))
    return {"faq_ids": ids}


@router.get("/knowledge-bases/{kb_id}/faqs")
async def list_faqs_endpoint(kb_id: str, user: CurrentUser = Depends(get_current_user)):
    kb = await store.get_kb(user.tenant_id, user.user_id, kb_id)
    if not kb:
        raise HTTPException(status_code=404, detail="knowledge base not found")
    return await list_faqs(user.tenant_id, user.user_id, kb_id)


@router.delete("/faqs/{faq_id}")
async def delete_faq_endpoint(faq_id: str, user: CurrentUser = Depends(get_current_user)):
    await delete_faq(user.tenant_id, user.user_id, faq_id)
    return {"ok": True}


@router.post("/faqs/search")
async def search_faqs(req: SearchRequest, user: CurrentUser = Depends(get_current_user)):
    chunks = await search_context(
        req.query, user.tenant_id, user.user_id, req.knowledge_base_ids, req.document_ids,
        req.top_k, req.embedding_model_id, req.rerank_model_id, req.enable_entity,
    )
    return chunk_items([c for c in chunks if c.get("source_type") == "faq"])


# ---------------- search and chat ----------------

@router.post("/search")
async def search(req: SearchRequest, user: CurrentUser = Depends(get_current_user)):
    chunks = await search_context(
        req.query, user.tenant_id, user.user_id, req.knowledge_base_ids, req.document_ids,
        req.top_k, req.embedding_model_id, req.rerank_model_id, req.enable_entity,
    )
    return chunk_items(chunks)


@router.post("/search/hybrid")
async def search_hybrid(req: SearchRequest, user: CurrentUser = Depends(get_current_user)):
    chunks = await hybrid.hybrid_search(
        req.query, user.tenant_id, user.user_id, req.knowledge_base_ids, req.document_ids,
        req.top_k, req.embedding_model_id,
    )
    return chunk_items(chunks)


@router.get("/knowledge-graph/relations")
async def knowledge_graph_relations(query: str = "", kb_id: str | None = None, limit: int = 20,
                                    relation: str | None = None,
                                    user: CurrentUser = Depends(get_current_user)):
    from app.rag.graph import query_relations

    if kb_id:
        kb = await store.get_kb(user.tenant_id, user.user_id, kb_id)
        if not kb:
            raise HTTPException(status_code=404, detail="knowledge base not found")
    return {
        "relations": await query_relations(
            query, user.tenant_id, user.user_id, [kb_id] if kb_id else None, limit, relation
        )
    }


@router.post("/rag/chat")
async def rag_chat_endpoint(req: RAGChatRequest, user: CurrentUser = Depends(get_current_user)):
    return await rag_chat(
        user.tenant_id,
        user.user_id, req.session_id, req.query,
        req.knowledge_base_ids, req.document_ids,
        req.chat_model_id, req.embedding_model_id, req.rerank_model_id,
        req.enable_rewrite, req.enable_entity,
    )


@router.post("/agent/chat")
async def agent_chat_endpoint(req: AgentChatRequest, user: CurrentUser = Depends(get_current_user)):
    return await agent_chat(
        user.tenant_id,
        user.user_id, req.session_id, req.query,
        req.knowledge_base_ids, req.document_ids,
        req.chat_model_id, req.embedding_model_id,
        req.enable_web, req.enable_mcp, req.max_iterations,
    )


@router.get("/agent/runs")
async def agent_runs(session_id: str | None = None, limit: int = 20,
                     user: CurrentUser = Depends(get_current_user)):
    return await list_agent_runs(user.tenant_id, user.user_id, session_id, limit)


@router.get("/agent/runs/{run_id}")
async def agent_run_detail(run_id: str, user: CurrentUser = Depends(get_current_user)):
    run = await get_agent_run(user.tenant_id, user.user_id, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="agent run not found")
    return run


# ---------------- data analysis ----------------

@router.get("/datasets")
async def datasets(user: CurrentUser = Depends(get_current_user)):
    return await list_datasets(user.tenant_id, user.user_id)


@router.get("/datasets/{dataset_id}/schema")
async def dataset_schema(dataset_id: str, user: CurrentUser = Depends(get_current_user)):
    dataset = await get_dataset(user.tenant_id, user.user_id, dataset_id)
    if not dataset:
        raise HTTPException(status_code=404, detail="dataset not found")
    return dataset


@router.post("/datasets/{dataset_id}/query")
async def dataset_query(dataset_id: str, req: DatasetQueryRequest,
                        user: CurrentUser = Depends(get_current_user)):
    return {"rows": await execute_readonly_sql(user.tenant_id, user.user_id, dataset_id, req.sql)}


def _strip_sql(text: str) -> str:
    text = (text or "").strip()
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


@router.post("/datasets/{dataset_id}/ask")
async def dataset_ask(dataset_id: str, req: DatasetAskRequest,
                      user: CurrentUser = Depends(get_current_user)):
    dataset = await get_dataset(user.tenant_id, user.user_id, dataset_id)
    if not dataset:
        raise HTTPException(status_code=404, detail="dataset not found")
    schema = json.dumps(dataset.get("schema_json") or [], ensure_ascii=False)
    _, resp = await chat_complete(
        [
            {"role": "system", "content": "你是 SQL 生成助手。只输出一条只读 SQL，使用 {table} 表示表名，不要解释。"},
            {"role": "user", "content": f"表结构：{schema}\n问题：{req.question}"},
        ],
        model_id=req.chat_model_id,
        temperature=0.0,
    )
    sql = _strip_sql(strip_think(resp.choices[0].message.content or ""))
    return {"sql": sql, "rows": await execute_readonly_sql(user.tenant_id, user.user_id, dataset_id, sql)}


# ---------------- web search and mcp ----------------

@router.post("/web-search")
async def web_search_endpoint(req: WebSearchRequest, user: CurrentUser = Depends(get_current_user)):
    return {"results": await do_web_search(req.query, req.max_results)}


@router.get("/mcp/services")
async def mcp_services(user: CurrentUser = Depends(get_current_user)):
    manager = get_mcp_manager()
    return [
        {"id": c.id, "name": c.name, "url": c.url, "enabled": c.enabled}
        for c in manager.clients.values()
    ]


@router.get("/mcp/tools")
async def mcp_tools(user: CurrentUser = Depends(get_current_user)):
    return {"tools": await get_mcp_manager().all_tools()}


@router.post("/mcp/services/{service_id}/test")
async def test_mcp_service(service_id: str, user: CurrentUser = Depends(get_current_user)):
    client = get_mcp_manager().clients.get(service_id)
    if not client:
        raise HTTPException(status_code=404, detail="mcp service not found")
    try:
        tools = await client.list_tools()
        return {"ok": True, "tools": len(tools)}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------------- sessions ----------------

@router.get("/sessions/{session_id}/messages")
async def get_session_messages(session_id: str, user: CurrentUser = Depends(get_current_user)):
    short = ShortTermMemory(user.tenant_id, user.user_id, session_id)
    return {"messages": await short.get_context()}


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str, user: CurrentUser = Depends(get_current_user)):
    r = get_redis()
    await r.delete(
        f"weknora:session:{user.tenant_id}:{user.user_id}:{session_id}:history",
        f"weknora:session:{user.tenant_id}:{user.user_id}:{session_id}:temp",
    )
    return {"ok": True}
