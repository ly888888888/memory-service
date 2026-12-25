from qdrant_client.models import FieldCondition, Filter, MatchAny, MatchValue

from app.config import settings
from app.db import get_qdrant
from app.models.embedding_client import embed_text
from app.rag import store


def _build_filter(tenant_id: str, user_id: str, kb_ids: list[str],
                  document_ids: list[str] | None) -> Filter:
    must = [
        FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id)),
        FieldCondition(key="user_id", match=MatchValue(value=user_id)),
        FieldCondition(key="status", match=MatchValue(value="active")),
        # kb_ids 由 vector_search 过滤成 active 的知识库，删掉的库向量即使残留也查不到
        FieldCondition(key="kb_id", match=MatchAny(any=kb_ids)),
    ]
    if document_ids:
        must.append(FieldCondition(key="document_id", match=MatchAny(any=document_ids)))
    return Filter(must=must)


async def vector_search(query: str, tenant_id: str, user_id: str, kb_ids: list[str] | None = None,
                        document_ids: list[str] | None = None, top_k: int | None = None,
                        embedding_model_id: str | None = None,
                        threshold: float | None = None) -> list[dict]:
    top_k = top_k or settings.rag_top_k
    threshold = settings.vector_threshold if threshold is None else threshold
    active_kb_ids = await store.list_active_kb_ids(tenant_id, user_id)
    if kb_ids:
        active_kb_ids = [kb for kb in active_kb_ids if kb in kb_ids]
    if not active_kb_ids:
        return []
    vector = await embed_text(query, embedding_model_id)
    qdrant = get_qdrant()
    flt = _build_filter(tenant_id, user_id, active_kb_ids, document_ids)
    limit = max(top_k * 3, 15)

    res = await qdrant.query_points(
        collection_name=settings.chunk_qdrant_collection,
        query=vector,
        query_filter=flt,
        limit=limit,
        score_threshold=threshold,
        with_payload=False,
    )
    hits = res.points

    results = []
    for rank, hit in enumerate(hits):
        results.append({
            "id": str(hit.id),
            "vector_score": float(hit.score),
            "vector_rank": rank + 1,
            "source": "vector",
        })
    return results


async def load_chunks(tenant_id: str, user_id: str, hits: list[dict]) -> list[dict]:
    ids = [item["id"] for item in hits]
    rows = await store.get_chunks_by_ids(tenant_id, user_id, ids)
    row_map = {row["id"]: row for row in rows}
    out = []
    for hit in hits:
        row = row_map.get(hit["id"])
        if not row:
            continue
        item = dict(row)
        item.update({
            "score": hit.get("vector_score", 0.0),
            "recall_score": hit.get("vector_score", 0.0),
            "vector_score": hit.get("vector_score", 0.0),
            "vector_rank": hit.get("vector_rank"),
            "keyword_score": hit.get("keyword_score", 0.0),
            "keyword_rank": hit.get("keyword_rank"),
            "source": hit.get("source", "vector"),
        })
        out.append(item)
    return out
