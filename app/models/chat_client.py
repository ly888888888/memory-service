import os

from openai import AsyncOpenAI

from app.config import get_model_config


_clients = {}


def get_chat_client(model_id: str | None = None):
    model_id, cfg = get_model_config("chat", model_id)
    if model_id not in _clients:
        api_key = os.getenv(cfg["api_key_env"], "")
        if not api_key:
            raise ValueError(f"missing API key in env: {cfg['api_key_env']}")
        _clients[model_id] = AsyncOpenAI(
            api_key=api_key,
            base_url=cfg.get("base_url"),
            timeout=120,
        )
    return model_id, _clients[model_id]


async def chat_complete(messages: list[dict], model_id: str | None = None,
                        temperature: float = 0.3, max_tokens: int | None = None,
                        tools: list[dict] | None = None, response_format: dict | None = None):
    model_id, client = get_chat_client(model_id)
    kwargs = {
        "model": model_id,
        "messages": messages,
        "temperature": temperature,
    }
    if max_tokens:
        kwargs["max_tokens"] = max_tokens
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"
    if response_format:
        kwargs["response_format"] = response_format

    resp = await client.chat.completions.create(**kwargs)
    return model_id, resp
