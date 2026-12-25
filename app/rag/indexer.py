import time

from qdrant_client.models import PointStruct, Filter, FieldCondition, MatchValue

from app.config import settings
from app.db import get_qdrant
from app.models.embedding_client import embed_texts


async def index_chunks(chunks: list[dict], embedding_model_id: str | None = None):
    if not chunks:
        return
    texts = [item["content"] for item in chunks]
    vectors = await embed_texts(texts, embedding_model_id)
    points = []
    for item, vector in zip(chunks, vectors):
        payload = {
            "tenant_id": item["tenant_id"],
            "user_id": item["user_id"],
            "kb_id": item["kb_id"],
            "document_id": item["document_id"],
            "chunk_id": item["id"],
            "source_type": item.get("source_type", "document"),
            "status": "active",
            "embedding_model_id": embedding_model_id or settings.default_embedding_model,
            "updated_at": time.time(),
        }
        tags = (item.get("metadata") or {}).get("tags")
        if tags:
            payload["tags"] = tags
        points.append(PointStruct(id=item["id"], vector=vector, payload=payload))

    qdrant = get_qdrant()
    await qdrant.upsert(collection_name=settings.chunk_qdrant_collection, points=points)


async def delete_document_vectors(tenant_id: str, user_id: str, document_id: str):
    qdrant = get_qdrant()
    flt = Filter(must=[
        FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id)),
        FieldCondition(key="user_id", match=MatchValue(value=user_id)),
        FieldCondition(key="document_id", match=MatchValue(value=document_id)),
    ])
    await qdrant.delete(
        collection_name=settings.chunk_qdrant_collection,
        points_selector=flt,
    )


async def delete_kb_vectors(tenant_id: str, user_id: str, kb_id: str):
    qdrant = get_qdrant()
    flt = Filter(must=[
        FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id)),
        FieldCondition(key="user_id", match=MatchValue(value=user_id)),
        FieldCondition(key="kb_id", match=MatchValue(value=kb_id)),
    ])
    await qdrant.delete(
        collection_name=settings.chunk_qdrant_collection,
        points_selector=flt,
    )
