import base64, os, time, requests

from app.security import create_token

BASE = os.getenv("WEKNORA_BASE", "http://127.0.0.1:8000") + "/api/v1"
TOKEN = create_token(
    os.getenv("WEKNORA_USER", "user-001"),
    os.getenv("WEKNORA_TENANT", "default"),
)
H = {"Authorization": f"Bearer {TOKEN}"}
CSV_PATH = os.getenv("FAQ_CSV", "C:/Users/VS-liyang/Downloads/all_20260923.csv")

kb_id = requests.post(f"{BASE}/knowledge-bases", headers=H, json={"name": "行泊车FAQ"}).json()["id"]
raw = open(CSV_PATH, "rb").read()
r = requests.post(f"{BASE}/knowledge-bases/{kb_id}/documents", headers=H, timeout=600,
                  json={"filename": "all_20260923.csv", "content_base64": base64.b64encode(raw).decode()})
print(r.status_code, r.text[:500])   # faq_count=1380, faq_ids=[...]
r = requests.post(f"{BASE}/rag/chat", headers=H,
                  json={"query": "460米后，红绿灯直行。还有 DW 报警，无声音。", "session_id": f"faq-{int(time.time())}", "knowledge_base_ids": [kb_id]})
print(r.status_code, r.text[:800])   # source="faq_exact", model_id=null, answer 是原始 JSON 字符串答案
