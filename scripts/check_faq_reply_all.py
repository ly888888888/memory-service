"""验证「问题完全一致 -> FAQ 答案原样返回、绕过 LLM；不一致 -> 走 LLM」。

用法:
    python scripts/check_faq_reply_all.py
不连 MySQL / Redis / 模型服务，用假对象验证分支和 SQL 条件。
"""
import asyncio
import os
import sys
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.rag import chat, faq  # noqa: E402


class FakeCursor:
    def __init__(self):
        self.sql = ""
        self.params = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def execute(self, sql, params):
        self.sql, self.params = sql, params

    async def fetchone(self):
        return None


class FakeConn:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self, *args):
        return self._cursor

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


class FakePool:
    def __init__(self, cursor):
        self._cursor = cursor

    def acquire(self):
        return FakeConn(self._cursor)


class _Msg:
    content = "模型生成的答案"


class _Choice:
    message = _Msg()


class FakeResp:
    choices = [_Choice()]


def check_sql():
    cursor = FakeCursor()
    with patch("app.rag.faq.get_mysql_pool", return_value=FakePool(cursor)):
        asyncio.run(faq.exact_match_faq("t1", "u1", "  住宿费上限是多少  ", ["kb1", "kb2"], ["f1"]))
    sql, params = cursor.sql, cursor.params
    assert "tenant_id=%s AND user_id=%s AND BINARY question=%s" in sql
    assert "status='active'" in sql and "disabled=0" in sql and "reply_all=1" in sql
    assert "kb_id IN (%s,%s)" in sql and "id IN (%s)" in sql
    assert params == ["t1", "u1", "住宿费上限是多少", "kb1", "kb2", "f1"]
    assert sql.count("%s") == len(params)
    print("exact_match_faq SQL: OK")


async def check_chat():
    hit = {
        "id": "faq-1", "kb_id": "kb-1", "question": "住宿费上限是多少",
        "answer": "功能标签: 行车；一级标签: L0/L1类\n功能标签: 泊车；一级标签: L0/L1类",
    }
    with patch("app.rag.chat.exact_match_faq", new=AsyncMock(return_value=hit)), \
         patch("app.rag.chat.chat_complete", new=AsyncMock(return_value=("m1", FakeResp()))) as llm, \
         patch("app.rag.chat.ShortTermMemory") as stm:
        stm.return_value.get_context = AsyncMock(return_value=[])
        stm.return_value.add_message = AsyncMock()
        out = await chat.rag_chat("t1", "u1", "s1", "住宿费上限是多少", ["kb-1"])
    assert out["answer"] == hit["answer"]
    assert out["model_id"] is None and out["source"] == "faq_exact"
    assert out["references"][0]["knowledge_base_id"] == "kb-1"
    assert not llm.called, "完全一致时不能调用 LLM"
    print("exact hit bypass LLM: OK")

    chunk = {"id": "c1", "content": "员工出差住宿费上限为每晚500元", "title": "差旅制度"}
    with patch("app.rag.chat.exact_match_faq", new=AsyncMock(return_value=None)), \
         patch("app.rag.chat.search_context", new=AsyncMock(return_value=[chunk])), \
         patch("app.rag.chat.merge.merge_chunks", return_value=[chunk]), \
         patch("app.rag.chat.chat_complete", new=AsyncMock(return_value=("m1", FakeResp()))) as llm, \
         patch("app.rag.chat.ShortTermMemory") as stm:
        stm.return_value.get_context = AsyncMock(return_value=[])
        stm.return_value.add_message = AsyncMock()
        out = await chat.rag_chat("t1", "u1", "s1", "住宿费上限是多少？", ["kb-1"])
    assert llm.called, "问题不一致时必须走 LLM"
    assert out["answer"] == "模型生成的答案"
    print("non-exact goes LLM path: OK")

    # 检索不到资料时也要走 LLM，不再直接返回固定文案
    with patch("app.rag.chat.exact_match_faq", new=AsyncMock(return_value=None)), \
         patch("app.rag.chat.search_context", new=AsyncMock(return_value=[])), \
         patch("app.rag.chat.merge.merge_chunks", return_value=[]), \
         patch("app.rag.chat.chat_complete", new=AsyncMock(return_value=("m1", FakeResp()))) as llm, \
         patch("app.rag.chat.ShortTermMemory") as stm:
        stm.return_value.get_context = AsyncMock(return_value=[])
        stm.return_value.add_message = AsyncMock()
        out = await chat.rag_chat("t1", "u1", "s1", "随便问点别的", ["kb-1"])
    assert llm.called, "检索为空时也必须走 LLM"
    assert out["answer"] == "模型生成的答案"
    print("empty context still goes LLM: OK")


if __name__ == "__main__":
    check_sql()
    asyncio.run(check_chat())
    print("ALL FAQ REPLY_ALL CHECKS PASSED")
