import re


def split_tokens(query: str) -> list[str]:
    """中文按 2-gram 切，英文/数字按词切，去重保序。"""
    tokens = []
    for part in re.findall(r"[\w\u4e00-\u9fff]+", query or ""):
        if re.fullmatch(r"[\u4e00-\u9fff]+", part):
            if len(part) == 1:
                tokens.append(part)
            else:
                tokens.extend(part[i:i + 2] for i in range(len(part) - 1))
        elif len(part) > 1:
            tokens.append(part)
    seen = set()
    out = []
    for token in tokens:
        if token not in seen:
            seen.add(token)
            out.append(token)
    return out


print(split_tokens('APA自动泊车怎么用？Python 3.12'))
print(split_tokens('自动泊车怎么用'))
print(split_tokens('Python'))