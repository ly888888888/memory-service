import os

import httpx

from app.config import get_model_config
from app.observability import LLM_TOKENS


async def rerank(query: str, documents: list[str], model_id: str | None = None) -> list[float]:
    if not documents:
        return []
    model_id, cfg = get_model_config("rerank", model_id)
    api_key = os.getenv(cfg["api_key_env"], "")
    if not api_key:
        raise ValueError(f"missing API key in env: {cfg['api_key_env']}")

    base_url = cfg.get("base_url", "").rstrip("/")
    url = f"{base_url}{cfg.get('path', '/rerank')}"

    payload = {
        "model": model_id,
        "query": query,
        "documents": documents,
        "top_n": len(documents),
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(url, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()

    LLM_TOKENS.labels(model=model_id, kind="rerank").inc(len(documents))

    results = data.get("results") or []
    scores = [0.0] * len(documents)
    for item in results:
        idx = item.get("index")
        score = item.get("relevance_score", item.get("score", 0.0))
        if isinstance(idx, int) and 0 <= idx < len(scores):
            scores[idx] = float(score)
    return scores
