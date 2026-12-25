import asyncio
import json
import os
import uuid

import httpx

from app.config import get_mcp_services
from app.observability import log

PROTOCOL_VERSION = "2025-06-18"


class MCPHttpError(RuntimeError):
    def __init__(self, service: str, resp: httpx.Response):
        self.status_code = resp.status_code
        super().__init__(f"MCP {service} HTTP {resp.status_code}: {resp.text[:300]}")


def _parse_sse(text: str, expect_id: str | None = None) -> dict:
    """从 SSE 响应里取 JSON-RPC 响应消息，忽略进度通知等其它事件。"""
    events = []
    data_lines = []
    for line in text.splitlines():
        if not line.strip():
            if data_lines:
                events.append("\n".join(data_lines))
                data_lines = []
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    if data_lines:
        events.append("\n".join(data_lines))
    for raw in events:
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if "result" in data or "error" in data:
            if expect_id is None or str(data.get("id")) == str(expect_id):
                return data
    raise RuntimeError("no JSON-RPC response found in MCP SSE stream")


class MCPClient:
    def __init__(self, cfg: dict):
        self.id = cfg.get("id") or cfg.get("name") or "mcp"
        self.name = cfg.get("name") or self.id
        self.url = (cfg.get("url") or "").rstrip("/")
        self.token_env = cfg.get("token_env") or cfg.get("api_key_env")
        self.enabled = cfg.get("enabled", True)
        self.transport = cfg.get("transport") or "streamable-http"
        self.extra_headers = dict(cfg.get("headers") or {})
        self.session_id = None
        self.protocol_version = None
        self.tools = None
        self._initialized = False
        self._init_lock = asyncio.Lock()

    def _headers(self) -> dict:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        headers.update(self.extra_headers)
        if self.token_env:
            token = os.getenv(self.token_env, "")
            if token:
                headers["Authorization"] = f"Bearer {token}"
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        return headers

    async def _post(self, payload: dict) -> httpx.Response:
        if not self.url:
            raise ValueError(f"MCP service {self.id} has no url")
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(self.url, json=payload, headers=self._headers())
        if resp.status_code >= 400:
            raise MCPHttpError(self.id, resp)
        return resp

    @staticmethod
    def _decode(resp: httpx.Response, expect_id: str) -> dict:
        if not resp.content:
            raise RuntimeError("empty MCP response")
        if "text/event-stream" in resp.headers.get("content-type", ""):
            return _parse_sse(resp.text, expect_id)
        try:
            return resp.json()
        except ValueError:
            return _parse_sse(resp.text, expect_id)

    @staticmethod
    def _raise_rpc_error(data: dict):
        err = data.get("error")
        if isinstance(err, dict):
            raise RuntimeError(err.get("message") or str(err))
        raise RuntimeError(str(err))

    async def _request(self, method: str, params: dict | None = None,
                       notification: bool = False) -> dict:
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not notification:
            payload["id"] = str(uuid.uuid4())
        resp = await self._post(payload)
        if notification:
            return {}
        data = self._decode(resp, payload["id"])
        if data.get("error"):
            self._raise_rpc_error(data)
        return data.get("result") or {}

    async def _initialize(self):
        async with self._init_lock:
            if self._initialized:
                return
            if self.transport not in ("streamable-http", "streamable_http", "http"):
                raise ValueError(
                    f"MCP service {self.id}: unsupported transport {self.transport!r}, "
                    "only streamable-http is implemented"
                )
            self.session_id = None
            self.protocol_version = None
            payload = {
                "jsonrpc": "2.0",
                "id": str(uuid.uuid4()),
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "weknora-memory-service", "version": "1.0"},
                },
            }
            resp = await self._post(payload)
            data = self._decode(resp, payload["id"])
            if data.get("error"):
                self._raise_rpc_error(data)
            result = data.get("result") or {}
            self.session_id = resp.headers.get("mcp-session-id") or None
            self.protocol_version = result.get("protocolVersion") or PROTOCOL_VERSION
            await self._request("notifications/initialized", notification=True)
            self._initialized = True

    async def _rpc(self, method: str, params: dict | None = None) -> dict:
        await self._initialize()
        try:
            return await self._request(method, params)
        except MCPHttpError as e:
            if e.status_code not in (400, 404):
                raise
            # 会话过期/服务端重启：重新握手再试一次
            log.warning("MCP %s session expired (HTTP %s), reinitializing", self.id, e.status_code)
            async with self._init_lock:
                self._initialized = False
                self.session_id = None
                self.protocol_version = None
            await self._initialize()
            return await self._request(method, params)

    async def list_tools(self) -> list[dict]:
        if self.tools is None:
            tools = []
            cursor = None
            while True:
                data = await self._rpc("tools/list", {"cursor": cursor} if cursor else {})
                batch = data.get("tools") or []
                for tool in batch:
                    tool["_mcp_service"] = self.id
                tools.extend(batch)
                cursor = data.get("nextCursor")
                if not cursor:
                    break
            self.tools = tools
        return self.tools

    async def call_tool(self, name: str, arguments: dict) -> dict:
        return await self._rpc("tools/call", {"name": name, "arguments": arguments})


class MCPManager:
    def __init__(self):
        self.clients = {
            cfg.get("id") or cfg.get("name") or "mcp": MCPClient(cfg)
            for cfg in get_mcp_services()
            if cfg.get("enabled", True)
        }

    async def all_tools(self) -> list[dict]:
        out = []
        for client in self.clients.values():
            try:
                out.extend(await client.list_tools())
            except Exception as e:
                log.warning("mcp list_tools failed: %s: %s", client.id, e)
        return out

    async def call(self, service_id: str, name: str, arguments: dict) -> dict:
        client = self.clients.get(service_id)
        if not client:
            raise ValueError(f"unknown mcp service: {service_id}")
        return await client.call_tool(name, arguments)


_manager = None


def get_mcp_manager() -> MCPManager:
    global _manager
    if _manager is None:
        _manager = MCPManager()
    return _manager
