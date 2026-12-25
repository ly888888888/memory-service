from app.config import settings


def _clean(text: str) -> str:
    return (text or "").strip()


def merge_chunks(chunks: list[dict], max_chars: int | None = None) -> list[dict]:
    if not chunks:
        return []
    max_chars = max_chars or settings.max_context_chars

    groups = {}
    for chunk in chunks:
        key = chunk.get("document_id") or chunk.get("id")
        groups.setdefault(key, []).append(chunk)

    merged = []
    for items in groups.values():
        items.sort(key=lambda x: (x.get("chunk_index", 0), x.get("start_at", 0)))
        faq_items = [x for x in items if x.get("source_type") == "faq"]
        if faq_items:
            merged.extend(faq_items)
            continue

        buffer = []
        length = 0
        for item in items:
            content = _clean(item.get("content"))
            if not content:
                continue
            if length + len(content) > max_chars and buffer:
                merged.append(_join_group(buffer))
                buffer = []
                length = 0
            buffer.append(item)
            length += len(content)
        if buffer:
            merged.append(_join_group(buffer))

    merged.sort(key=lambda x: x.get("final_score", x.get("score", 0)), reverse=True)
    return merged


def _join_group(items: list[dict]) -> dict:
    first = dict(items[0])
    parts = []
    for item in items:
        content = _clean(item.get("content"))
        if content and (not parts or content != parts[-1]):
            parts.append(content)
    first["content"] = "\n".join(parts)
    first["chunk_ids"] = [item.get("id") for item in items]
    first["final_score"] = max(item.get("final_score", item.get("score", 0)) for item in items)
    return first
