import asyncio

import asyncmy
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import Distance, VectorParams, PayloadSchemaType
from app.config import settings
from app.observability import log

_mysql_pool = None
_qdrant = None

OUTBOX_DDL = """
CREATE TABLE IF NOT EXISTS weknora_outbox (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL,
    event_type VARCHAR(32) NOT NULL,
    payload JSON NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'pending',
    retry_count INT NOT NULL DEFAULT 0,
    max_retry INT NOT NULL DEFAULT 5,
    last_error TEXT NULL,
    created_at DOUBLE NOT NULL,
    updated_at DOUBLE NOT NULL,
    INDEX idx_outbox_status (status, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

KNOWLEDGE_BASES_DDL = """
CREATE TABLE IF NOT EXISTS knowledge_bases (
    id VARCHAR(36) PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    name VARCHAR(128) NOT NULL,
    description TEXT NULL,
    kb_type VARCHAR(32) NOT NULL DEFAULT 'document',
    embedding_model_id VARCHAR(128) NOT NULL,
    rerank_model_id VARCHAR(128) NULL,
    config JSON NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at DOUBLE NOT NULL,
    updated_at DOUBLE NOT NULL,
    INDEX idx_kb_user (tenant_id, user_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

DOCUMENTS_DDL = """
CREATE TABLE IF NOT EXISTS documents (
    id VARCHAR(36) PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    kb_id VARCHAR(36) NOT NULL,
    title VARCHAR(255) NOT NULL,
    source_type VARCHAR(32) NOT NULL,
    content_hash VARCHAR(64) NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'pending',
    chunk_count INT NOT NULL DEFAULT 0,
    metadata JSON NULL,
    created_at DOUBLE NOT NULL,
    updated_at DOUBLE NOT NULL,
    INDEX idx_doc_kb (tenant_id, kb_id, user_id, status),
    INDEX idx_doc_hash (tenant_id, user_id, content_hash)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

CHUNKS_DDL = """
CREATE TABLE IF NOT EXISTS chunks (
    id VARCHAR(36) PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    kb_id VARCHAR(36) NOT NULL,
    document_id VARCHAR(36) NOT NULL,
    chunk_index INT NOT NULL,
    content TEXT NOT NULL,
    start_at INT NOT NULL DEFAULT 0,
    end_at INT NOT NULL DEFAULT 0,
    pre_chunk_id VARCHAR(36) NULL,
    next_chunk_id VARCHAR(36) NULL,
    source_type VARCHAR(32) NOT NULL DEFAULT 'document',
    metadata JSON NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at DOUBLE NOT NULL,
    updated_at DOUBLE NOT NULL,
    INDEX idx_chunk_doc (tenant_id, document_id, chunk_index),
    INDEX idx_chunk_kb (tenant_id, kb_id, user_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

FAQS_DDL = """
CREATE TABLE IF NOT EXISTS faqs (
    id VARCHAR(36) PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    kb_id VARCHAR(36) NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    similar_questions JSON NULL,
    negative_questions JSON NULL,
    tags JSON NULL,
    category VARCHAR(255) NOT NULL DEFAULT '',
    reply_all TINYINT(1) NOT NULL DEFAULT 0,
    disabled TINYINT(1) NOT NULL DEFAULT 0,
    no_recommend TINYINT(1) NOT NULL DEFAULT 0,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at DOUBLE NOT NULL,
    updated_at DOUBLE NOT NULL,
    INDEX idx_faq_kb (tenant_id, kb_id, user_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

DATASET_TABLES_DDL = """
CREATE TABLE IF NOT EXISTS dataset_tables (
    id VARCHAR(36) PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    document_id VARCHAR(36) NOT NULL,
    table_name VARCHAR(64) NOT NULL,
    schema_json JSON NOT NULL,
    row_count INT NOT NULL DEFAULT 0,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at DOUBLE NOT NULL,
    INDEX idx_dataset_doc (tenant_id, document_id, user_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

ENTITIES_DDL = """
CREATE TABLE IF NOT EXISTS entities (
    id VARCHAR(36) PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    kb_id VARCHAR(36) NOT NULL,
    name VARCHAR(128) NOT NULL,
    entity_type VARCHAR(64) NOT NULL DEFAULT 'other',
    metadata JSON NULL,
    created_at DOUBLE NOT NULL,
    INDEX idx_entity_kb (tenant_id, kb_id, user_id, name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

ENTITY_RELATIONS_DDL = """
CREATE TABLE IF NOT EXISTS entity_relations (
    id VARCHAR(36) PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    kb_id VARCHAR(36) NOT NULL,
    from_entity VARCHAR(128) NOT NULL,
    to_entity VARCHAR(128) NOT NULL,
    relation VARCHAR(128) NOT NULL,
    weight DOUBLE NOT NULL DEFAULT 1.0,
    created_at DOUBLE NOT NULL,
    INDEX idx_relation_kb (tenant_id, kb_id, user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

CHUNK_ENTITIES_DDL = """
CREATE TABLE IF NOT EXISTS chunk_entities (
    chunk_id VARCHAR(36) NOT NULL,
    entity_id VARCHAR(36) NOT NULL,
    tenant_id VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    kb_id VARCHAR(36) NOT NULL,
    created_at DOUBLE NOT NULL,
    PRIMARY KEY (chunk_id, entity_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

AGENT_RUNS_DDL = """
CREATE TABLE IF NOT EXISTS agent_runs (
    id VARCHAR(36) PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    session_id VARCHAR(128) NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NULL,
    steps_json JSON NULL,
    references_json JSON NULL,
    model_id VARCHAR(128) NULL,
    created_at DOUBLE NOT NULL,
    INDEX idx_agent_session (tenant_id, user_id, session_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

async def init_mysql():
    global _mysql_pool
    conn = await asyncmy.connect(
        host=settings.mysql_host, port=settings.mysql_port,
        user=settings.mysql_user, password=settings.mysql_password,
    )
    try:
        async with conn.cursor() as cur:
            await cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{settings.mysql_database}` "
                "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
    finally:
        conn.close()

    _mysql_pool = await asyncmy.create_pool(
        host=settings.mysql_host, port=settings.mysql_port,
        user=settings.mysql_user, password=settings.mysql_password,
        database=settings.mysql_database,
        minsize=settings.mysql_pool_min, maxsize=settings.mysql_pool_max,
        autocommit=True, charset="utf8mb4",
    )
    async with _mysql_pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute(OUTBOX_DDL)
            await cur.execute(KNOWLEDGE_BASES_DDL)
            await cur.execute(DOCUMENTS_DDL)
            await cur.execute(CHUNKS_DDL)
            await cur.execute(FAQS_DDL)
            await cur.execute(DATASET_TABLES_DDL)
            await cur.execute(ENTITIES_DDL)
            await cur.execute(ENTITY_RELATIONS_DDL)
            await cur.execute(CHUNK_ENTITIES_DDL)
            await cur.execute(AGENT_RUNS_DDL)

async def close_mysql():
    global _mysql_pool
    if _mysql_pool:
        _mysql_pool.close()
        await _mysql_pool.wait_closed()
        _mysql_pool = None

def get_mysql_pool():
    return _mysql_pool

async def _qdrant_retry(operation: str, call):
    # Qdrant 前面挂了 WAF 时会间歇返回 403，重试几次再判定失败
    for attempt in range(3):
        try:
            return await call()
        except Exception as e:
            # 索引已存在是重启幂等，不重试也不刷警告
            if attempt == 2 or "already exists" in str(e).lower():
                if attempt == 2:
                    log.warning("qdrant %s failed: %s", operation, e)
                raise
            log.warning("qdrant %s retry %s: %s", operation, attempt + 1, e)
            await asyncio.sleep(0.3 * (attempt + 1))


async def init_qdrant():
    global _qdrant
    _qdrant = AsyncQdrantClient(host=settings.qdrant_host, port=settings.qdrant_port)
    collections = await _qdrant_retry("get_collections", _qdrant.get_collections)
    existing = {c.name for c in collections.collections}

    if settings.chunk_qdrant_collection not in existing:
        await _qdrant_retry(
            "create_collection",
            lambda: _qdrant.create_collection(
                collection_name=settings.chunk_qdrant_collection,
                vectors_config=VectorParams(size=settings.embedding_dim, distance=Distance.COSINE),
            ),
        )
    for field in ("tenant_id", "user_id", "kb_id", "document_id", "source_type", "status"):
        try:
            await _qdrant_retry(
                "create_payload_index",
                lambda f=field: _qdrant.create_payload_index(
                    collection_name=settings.chunk_qdrant_collection,
                    field_name=f,
                    field_schema=PayloadSchemaType.KEYWORD,
                ),
            )
        except Exception as e:
            # 重启时索引已存在属正常幂等；其它失败要留日志，不能静默吞掉
            if "already exists" not in str(e).lower():
                log.warning("qdrant payload index %s not ready: %s", field, e)

async def close_qdrant():
    global _qdrant
    if _qdrant:
        await _qdrant.close()
        _qdrant = None

def get_qdrant():
    return _qdrant