import json
import os

from dotenv import load_dotenv
from pydantic_settings import BaseSettings

# .env 注入 os.environ，模型客户端用 os.getenv 读 API Key
load_dotenv()

class Settings(BaseSettings):
    mysql_host: str = "127.0.0.1"
    mysql_port: int = 3306
    mysql_user: str = "root"
    mysql_password: str
    mysql_database: str = "weknora_db"
    mysql_pool_min: int = 2
    mysql_pool_max: int = 20

    qdrant_host: str = "127.0.0.1"
    qdrant_port: int = 6333
    embedding_dim: int = 1024

    redis_host: str = "127.0.0.1"
    redis_port: int = 6379
    redis_max_connections: int = 50

    deepseek_api_key: str
    dashscope_api_key: str
    embedding_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"

    jwt_secret: str = "change-me"
    jwt_algorithm: str = "HS256"
    jwt_expire_seconds: int = 3600
    allow_anonymous: bool = False

    rate_limit_per_minute: int = 60

    outbox_poll_interval: float = 2.0
    outbox_batch_size: int = 50
    outbox_max_retry: int = 5

    log_level: str = "INFO"

    # WeKnora backend migration settings
    chunk_qdrant_collection: str = "weknora_chunks"
    chunk_size: int = 800
    chunk_overlap: int = 100
    rag_top_k: int = 5
    vector_threshold: float = 0.0
    keyword_threshold: float = 0.0
    rerank_top_n: int = 20
    rerank_threshold: float = 0.0
    max_context_chars: int = 12000
    max_iterations: int = 6
    web_search_max_results: int = 5
    sql_limit: int = 200

    default_chat_model: str = "deepseek-chat"
    default_embedding_model: str = "text-embedding-v4"
    default_rerank_model: str = "qwen3-rerank"

    web_search_api_key: str = ""
    web_search_base_url: str = ""
    web_search_provider: str = "disabled"
    mcp_services_json: str = "[]"

    class Config:
        env_file = ".env"
        extra = "ignore"

settings = Settings()

CHAT_MODELS = {
    "deepseek-chat": {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com",
        "api_key_env": "DEEPSEEK_API_KEY",
        "is_default": True,
    },
    "qwen-plus": {
        "provider": "openai-compatible",
        "base_url": settings.embedding_base_url,
        "api_key_env": "DASHSCOPE_API_KEY",
    },
}

EMBEDDING_MODELS = {
    "text-embedding-v4": {
        "provider": "openai-compatible",
        "base_url": settings.embedding_base_url,
        "api_key_env": "DASHSCOPE_API_KEY",
        "dim": settings.embedding_dim,
        "is_default": True,
    }
}

RERANK_MODELS = {
    "qwen3-rerank": {
        "provider": "openai-compatible",
        "base_url": "https://dashscope.aliyuncs.com/compatible-api/v1",
        "api_key_env": "DASHSCOPE_API_KEY",
        "path": "/reranks",
    },
}

def get_model_config(model_type: str, model_id: str | None = None) -> tuple[str, dict]:
    if model_type == "chat":
        registry = CHAT_MODELS
        default = settings.default_chat_model
    elif model_type == "embedding":
        registry = EMBEDDING_MODELS
        default = settings.default_embedding_model
    elif model_type == "rerank":
        registry = RERANK_MODELS
        default = settings.default_rerank_model
    else:
        raise ValueError(f"unknown model type: {model_type}")

    model_id = model_id or default
    if model_id not in registry:
        raise ValueError(f"unknown {model_type} model: {model_id}")
    return model_id, registry[model_id]

def get_mcp_services() -> list[dict]:
    try:
        data = json.loads(settings.mcp_services_json or "[]")
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []
