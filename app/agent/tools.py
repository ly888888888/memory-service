import re

from app.config import settings
from app.data_analysis.dataset import execute_readonly_sql, list_datasets
from app.mcp.client import get_mcp_manager
from app.rag import hybrid, store
from app.rag.graph import entity_search, query_relations
from app.websearch.provider import web_fetch, web_search


def _tool(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
            },
        },
    }


BUILTIN_TOOLS = [
    _tool("knowledge_search", "搜索知识库并返回相关片段", {
        "question": {"type": "string"},
    }, ["question"]),
    _tool("grep_chunks", "在已检索片段中按关键词过滤", {
        "question": {"type": "string"},
        "keyword": {"type": "string"},
    }, ["question", "keyword"]),
    _tool("list_knowledge_chunks", "列出指定文档的分块", {
        "document_id": {"type": "string"},
    }, ["document_id"]),
    _tool("get_document_info", "获取文档元信息", {
        "document_id": {"type": "string"},
    }, ["document_id"]),
    _tool("data_schema", "列出可用的结构化数据集和字段", {}),
    _tool("data_analysis", "对结构化数据集执行只读 SQL", {
        "dataset_id": {"type": "string"},
        "sql": {"type": "string"},
    }, ["dataset_id", "sql"]),
    _tool("database_query", "对结构化数据集执行只读 SQL，等价于 data_analysis", {
        "dataset_id": {"type": "string"},
        "sql": {"type": "string"},
    }, ["dataset_id", "sql"]),
    _tool("web_search", "联网搜索", {
        "query": {"type": "string"},
    }, ["query"]),
    _tool("web_fetch", "抓取网页正文", {
        "url": {"type": "string"},
    }, ["url"]),
    _tool("query_knowledge_graph",
          "按实体查询知识图谱关系边和关联片段。relation 可选，取值：包含/属于/组成/用于/位于/区别于/相关；"
          "问「包含哪些」「由什么组成」用「包含」，问「与XX的区别」用「区别于」，不传则返回全部类型", {
        "query": {"type": "string"},
        "relation": {"type": "string", "enum": ["包含", "属于", "组成", "用于", "位于", "区别于", "相关"]},
    }, ["query"]),
]


class ToolRegistry:
    def __init__(self, tenant_id: str, user_id: str, kb_ids: list[str] | None = None,
                 document_ids: list[str] | None = None,
                 enable_web: bool = False,
                 enable_mcp: bool = True,
                 embedding_model_id: str | None = None):
        self.tenant_id = tenant_id
        self.user_id = user_id
        self.kb_ids = kb_ids or []
        self.document_ids = document_ids or []
        self.enable_web = enable_web
        self.enable_mcp = enable_mcp
        self.embedding_model_id = embedding_model_id
        self.mcp = get_mcp_manager() if enable_mcp else None
        self.mcp_tools = []

    async def definitions(self) -> list[dict]:
        tools = list(BUILTIN_TOOLS)
        if not self.enable_web:
            tools = [t for t in tools if t["function"]["name"] not in ("web_search", "web_fetch")]
        if self.mcp:
            self.mcp_tools = await self.mcp.all_tools()
            for tool in self.mcp_tools:
                service = tool.get("_mcp_service", "mcp")
                name = self._mcp_tool_name(service, tool.get("name", "tool"))
                schema = tool.get("inputSchema") or {}
                tools.append(_tool(
                    name,
                    tool.get("description") or f"MCP tool {tool.get('name')}",
                    schema.get("properties") or {},
                    schema.get("required") or [],
                ))
        return tools

    @staticmethod
    def _mcp_tool_name(service: str, name: str) -> str:
        raw = f"mcp_{service}_{name}"
        return re.sub(r"[^a-zA-Z0-9_-]", "_", raw)

    async def execute(self, name: str, args: dict) -> dict:
        if name == "knowledge_search":
            chunks = await hybrid.hybrid_search(
                args.get("question", ""), self.tenant_id, self.user_id, self.kb_ids, self.document_ids,
                embedding_model_id=self.embedding_model_id,
            )
            return {"chunks": chunks[: settings.rag_top_k]}

        if name == "grep_chunks":
            keyword = (args.get("keyword") or "").lower()
            chunks = await hybrid.hybrid_search(
                args.get("question", ""), self.tenant_id, self.user_id, self.kb_ids, self.document_ids,
                embedding_model_id=self.embedding_model_id,
            )
            return {"chunks": [c for c in chunks if keyword in c.get("content", "").lower()][:10]}

        if name == "list_knowledge_chunks":
            chunks = await store.get_chunks_by_document(
                self.tenant_id, self.user_id, args.get("document_id", ""), 100
            )
            return {"chunks": chunks}

        if name == "get_document_info":
            doc = await store.get_document(self.tenant_id, self.user_id, args.get("document_id", ""))
            return {"document": doc}

        if name == "data_schema":
            return {"datasets": await list_datasets(self.tenant_id, self.user_id)}

        if name in ("data_analysis", "database_query"):
            rows = await execute_readonly_sql(
                self.tenant_id, self.user_id, args.get("dataset_id", ""), args.get("sql", "")
            )
            return {"rows": rows}

        if name == "web_search":
            return {"results": await web_search(args.get("query", ""))}

        if name == "web_fetch":
            return await web_fetch(args.get("url", ""))

        if name == "query_knowledge_graph":
            q = args.get("query", "")
            relation = args.get("relation") or None
            hits = await entity_search(q, self.tenant_id, self.user_id, self.kb_ids,
                                       relation=relation)
            relations = await query_relations(q, self.tenant_id, self.user_id, self.kb_ids,
                                              relation=relation)
            return {"chunks": hits, "relations": relations}

        if name.startswith("mcp_"):
            for tool in self.mcp_tools:
                service = tool.get("_mcp_service", "mcp")
                candidate = self._mcp_tool_name(service, tool.get("name", ""))
                if candidate == name:
                    result = await self.mcp.call(
                        service, tool.get("name"), args
                    )
                    return {"result": result}
            raise ValueError(f"unknown mcp tool: {name}")

        raise ValueError(f"unknown tool: {name}")
