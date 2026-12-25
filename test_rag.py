import json
import os
import time

import requests

from app.security import create_token


BASE = os.getenv("WEKNORA_BASE", "http://127.0.0.1:8000")
# 每次运行现场签发 token，避免环境里的旧 token 过期报 401
TOKEN = create_token(
    os.getenv("WEKNORA_USER", "user-001"),
    os.getenv("WEKNORA_TENANT", "default"),
)
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
}


def post(path, payload):
    resp = requests.post(f"{BASE}/api/v1{path}", headers=HEADERS, json=payload, timeout=180)
    print("POST", path, resp.status_code)
    print(resp.text[:2000])
    resp.raise_for_status()
    return resp.json()


def get(path):
    resp = requests.get(f"{BASE}/api/v1{path}", headers=HEADERS, timeout=60)
    print("GET", path, resp.status_code)
    print(resp.text[:2000])
    resp.raise_for_status()
    return resp.json()


def wait_task(task_id):
    for _ in range(30):
        task = get(f"/tasks/{task_id}")
        if task["status"] in ("done", "failed"):
            return task
        time.sleep(1)
    raise RuntimeError("task timeout")


def main():
    print(get("/models"))

    kb = post("/knowledge-bases", {
        "name": "test-kb",
        "description": "RAG migration test",
    })
    kb_id = kb["id"]

    ingested = post(f"/knowledge-bases/{kb_id}/documents", {
        "filename": "demo.json",
        "content": json.dumps([
            {
                "title": "报销制度",
                "content": "员工出差住宿费上限为每晚500元，交通费需提供发票。",
                "tags": ["财务", "报销"],
            },
            {
                "title": "请假制度",
                "content": "年假需提前3天申请，病假需提供医院证明。",
                "tags": ["人事", "请假"],
            },
        ], ensure_ascii=False),
    })
    for task_id in ingested["task_ids"]:
        wait_task(task_id)

    print(post("/search", {
        "query": "住宿费上限是多少",
        "knowledge_base_ids": [kb_id],
    }))

    print(post("/rag/chat", {
        "query": "住宿费上限是多少？",
        "session_id": "rag-test-1",
        "knowledge_base_ids": [kb_id],
    }))

    print(post("/agent/chat", {
        "query": "总结一下报销和请假制度",
        "session_id": "agent-test-1",
        "knowledge_base_ids": [kb_id],
        "enable_web": False,
        "enable_mcp": False,
    }))


if __name__ == "__main__":
    main()
