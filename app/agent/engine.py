import json
import time
import uuid

from app.agent.tools import ToolRegistry
from app.config import settings
from app.db import get_mysql_pool
from app.session import ShortTermMemory
from app.models.chat_client import chat_complete
from app.observability import log
from app.rag.chat import strip_think


SYSTEM_PROMPT = """你是企业知识库 Agent。可以使用工具检索知识、查询数据、联网搜索。
请简洁但完整地回答问题。如果需要事实依据，先调用工具。

使用 query_knowledge_graph 时，返回的关系边带 from、to、relation、weight 四个字段：
relation 表示关系类型，只能是 包含/属于/组成/用于/位于/区别于/相关。
- 问「X 包含哪些东西」「由什么组成」「属于什么」「用于什么」「位于哪里」时，
  按问题语义传对应的 relation（如「包含」「用于」），并只依据相同 relation 的边作答。
- 问「X 和 Y 有什么区别」时传「区别于」，并把这类边当作对比说明，不要当成组成或用途。
- 「区别于」的边绝不能用来回答「包含/组成」类问题；不同 relation 的边不能混用作答。
回答时请逐条写明「A --关系--> B」，让关系类型在答案里清晰可辨。"""


def _tool_call(tc) -> dict:
    return {
        "id": tc.id,
        "type": "function",
        "function": {
            "name": tc.function.name,
            "arguments": tc.function.arguments,
        },
    }


def _json_dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _compact(messages: list[dict]) -> list[dict]:
    if len(messages) <= 24:
        return messages
    # system 固定保留；tool 消息必须紧跟在带 tool_calls 的 assistant 后面，
    # 所以截断边缘不能从一条孤儿 tool 消息开始。
    tail = messages[1:][-23:]
    while tail and tail[0].get("role") == "tool":
        tail.pop(0)
    return [messages[0]] + tail


def _format_references(chunks: list[dict]) -> list[dict]:
    out = []
    seen = set()
    for chunk in chunks:
        chunk_id = chunk.get("id")
        if not chunk_id or chunk_id in seen:
            continue
        seen.add(chunk_id)
        out.append({
            "chunk_id": chunk_id,
            "document_id": chunk.get("document_id"),
            "knowledge_base_id": chunk.get("kb_id"),
            "title": chunk.get("title") or chunk.get("document_id"),
            "score": chunk.get("score", 0),
            "content": chunk.get("content", "")[:1000],
        })
    return out[:20]


async def _save_run(tenant_id, user_id, session_id, question, answer, steps, references, model_id):
    run_id = str(uuid.uuid4())
    now = time.time()
    pool = get_mysql_pool()
    try:
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """INSERT INTO agent_runs
                       (id, tenant_id, user_id, session_id, question, answer, steps_json,
                        references_json, model_id, created_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (run_id, tenant_id, user_id, session_id, question, answer,
                     _json_dump(steps), _json_dump(references), model_id, now),
                )
    except Exception as e:
        log.warning("save agent run failed: %s", e)


async def agent_chat(tenant_id: str, user_id: str, session_id: str, question: str,
                     kb_ids: list[str] | None = None,
                     document_ids: list[str] | None = None,
                     chat_model_id: str | None = None,
                     embedding_model_id: str | None = None,
                     enable_web: bool = False,
                     enable_mcp: bool = True,
                     max_iterations: int | None = None) -> dict:
    max_iterations = max_iterations or settings.max_iterations
    short = ShortTermMemory(tenant_id, user_id, session_id)
    history = await short.get_context()

    registry = ToolRegistry(
        tenant_id,
        user_id,
        kb_ids,
        document_ids,
        enable_web=enable_web,
        enable_mcp=enable_mcp,
        embedding_model_id=embedding_model_id,
    )
    tools = await registry.definitions()

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.extend(history[-10:])
    messages.append({"role": "user", "content": question})

    steps = []
    references = []
    model_id = chat_model_id or settings.default_chat_model
    answer = ""

    for iteration in range(1, max_iterations + 1):
        actual_model, resp = await chat_complete(
            messages, model_id=model_id, temperature=0.2, tools=tools
        )
        model_id = actual_model
        message = resp.choices[0].message
        tool_calls = message.tool_calls or []

        if not tool_calls:
            answer = strip_think(message.content or "")
            break

        messages.append({
            "role": "assistant",
            "content": message.content or "",
            "tool_calls": [_tool_call(tc) for tc in tool_calls],
        })

        for tc in tool_calls:
            name = tc.function.name
            try:
                args = json.loads(tc.function.arguments or "{}")
            except Exception:
                args = {}
            started = time.time()
            try:
                result = await registry.execute(name, args)
                error = None
            except Exception as e:
                result = {"error": str(e)}
                error = str(e)
            step = {
                "iteration": iteration,
                "tool_name": name,
                "arguments": args,
                "duration_ms": int((time.time() - started) * 1000),
            }
            if error:
                step["error"] = error
            else:
                step["result_summary"] = _json_dump(result)[:500]
            steps.append(step)

            if name == "knowledge_search":
                references.extend(result.get("chunks", []))

            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": _json_dump(result),
            })

        messages = _compact(messages)
    else:
        actual_model, resp = await chat_complete(
            messages, model_id=model_id, temperature=0.2
        )
        model_id = actual_model
        answer = strip_think(resp.choices[0].message.content or "")

    await short.add_message("user", question)
    await short.add_message("assistant", answer)
    await _save_run(tenant_id, user_id, session_id, question, answer, steps, references, model_id)

    return {
        "answer": answer,
        "session_id": session_id,
        "steps": steps,
        "references": _format_references(references),
        "model_id": model_id,
    }
