import redis.asyncio as aioredis
from app.config import settings

_redis = None

def get_redis():
    global _redis
    if _redis is None:
        _redis = aioredis.Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            max_connections=settings.redis_max_connections,
            decode_responses=True,
        )
    return _redis

async def close_redis():
    global _redis
    if _redis:
        await _redis.aclose()
        _redis = None