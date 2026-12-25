import math
import re

from app.config import settings
from app.models.rerank_client import rerank as model_rerank
from app.observability import log


def _token_set(text: str) -> set[str]:
    return set(re.findall(r"[\w\u4e00-\u9fff]+", text or ""))


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _position_prior(chunk: dict) -> float:
    start = chunk.get("start_at") or 0
    end = chunk.get("end_at") or 0
    if end <= start:
        return 1.0
    prior = 1.0 + 0.05 * math.exp(-start / max(end, 1))
    return max(0.95, min(1.05, prior))


def _source_weight(chunk: dict) -> float:
    metadata = chunk.get("metadata") or {}
    if chunk.get("source_type") == "faq":
        if metadata.get("no_recommend"):
            return 1.0
        return float(metadata.get("faq_score_boost", 1.1))
    if metadata.get("source") == "web":
        return 0.95
    return 1.0


def mmr_select(candidates: list[dict], top_k: int, lambda_: float = 0.7) -> list[dict]:
    if not candidates:
        return []
    selected = [candidates[0]]
    remaining = candidates[1:]

    while remaining and len(selected) < top_k:
        best = None
        best_score = -1e9
        for item in remaining:
            tokens = _token_set(item.get("content", ""))
            redundancy = max(_jaccard(tokens, _token_set(s.get("content", ""))) for s in selected)
            score = lambda_ * item.get("final_score", 0.0) - (1 - lambda_) * redundancy
            if score > best_score:
                best_score = score
                best = item
        selected.append(best)
        remaining.remove(best)
    return selected


async def rerank_chunks(query: str, chunks: list[dict], model_id: str | None = None,
                        top_k: int | None = None) -> list[dict]:
    if not chunks:
        return []
    top_k = top_k or settings.rag_top_k
    candidates = chunks[: settings.rerank_top_n]

    try:
        scores = await model_rerank(
            query,
            [item.get("content", "") for item in candidates],
            model_id,
        )
    except Exception as e:
        log.warning("rerank failed, fallback to recall score: %s", e)
        scores = [0.0] * len(candidates)

    for item, model_score in zip(candidates, scores):
        recall_score = float(item.get("score") or item.get("rrf_score") or 0.0)
        composite = (
            0.6 * float(model_score)
            + 0.3 * recall_score
            + 0.1 * _source_weight(item)
        )
        item["model_score"] = float(model_score)
        item["final_score"] = composite * _position_prior(item)

    candidates.sort(key=lambda x: x["final_score"], reverse=True)
    candidates = [c for c in candidates if c["final_score"] >= settings.rerank_threshold]
    return mmr_select(candidates, top_k)
