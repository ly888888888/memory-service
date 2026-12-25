import os

from openai import AsyncOpenAI

from app.config import get_model_config


_clients = {}


def get_embedding_client(model_id: str | None = None):
    model_id, cfg = get_model_config("embedding", model_id)
    if model_id not in _clients:
        api_key = os.getenv(cfg["api_key_env"], "")
        if not api_key:
            raise ValueError(f"missing API key in env: {cfg['api_key_env']}")
        _clients[model_id] = AsyncOpenAI(
            api_key=api_key,
            base_url=cfg.get("base_url"),
            timeout=120,
        )
    return model_id, cfg, _clients[model_id]


async def embed_texts(texts: list[str], model_id: str | None = None) -> list[list[float]]:
    if not texts:
        return []
    model_id, cfg, client = get_embedding_client(model_id)
    resp = await client.embeddings.create(
        model=model_id,
        input=texts,
        dimensions=cfg.get("dim"),
    )
    return [item.embedding for item in resp.data]


async def embed_text(text: str, model_id: str | None = None) -> list[float]:
    vectors = await embed_texts([text], model_id)
    return vectors[0]
