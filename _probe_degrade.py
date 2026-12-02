"""降级验证：故意弄坏一个 server，看另外两个是否照常工作。

为什么必须单独测：
    降级只在失败时执行。正常跑一百次也看不到它，
    所以 `errors` 字典可能是坏的而你以为它对。
"""
import asyncio

from mcp_hub import MCPHub,default_specs

async def main():
    specs = default_specs()

    for s in specs:
        if s["name"] == "fetch":
            s["command"] = "no_such_command"

    async with MCPHub(specs) as hub:
        print("连上的  :",list(hub.conns))
        print("失败的  :",list[hub.errors])
        print("错误详情:",hub.errors.get("fetch","(空)"))
        print("工具数  :",len(hub.tool_names()))

if __name__ == "__main__":
    asyncio.run(main())