import re


def _sliding_windows(text: str, size: int, overlap: int, offset: int = 0):
    step = max(1, size - overlap)
    for start in range(0, len(text), step):
        end = min(start + size, len(text))
        part = text[start:end].strip()
        if part:
            yield {
                "content": part,
                "start_at": offset + start,
                "end_at": offset + end,
            }
        if end == len(text):
            break


def chunk_text(text: str, size: int = 800, overlap: int = 100, offset: int = 0) -> list[dict]:
    text = (text or "").strip()
    if not text:
        return []

    chunks = []
    cursor = 0
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if not paragraph:
            cursor += 1
            continue
        if len(paragraph) > size:
            chunks.extend(_sliding_windows(paragraph, size, overlap, offset + cursor))
        else:
            chunks.append({
                "content": paragraph,
                "start_at": offset + cursor,
                "end_at": offset + cursor + len(paragraph),
            })
        cursor += len(paragraph) + 2
    return chunks


def chunk_records(records: list[dict], size: int = 800,
                  overlap: int = 100) -> list[dict]:
    chunks = []
    offset = 0
    for record_index, record in enumerate(records):
        text = (record.get("text") or "").strip()
        if not text:
            continue
        metadata = dict(record.get("metadata") or {})
        metadata["record_index"] = record_index
        for item in chunk_text(text, size, overlap, offset):
            item["metadata"] = metadata
            chunks.append(item)
        offset += len(text) + 2

    for index, chunk in enumerate(chunks):
        chunk["chunk_index"] = index
    return chunks
