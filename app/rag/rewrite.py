import re

from app.models.chat_client import chat_complete


REWRITE_SYSTEM = """你是查询改写器。根据对话历史，把用户当前问题改写成独立、明确、可检索的中文问题。
只输出改写后的问题，不要解释。若当前问题已经完整，原样输出。"""


def strip_think(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()


async def rewrite_query(query: str, history: list[dict] | None = None) -> str:
    history = history or []
    if not history:
        return query
    recent = history[-10:]
    messages = [{"role": "system", "content": REWRITE_SYSTEM}]
    for item in recent:
        messages.append({
            "role": item.get("role", "user"),
            "content": strip_think(item.get("content", ""))[:1000],
        })
    messages.append({"role": "user", "content": query})

    try:
        _, resp = await chat_complete(messages, temperature=0.3, max_tokens=50)
        result = strip_think(resp.choices[0].message.content or "")
        return result or query
    except Exception:
        return query
