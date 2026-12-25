import csv
import io
import json
import os
import re
from dataclasses import dataclass, field


@dataclass
class ParsedDocument:
    title: str
    source_type: str
    records: list[dict] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)


def _record_from_object(item: dict) -> dict:
    if "text" in item:
        text = str(item["text"])
    elif "content" in item:
        text = str(item["content"])
    elif "question" in item and "answer" in item:
        text = f"问题：{item['question']}\n答案：{item['answer']}"
    else:
        text = "\n".join(f"{k}: {v}" for k, v in item.items() if v is not None)
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    return {"text": text.strip(), "metadata": metadata}


def parse_json(content: str) -> tuple[list[dict], list[dict]]:
    data = json.loads(content)
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError("JSON must be an object or list of objects")

    records = []
    rows = []
    for item in data:
        if not isinstance(item, dict):
            item = {"content": str(item)}
        records.append(_record_from_object(item))
        rows.append(item)
    return records, rows


def parse_csv(content: str) -> tuple[list[dict], list[str], list[dict]]:
    reader = csv.DictReader(io.StringIO(content))
    columns = reader.fieldnames or []
    rows = [dict(row) for row in reader]
    records = []
    for row in rows:
        text = "\n".join(f"{key}: {value}" for key, value in row.items() if value not in (None, ""))
        records.append({"text": text.strip(), "metadata": {"row": row}})
    return records, columns, rows


def parse_xlsx(file_bytes: bytes) -> tuple[list[dict], list[str], list[dict]]:
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise RuntimeError("openpyxl is required for xlsx")

    workbook = load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
    sheet = workbook.worksheets[0]
    values = list(sheet.iter_rows(values_only=True))
    if not values:
        return [], [], []

    columns = [str(v) if v is not None else f"col_{i}" for i, v in enumerate(values[0])]
    rows = []
    for row in values[1:]:
        item = {}
        for i, col in enumerate(columns):
            item[col] = row[i] if i < len(row) else None
        rows.append(item)

    records = []
    for row in rows:
        text = "\n".join(f"{key}: {value}" for key, value in row.items() if value not in (None, ""))
        records.append({"text": text.strip(), "metadata": {"row": row}})
    return records, columns, rows


def parse_document(filename: str, content: str | None = None,
                   file_bytes: bytes | None = None) -> ParsedDocument:
    filename = filename or "document.txt"
    ext = os.path.splitext(filename)[1].lower().lstrip(".")
    title = os.path.basename(filename)

    if ext == "json":
        records, rows = parse_json(content or "")
        return ParsedDocument(title, "json", records=records, rows=rows)

    if ext == "csv":
        records, columns, rows = parse_csv(content or "")
        return ParsedDocument(title, "csv", records=records, columns=columns, rows=rows)

    if ext in ("xlsx", "xlsm"):
        if not file_bytes:
            raise ValueError("xlsx requires file upload")
        records, columns, rows = parse_xlsx(file_bytes)
        return ParsedDocument(title, "xlsx", records=records, columns=columns, rows=rows)

    text = content or ""
    return ParsedDocument(
        title=title,
        source_type="text" if ext in ("txt", "") else ext,
        records=[{"text": text.strip(), "metadata": {}}],
    )


def decode_content(file_bytes: bytes) -> str:
    # 导出的中文 CSV 常见 GBK/GB18030，UTF-8 解不开就退到它
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return file_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return file_bytes.decode("utf-8", errors="replace")


# FAQ 导出的两套表头：中文带说明的 CSV 列、faq_export.json 的英文字段
FAQ_COLUMN_ALIASES = {
    "分类": "category",
    "问题": "question",
    "相似问题": "similar_questions",
    "反例问题": "negative_questions",
    "机器人回答": "answer",
    "答案": "answer",
    "是否全部回复": "reply_all",
    "是否停用": "disabled",
    "是否禁止被推荐": "no_recommend",
    "tag_name": "category",
    "standard_question": "question",
    "answers": "answer",
    "similar_questions": "similar_questions",
    "negative_questions": "negative_questions",
}


def _faq_key(key) -> str:
    # 去掉 "分类(必填)"、"相似问题(选填-多个用##分隔)" 这类说明
    return re.sub(r"[（(].*?[)）]", "", str(key or "").strip()).strip()


def _to_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value or "").strip().lower() in ("true", "1", "yes", "y", "t", "是")


def _split_multi(value) -> list[str]:
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else str(value).split("##")
    return [str(x).strip() for x in items if str(x).strip()]


def _answer_text(value) -> str:
    # 答案原样保留，多条答案用换行拼起来；不做格式转换，问答时直接返回
    if isinstance(value, (list, tuple)):
        parts = [_answer_text(x) for x in value]
    elif isinstance(value, dict):
        parts = [json.dumps(value, ensure_ascii=False)]
    else:
        parts = [str(value or "").strip()]
    return "\n".join(p for p in parts if p)


def parse_faq_rows(rows: list[dict]) -> list[dict] | None:
    """像 FAQ 导出就返回统一字段的行，否则返回 None（当普通文档处理）。"""
    if not rows or not isinstance(rows[0], dict):
        return None
    fields = {FAQ_COLUMN_ALIASES.get(_faq_key(k)) for k in rows[0].keys()}
    if "question" not in fields or "answer" not in fields:
        return None

    result = []
    for row in rows:
        item = {
            "category": "", "question": "", "answer": "",
            "similar_questions": [], "negative_questions": [],
            "reply_all": False, "disabled": False, "no_recommend": False,
        }
        has_reply_all = False
        multi_answers = False
        for key, value in row.items():
            field = FAQ_COLUMN_ALIASES.get(_faq_key(key))
            if not field:
                continue
            if field in ("similar_questions", "negative_questions"):
                item[field] = _split_multi(value)
            elif field in ("reply_all", "disabled", "no_recommend"):
                if field == "reply_all":
                    has_reply_all = True
                item[field] = _to_bool(value)
            elif field == "answer":
                multi_answers = isinstance(value, (list, tuple)) and len(value) > 1
                item[field] = _answer_text(value)
            else:
                item[field] = str(value or "").strip()
        # faq_export.json 没有「是否全部回复」列，有多条答案就按全部回复处理
        if not has_reply_all and multi_answers:
            item["reply_all"] = True
        if item["question"] and item["answer"]:
            result.append(item)
    return result or None
