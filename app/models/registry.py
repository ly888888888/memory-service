from app.config import CHAT_MODELS, EMBEDDING_MODELS, RERANK_MODELS, settings


def list_models() -> dict:
    def pack(models, default):
        return [
            {
                "id": model_id,
                "provider": cfg.get("provider"),
                "is_default": model_id == default,
            }
            for model_id, cfg in models.items()
        ]

    return {
        "chat": pack(CHAT_MODELS, settings.default_chat_model),
        "embedding": pack(EMBEDDING_MODELS, settings.default_embedding_model),
        "rerank": pack(RERANK_MODELS, settings.default_rerank_model),
    }
