import json, logging, sys
from prometheus_client import Counter, Gauge

class JsonFormatter(logging.Formatter):
    def format(self, record):
        p = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for k in ("trace_id", "user_id", "session_id", "task_id"):
            v = getattr(record, k, None)
            if v is not None:
                p[k] = v
        return json.dumps(p, ensure_ascii=False)

def setup_logging(level="INFO"):
    root = logging.getLogger()
    root.handlers = []
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(JsonFormatter())
    root.addHandler(h)
    root.setLevel(level)

log = logging.getLogger("weknora")

OUTBOX_PENDING = Gauge("outbox_pending_count", "pending outbox")
OUTBOX_RETRY = Counter("outbox_retry_total", "outbox retries", ["event_type"])
LLM_TOKENS = Counter("llm_tokens_total", "llm tokens", ["model", "kind"])
