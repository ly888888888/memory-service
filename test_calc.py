import asyncio
from app.mcp.client import get_mcp_manager

async def main():
    m = get_mcp_manager()
    print("services:", list(m.clients.keys()))

    tools = await m.all_tools()
    calc_tools = [t for t in tools if t["_mcp_service"] == "calc"]
    print("calc tools:", [t["name"] for t in calc_tools])

    if not calc_tools:
        print("!! 没拿到 calc 工具，检查日志里是否有 mcp list_tools failed")
        return

    r = await m.call("calc", "calc", {"expression": "(3+4)*2"})
    print("(3+4)*2 =", r["content"][0]["text"])

    r2 = await m.call("calc", "calc_divide", {"a": 22, "b": 7})
    print("22/7 =", r2["content"][0]["text"])

asyncio.run(main())