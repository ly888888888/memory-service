import json
import re
import time
import uuid

from asyncmy.cursors import DictCursor

from app.db import get_mysql_pool
from app.models.chat_client import chat_complete


RELATION_ENUM = ("包含", "属于", "组成", "用于", "位于", "区别于", "相关")
POSITIVE_RELATIONS = {"包含", "属于", "组成", "用于", "位于", "相关"}

GRAPH_SYSTEM = """从文本中抽取命名实体及实体之间的关系，返回严格 JSON：
{"entities":[{"name":"实体名","type":"person|org|location|product|concept|other"}],
 "relations":[{"from":"实体A","to":"实体B","relation":"关系类型"}]}
实体只抽取明确出现的名称，关系只抽取文本中明确写出的关系，不要臆测。
relation 只能从 ["包含","属于","组成","用于","位于","区别于","相关"] 中选一个：
组成/构成用「包含」，归属用「属于」，功能用途用「用于」，位置用「位于」，
对比/不是用「区别于」，其余关联用「相关」。
关系里的 from / to 必须是 entities 里出现过的实体名。最多 10 个实体、10 条关系。"""


def _normalize_relation(label: str) -> str:
    """把 LLM 偶尔写出的同义关系归一到枚举，避免同一语义存成多行。"""
    label = (label or "").strip()
    if label in RELATION_ENUM:
        return label
    if any(k in label for k in ("区别", "不同", "不是", "对比", "相对")):
        return "区别于"
    if any(k in label for k in ("包含", "包括", "含有", "组成", "构成", "涵盖")):
        return "包含"
    if any(k in label for k in ("属于", "归属", "一种")):
        return "属于"
    if any(k in label for k in ("用于", "用来", "作用")):
        return "用于"
    if any(k in label for k in ("位于", "处于", "在")):
        return "位于"
    return "相关"


def _parse_json(text: str) -> dict:
    text = (text or "").strip()
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text, re.S)
        return json.loads(m.group(0)) if m else {}


async def extract_graph_from_text(text: str) -> dict:
    """一次 LLM 调用同时拿到实体和关系，避免为关系再单独调一次模型。"""
    empty = {"entities": [], "relations": []}
    if not text or len(text) < 10:
        return empty
    try:
        _, resp = await chat_complete(
            [
                {"role": "system", "content": GRAPH_SYSTEM},
                {"role": "user", "content": text[:4000]},
            ],
            temperature=0.0,
            max_tokens=600,
            response_format={"type": "json_object"},
        )
        data = _parse_json(resp.choices[0].message.content or "")
        return {
            "entities": (data.get("entities") or [])[:10],
            "relations": (data.get("relations") or [])[:10],
        }
    except Exception:
        return empty


async def _save_relation(cur, tenant_id: str, user_id: str, kb_id: str,
                         from_entity: str, to_entity: str, relation: str, now: float):
    # 同一条关系反复出现时累加权重，不重复插行
    await cur.execute(
        """SELECT id, weight FROM entity_relations
           WHERE tenant_id=%s AND user_id=%s AND kb_id=%s
             AND from_entity=%s AND to_entity=%s AND relation=%s LIMIT 1""",
        (tenant_id, user_id, kb_id, from_entity, to_entity, relation),
    )
    row = await cur.fetchone()
    if row:
        await cur.execute(
            "UPDATE entity_relations SET weight=%s WHERE id=%s AND tenant_id=%s",
            (float(row["weight"] or 1.0) + 1.0, row["id"], tenant_id),
        )
        return
    await cur.execute(
        """INSERT INTO entity_relations
           (id, tenant_id, user_id, kb_id, from_entity, to_entity, relation, weight, created_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,1.0,%s)""",
        (str(uuid.uuid4()), tenant_id, user_id, kb_id,
         from_entity, to_entity, relation, now),
    )


async def index_document_entities(tenant_id: str, user_id: str, kb_id: str,
                                  document_id: str, chunks: list[dict]):
    now = time.time()
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            for chunk in chunks:
                graph = await extract_graph_from_text(chunk.get("content", ""))
                known = set()
                for entity in graph["entities"]:
                    name = str(entity.get("name") or "").strip()
                    if not name:
                        continue
                    known.add(name)
                    entity_type = str(entity.get("type") or "other")
                    await cur.execute(
                        "SELECT id FROM entities WHERE tenant_id=%s AND user_id=%s AND kb_id=%s AND name=%s LIMIT 1",
                        (tenant_id, user_id, kb_id, name),
                    )
                    row = await cur.fetchone()
                    if row:
                        entity_id = row["id"]
                    else:
                        entity_id = str(uuid.uuid4())
                        await cur.execute(
                            """INSERT INTO entities
                               (id, tenant_id, user_id, kb_id, name, entity_type, metadata, created_at)
                               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                            (entity_id, tenant_id, user_id, kb_id, name, entity_type,
                             json.dumps({}, ensure_ascii=False), now),
                        )
                    await cur.execute(
                        """INSERT IGNORE INTO chunk_entities
                           (chunk_id, entity_id, tenant_id, user_id, kb_id, created_at)
                           VALUES (%s,%s,%s,%s,%s,%s)""",
                        (chunk.get("id"), entity_id, tenant_id, user_id, kb_id, now),
                    )

                # 关系两端必须是本次真实抽出的实体，避免把 LLM 编造的名字写进图谱
                for rel in graph["relations"]:
                    src = str(rel.get("from") or "").strip()
                    dst = str(rel.get("to") or "").strip()
                    label = _normalize_relation(str(rel.get("relation") or ""))
                    if not src or not dst or not label or src == dst:
                        continue
                    if src not in known or dst not in known:
                        continue
                    await _save_relation(cur, tenant_id, user_id, kb_id, src, dst, label, now)


async def query_relations(query: str, tenant_id: str, user_id: str,
                          kb_ids: list[str] | None = None, limit: int = 20,
                          relation: str | None = None) -> list[dict]:
    """查出问题里命中实体所关联的关系边，可按 relation 类型筛选。"""
    sql = "SELECT name FROM entities WHERE tenant_id=%s AND user_id=%s AND LOCATE(name, %s) > 0"
    values = [tenant_id, user_id, query or ""]
    if kb_ids:
        sql += " AND kb_id IN ({})".format(",".join(["%s"] * len(kb_ids)))
        values.extend(kb_ids)
    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(sql, tuple(values))
            names = [row["name"] for row in await cur.fetchall()]
            if not names:
                return []
            ph = ",".join(["%s"] * len(names))
            sql = f"""
                SELECT from_entity, to_entity, relation, weight
                FROM entity_relations
                WHERE tenant_id=%s AND user_id=%s
                  AND (from_entity IN ({ph}) OR to_entity IN ({ph}))
            """
            rel_values = [tenant_id, user_id] + names + names
            if kb_ids:
                sql += " AND kb_id IN ({})".format(",".join(["%s"] * len(kb_ids)))
                rel_values.extend(kb_ids)
            if relation:
                sql += " AND relation=%s"
                rel_values.append(_normalize_relation(relation))
            sql += " ORDER BY weight DESC LIMIT %s"
            rel_values.append(limit)
            await cur.execute(sql, tuple(rel_values))
            rows = await cur.fetchall()
    return [
        {
            "from": row["from_entity"],
            "to": row["to_entity"],
            "relation": row["relation"],
            "weight": float(row["weight"] or 1.0),
        }
        for row in rows
    ]


def format_relations(relations: list[dict]) -> str:
    """把关系边渲染成带关系类型的结构化文本，供 LLM 直接按类型作答。"""
    return "\n".join(
        f"- {r['from']} --{r['relation']}--> {r['to']}（权重 {r['weight']}）"
        for r in relations
    )


async def entity_search(query: str, tenant_id: str, user_id: str, kb_ids: list[str] | None = None,
                        limit: int = 20, relation: str | None = None) -> list[dict]:
    # 用入库时抽取的实体名在本地匹配，避免每次问答都额外调用一次 LLM
    relations = await query_relations(query, tenant_id, user_id, kb_ids, limit, relation)
    if relations:
        # 只有正向关系（包含/属于/组成/用于/位于/相关）的另一端作为线索扩展召回；
        # 「区别于」是对比关系，不把另一端拉进搜索词
        for rel in relations:
            if rel["relation"] not in POSITIVE_RELATIONS:
                continue
            for name in (rel["from"], rel["to"]):
                if name not in query:
                    query += " " + name

    sql = """
        SELECT c.id, COUNT(*) AS entity_hits
        FROM chunk_entities ce
        JOIN entities e ON ce.entity_id = e.id
        JOIN chunks c ON ce.chunk_id = c.id
        WHERE ce.tenant_id=%s AND ce.user_id=%s AND c.status='active' AND LOCATE(e.name, %s) > 0
    """
    values = [tenant_id, user_id, query or ""]
    if kb_ids:
        sql += " AND ce.kb_id IN ({})".format(",".join(["%s"] * len(kb_ids)))
        values.extend(kb_ids)
    sql += " GROUP BY c.id ORDER BY entity_hits DESC LIMIT %s"
    values.append(limit)

    pool = get_mysql_pool()
    async with pool.acquire() as conn:
        async with conn.cursor(DictCursor) as cur:
            await cur.execute(sql, tuple(values))
            rows = await cur.fetchall()

    return [
        {
            "id": str(row["id"]),
            "entity_score": float(row.get("entity_hits") or 0),
            "source": "entity",
        }
        for row in rows
    ]
