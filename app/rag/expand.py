import re

from app.rag.hybrid import split_tokens


DEFAULT_STOPWORDS = {
    "的", "了", "和", "是", "在", "我", "你", "他", "她", "它", "吗", "呢", "啊", "请", "帮",
    "一下", "这个", "那个", "什么", "怎么", "如何", "the", "a", "an", "of", "to", "and", "is",
}


def expand_query(query: str, stopwords: set[str] | None = None) -> list[str]:
    stopwords = stopwords or DEFAULT_STOPWORDS
    text = (query or "").strip()
    if not text:
        return []

    variants = [text]
    quoted = re.findall(r"\"([^\"]+)\"|“([^”]+)”", text)
    for a, b in quoted:
        phrase = a or b
        if phrase and phrase not in variants:
            variants.append(phrase)

    tokens = [
        t for t in split_tokens(text)
        if t not in stopwords and len(t) > 1
    ]
    if tokens:
        joined = " ".join(tokens)
        if joined not in variants:
            variants.append(joined)
        for token in tokens[:5]:
            if token not in variants:
                variants.append(token)

    return variants[:6]
