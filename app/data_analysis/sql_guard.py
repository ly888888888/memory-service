import re


FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|replace|grant|revoke|set|call|execute)\b",
    re.I,
)

# FROM / JOIN 后面只允许出现 {table} 占位符，真实表名由调用方替换
TABLE_REF = re.compile(r"\b(?:from|join)\s+([^\s,();]+)", re.I)


def guard_sql(sql: str, limit: int = 200) -> str:
    sql = (sql or "").strip().rstrip(";").strip()
    if not sql:
        raise ValueError("empty SQL")
    if ";" in sql:
        raise ValueError("only one SQL statement is allowed")
    if re.search(r"(--|#|/\*|\*/|`)", sql):
        raise ValueError("comments and quoted identifiers are not allowed")
    if FORBIDDEN.search(sql):
        raise ValueError("only read-only SQL is allowed")

    first = sql.split(None, 1)[0].lower()
    if first != "select":
        raise ValueError("only SELECT is allowed")

    for ref in TABLE_REF.findall(sql):
        if ref.lower() != "{table}":
            raise ValueError("only the current dataset table can be queried")

    if re.search(r"\blimit\s+\d+\s*,", sql, re.I):
        raise ValueError("LIMIT offset,count is not allowed")
    m = re.search(r"\blimit\s+(\d+)\b", sql, re.I)
    if not m:
        sql = f"{sql} LIMIT {limit}"
    elif int(m.group(1)) > limit:
        # 用户自带 LIMIT 不能绕过上限，也不许借它拉回超量数据
        sql = sql[:m.start()] + f"LIMIT {limit}" + sql[m.end():]
    return sql
