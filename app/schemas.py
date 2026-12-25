from pydantic import BaseModel, Field
from typing import Optional


class KnowledgeBaseCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: Optional[str] = None
    kb_type: str = "document"
    embedding_model_id: Optional[str] = None
    rerank_model_id: Optional[str] = None
    config: Optional[dict] = None


class KnowledgeBaseUpdateRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    embedding_model_id: Optional[str] = None
    rerank_model_id: Optional[str] = None
    config: Optional[dict] = None


class DocumentIngestRequest(BaseModel):
    filename: str = "document.txt"
    title: Optional[str] = None
    content: Optional[str] = None
    content_base64: Optional[str] = None


class IngestResult(BaseModel):
    document_id: str
    chunk_count: int
    task_ids: list[int]
    dataset_id: Optional[str] = None
    faq_count: int = 0
    faq_ids: list[str] = []


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=4000)
    knowledge_base_ids: Optional[list[str]] = None
    document_ids: Optional[list[str]] = None
    top_k: Optional[int] = None
    embedding_model_id: Optional[str] = None
    rerank_model_id: Optional[str] = None
    enable_entity: bool = True


class RAGChatRequest(SearchRequest):
    session_id: str = Field(..., min_length=1, max_length=128)
    chat_model_id: Optional[str] = None
    enable_rewrite: bool = True


class AgentChatRequest(RAGChatRequest):
    enable_web: bool = False
    enable_mcp: bool = True
    max_iterations: Optional[int] = None


class FAQCreateRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=4000)
    answer: str = Field(..., min_length=1, max_length=8000)
    similar_questions: Optional[list[str]] = None
    negative_questions: Optional[list[str]] = None
    tags: Optional[list[str]] = None
    embedding_model_id: Optional[str] = None
    category: Optional[str] = None
    reply_all: bool = False
    disabled: bool = False
    no_recommend: bool = False


class FAQBatchRequest(BaseModel):
    items: list[FAQCreateRequest]


class DatasetQueryRequest(BaseModel):
    sql: str = Field(..., min_length=1, max_length=4000)


class DatasetAskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    chat_model_id: Optional[str] = None


class WebSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=1000)
    max_results: Optional[int] = None
