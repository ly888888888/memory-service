import re

from asyncmy.cursors import DictCursor

from app.config import settings
from app.db import get_mysql_pool
from app.rag import search as chunk_search, store


def split_tokens(query: str) -> list[str]:
    """中文按 2-gram 切，英文/数字按词切，去重保序。"""
    tokens = []
    for part in re.findall(r"[\w\u4e00-\u9fff]+", query or ""):
        if re.fullmatch(r"[\u4e00-\u9fff]+", part):
            if len(part) == 1:
                tokens.append(part)
            else:
                tokens.extend(part[i:i + 2] for i in range(len(part) - 1))
        elif len(part) > 1:
            tokens.append(part)
    seen = set()
    out = []
    for token in tokens:
        if token not in seen:
            seen.add(token)
            out.append(token)
    return out


async def keyword_search(query: str, tenant_id: str, user_id: str, kb_ids: list[str] | None = None,
                         document_ids: list[str] | None = None,
                         limit: int | None = None) -> list[dict]:
    limit = limit or settings.rag_top_k * 3
    tokens = split_tokens(query)[:12]
    if not tokens:
        return []

    # LOCATE 与 LIKE '%t%' 等价（token 只含文字），但省掉通配符模式匹配开销
    score_expr = " + ".join(["(LOCATE(%s, content) > 0)"] * len(tokens))
    sql = (
        f"SELECT id, ({score_expr}) AS kw_score FROM chunks "
        f"WHERE tenant_id=%s AND user_id=%s AND status='active' AND ({score_expr}) "
        f"AND kb_id IN (SELECT id FROM knowledge_bases WHERE tenant_id=%s AND user_id=%s AND status='active')"
    )
    values = tokens + [tenant_id, user_id] + tokens + [tenant_id, user_id]
    if kb_ids:
        sql += " AND kb_id IN ({})".format(",".join(["%s"] * len(kb_ids)))
        values.extend(kb_ids)
    if document_ids:
        sql += " AND document_id IN ({})".format(",".join(["%s"] * len(document_ids)))
        values.extend(document_ids)
    sql += " ORDER BY kw_score DESC LIMIT %s"
    values.append(limit)

    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(sql, tuple(values))
            rows = await cur.fetchall()

    return [
        {
            "id": str(row["id"]),
            "keyword_score": float(row.get("kw_score") or 0),
            "keyword_rank": i + 1,
            "source": "keyword",
        }
        for i, row in enumerate(rows)
    ]


def rrf_fuse(result_lists: list[list[dict]], k: int = 60) -> list[dict]:
    scores = {}
    metas = {}
    for hits in result_lists:
        for hit in hits:
            chunk_id = hit["id"]
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + hit.get("rank", 1))
            if chunk_id not in metas:
                metas[chunk_id] = dict(hit)
            else:
                metas[chunk_id].update(hit)

    fused = []
    for chunk_id, score in scores.items():
        item = metas[chunk_id]
        item["id"] = chunk_id
        item["rrf_score"] = score
        item["score"] = score
        fused.append(item)
    fused.sort(key=lambda x: x["rrf_score"], reverse=True)
    return fused


async def hybrid_search(query: str, tenant_id: str, user_id: str, kb_ids: list[str] | None = None,
                        document_ids: list[str] | None = None,
                        limit: int | None = None,
                        embedding_model_id: str | None = None) -> list[dict]:
    limit = limit or settings.rag_top_k
    # 查询向量必须与入库向量同源，否则同一 collection 里会混用不同模型的向量
    if kb_ids:
        kb_model = await store.get_embedding_model_for_kbs(tenant_id, user_id, kb_ids)
        if kb_model:
            embedding_model_id = kb_model
    vector_hits = await chunk_search.vector_search(
        query,
        tenant_id,
        user_id,
        kb_ids=kb_ids,
        document_ids=document_ids,
        top_k=limit * 3,
        embedding_model_id=embedding_model_id,
    )
    keyword_hits = await keyword_search(query, tenant_id, user_id, kb_ids, document_ids, limit * 3)

    for item in vector_hits:
        item["rank"] = item.get("vector_rank", 1)
    for item in keyword_hits:
        item["rank"] = item.get("keyword_rank", 1)

    fused = rrf_fuse([vector_hits, keyword_hits])
    chunks = await chunk_search.load_chunks(tenant_id, user_id, fused[: limit * 3])
    for item in chunks:
        hit = next((h for h in fused if h["id"] == item["id"]), {})
        item["rrf_score"] = hit.get("rrf_score", 0.0)
        item["score"] = hit.get("rrf_score", 0.0)
        item["vector_score"] = hit.get("vector_score", 0.0)
        item["keyword_score"] = hit.get("keyword_score", 0.0)
        item["source"] = "hybrid"
    return chunks[:limit]
