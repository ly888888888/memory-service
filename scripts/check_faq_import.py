"""验证 FAQ CSV/JSON 导出示例能被正确解析。

用法:
    python scripts/check_faq_import.py <faq.csv> <faq_export.json>
不连数据库，只检查解析与字段映射。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.rag.parsers import decode_content, parse_document, parse_faq_rows  # noqa: E402


def main(csv_path: str, json_path: str):
    # CSV：GBK 编码 + 中文带说明的表头
    raw = open(csv_path, "rb").read()
    text = decode_content(raw)
    parsed = parse_document(os.path.basename(csv_path), text, raw)
    rows = parse_faq_rows(parsed.rows)
    assert rows and len(rows) == 1380, f"CSV rows: {len(rows or [])}"

    first = rows[0]
    assert first["category"] == "行泊车"
    assert first["reply_all"] is True
    assert first["disabled"] is False
    assert first["no_recommend"] is False
    assert '"功能标签":"行车"' in first["answer"] and "漏触发" in first["answer"]
    assert sum(1 for r in rows if r["reply_all"]) == 1380

    split_rows = [r for r in rows if len(r["negative_questions"]) > 1]
    assert len(split_rows) == 3, f"## split rows: {len(split_rows)}"
    assert split_rows[0]["negative_questions"] == [
        "播报车道紧急保持中。", "定速定速巡航会随限速牌跳动。"
    ], split_rows[0]["negative_questions"]
    assert sum(1 for r in rows if r["negative_questions"]) == 138
    print("CSV OK:", len(rows), "rows,", len(split_rows), "with ## split")

    # JSON 导出：英文字段 + answers 数组
    raw2 = open(json_path, "rb").read()
    parsed2 = parse_document(os.path.basename(json_path), decode_content(raw2), raw2)
    rows2 = parse_faq_rows(parsed2.rows)
    assert rows2 and len(rows2) == 339, f"JSON rows: {len(rows2 or [])}"
    assert rows2[0]["category"] == "行泊车"
    assert '"功能标签":"行车"' in rows2[0]["answer"]
    assert sum(1 for r in rows2 if r["negative_questions"]) == 31
    assert sum(1 for r in rows2 if "\n" in r["answer"]) == 91
    # JSON 导出没有 reply_all 列，多条 answers 的 91 条应自动按全部回复处理
    assert sum(1 for r in rows2 if r["reply_all"]) == 91
    assert all("\n" in r["answer"] for r in rows2 if r["reply_all"])
    print("JSON OK:", len(rows2), "rows,", 91, "reply_all from multi answers")

    # 普通文档不能被误判成 FAQ
    demo = [{"title": "差旅", "content": "员工出差住宿费上限为每晚500元"}]
    parsed3 = parse_document("demo.json", json.dumps(demo, ensure_ascii=False), None)
    assert parse_faq_rows(parsed3.rows) is None
    print("normal doc NOT detected as FAQ: OK")

    # no_recommend 不加成
    from app.rag.rerank import _source_weight
    chunk = {"source_type": "faq", "metadata": {"faq_score_boost": 1.15, "no_recommend": True}}
    assert _source_weight(chunk) == 1.0
    chunk["metadata"]["no_recommend"] = False
    assert _source_weight(chunk) == 1.15
    print("no_recommend weight: OK")

    print("ALL FAQ IMPORT CHECKS PASSED")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
