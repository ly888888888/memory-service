from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.responses import Response
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
from app.config import settings
from app.db import init_mysql, init_qdrant, close_mysql, close_qdrant
from app.observability import setup_logging, log
from app.redis_client import close_redis
from app.api.routes import router

@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging(settings.log_level)
    log.info("starting weknora")
    await init_mysql()
    await init_qdrant()
    yield
    await close_qdrant()
    await close_mysql()
    await close_redis()
    log.info("stopped")

app = FastAPI(title="WeKnora Service", lifespan=lifespan)
app.include_router(router)

@app.get("/healthz")
async def healthz():
    return {"ok": True}

@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)