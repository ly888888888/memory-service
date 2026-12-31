import re

from app.config import settings
from app.session import ShortTermMemory
from app.models.chat_client import chat_complete
from app.rag import expand, graph, hybrid, merge, rewrite
from app.rag.faq import exact_match_faq
from app.rag.rerank import rerank_chunks


CONTEXT_TEMPLATE = """你是企业知识库助手。请只依据下面的资料回答问题。
如果资料不足以回答，请明确说“资料中没有足够信息”，不要编造。
回答涉及实体关系时，严格按「知识图谱关系」里的 relation 类型表述：
「包含/属于/组成/用于/位于」是正向关联，「区别于」只表示对比，不能当作组成或用途。

用户问题：
{{query}}

资料：
{{contexts}}

知识图谱关系：
{{relations}}

当前时间：{{current_time}}

回答："""


def strip_think(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()


def _dedupe(chunks: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for chunk in chunks:
        if chunk.get("id") in seen:
            continue
        seen.add(chunk.get("id"))
        out.append(chunk)
    return out


async def search_context(query: str, tenant_id: str, user_id: str, kb_ids: list[str] | None = None,
                         document_ids: list[str] | None = None,
                         top_k: int | None = None,
                         embedding_model_id: str | None = None,
                         rerank_model_id: str | None = None,
                         enable_entity: bool = True) -> list[dict]:
    top_k = top_k or settings.rag_top_k
    chunks = await hybrid.hybrid_search(
        query, tenant_id, user_id, kb_ids, document_ids, limit=top_k * 2,
        embedding_model_id=embedding_model_id,
    )

    if len(chunks) < max(1, top_k // 2):
        for variant in expand.expand_query(query)[1:4]:
            more = await hybrid.hybrid_search(
                variant, tenant_id, user_id, kb_ids, document_ids, limit=top_k,
                embedding_model_id=embedding_model_id,
            )
            chunks.extend(more)

    if enable_entity:
        entity_hits = await graph.entity_search(query, tenant_id, user_id, kb_ids, top_k * 2)
        if entity_hits:
            from app.rag import store

            entity_chunks = await store.get_chunks_by_ids(
                tenant_id, user_id, [item["id"] for item in entity_hits]
            )
            for chunk in entity_chunks:
                chunk["entity_score"] = next(
                    (h["entity_score"] for h in entity_hits if h["id"] == chunk["id"]), 0
                )
                chunk["score"] = max(chunk.get("score", 0), chunk["entity_score"])
            chunks.extend(entity_chunks)

    chunks = _dedupe(chunks)
    return await rerank_chunks(query, chunks, rerank_model_id, top_k=top_k)


def build_prompt(query: str, chunks: list[dict], relations: list[dict] | None = None) -> str:
    contexts = []
    for index, chunk in enumerate(chunks, 1):
        source = chunk.get("title") or chunk.get("document_id") or chunk.get("id")
        contexts.append(f"[{index}] 来源：{source}\n{chunk.get('content', '')}")
    from datetime import datetime

    return (CONTEXT_TEMPLATE
            .replace("{{query}}", query or "")
            .replace("{{contexts}}", "\n\n".join(contexts) or "（无资料）")
            .replace("{{relations}}", graph.format_relations(relations or []) or "（无关系）")
            .replace("{{current_time}}", datetime.now().strftime("%Y-%m-%d %H:%M")))


async def rag_chat(tenant_id: str, user_id: str, session_id: str, question: str,
                   kb_ids: list[str] | None = None,
                   document_ids: list[str] | None = None,
                   chat_model_id: str | None = None,
                   embedding_model_id: str | None = None,
                   rerank_model_id: str | None = None,
                   enable_rewrite: bool = True,
                   enable_entity: bool = True) -> dict:
    short = ShortTermMemory(tenant_id, user_id, session_id)

    # 问题和 FAQ 标准问法一模一样、且允许全部回复：答案原文直接返回，绕过 LLM
    hit = await exact_match_faq(tenant_id, user_id, question, kb_ids, document_ids)
    if hit:
        answer = hit["answer"]
        await short.add_message("user", question)
        await short.add_message("assistant", answer)
        return {
            "answer": answer,
            "session_id": session_id,
            "rewritten_query": question,
            "references": [{
                "chunk_id": hit["id"],
                "document_id": hit["id"],
                "knowledge_base_id": hit["kb_id"],
                "title": hit["question"],
                "score": 1.0,
                "content": answer[:1000],
            }],
            "model_id": None,
            "source": "faq_exact",
        }

    history = await short.get_context()
    rewritten = question
    if enable_rewrite:
        rewritten = await rewrite.rewrite_query(question, history)
        if rewritten != question:
            text = f"用户问题（已改写）：{rewritten}"
        else:
            text = rewritten
    else:
        text = rewritten

    chunks = await search_context(
        rewritten, tenant_id, user_id, kb_ids, document_ids,
        embedding_model_id=embedding_model_id,
        rerank_model_id=rerank_model_id,
        enable_entity=enable_entity,
    )
    chunks = merge.merge_chunks(chunks)
    relations = await graph.query_relations(rewritten, tenant_id, user_id, kb_ids) if enable_entity else []

    # 问题不完全一致时一律走 LLM；没检索到资料也让模型按模板回答
    messages = [
        {"role": "system", "content": "你是企业知识库助手。"},
        {"role": "user", "content": build_prompt(rewritten, chunks, relations)},
    ]
    model_id, resp = await chat_complete(
        messages, model_id=chat_model_id, temperature=0.2, max_tokens=2048
    )
    answer = strip_think(resp.choices[0].message.content or "")

    await short.add_message("user", question)
    await short.add_message("assistant", answer)

    references = [
        {
            "chunk_id": item.get("id"),
            "document_id": item.get("document_id"),
            "knowledge_base_id": item.get("kb_id"),
            "title": item.get("title") or item.get("document_id"),
            "score": item.get("final_score", item.get("score", 0)),
            "content": item.get("content", "")[:1000],
        }
        for item in chunks
    ]
    return {
        "answer": answer,
        "session_id": session_id,
        "rewritten_query": rewritten,
        "references": references,
        "model_id": model_id,
    }
