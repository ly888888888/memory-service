import json, time
from app.redis_client import get_redis

class ShortTermMemory:
    def __init__(self, tenant_id: str, user_id: str, session_id: str, max_messages: int = 20,
                 expire_seconds: int = 7 * 86400):
        self.r = get_redis()
        self.tenant_id = tenant_id
        self.user_id = user_id
        self.session_id = session_id
        self.max_messages = max_messages
        self.expire_seconds = expire_seconds
        self.history_key = f"weknora:session:{tenant_id}:{user_id}:{session_id}:history"
        self.temp_key = f"weknora:session:{tenant_id}:{user_id}:{session_id}:temp"

    async def add_message(self, role: str, content: str):
        msg = {"role": role, "content": content, "timestamp": time.time()}
        await self.r.rpush(self.history_key, json.dumps(msg, ensure_ascii=False))
        await self.r.ltrim(self.history_key, -self.max_messages, -1)
        await self.r.expire(self.history_key, self.expire_seconds)

    async def get_context(self) -> list[dict]:
        items = await self.r.lrange(self.history_key, 0, -1)
        out = []
        for x in items:
            d = json.loads(x)
            out.append({"role": d["role"], "content": d["content"]})
        return out

    async def store_temp(self, key: str, value):
        await self.r.hset(self.temp_key, key, json.dumps(value, ensure_ascii=False))
        await self.r.expire(self.temp_key, self.expire_seconds)

    async def get_temp(self, key: str, default=None):
        v = await self.r.hget(self.temp_key, key)
        return json.loads(v) if v is not None else default
