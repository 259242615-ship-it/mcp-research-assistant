from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path

from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent

SERVER_SCRIPT = os.getenv("MCP_SERVER_SCRIPT",str(ROOT/"mcp_server.py"))

CALL_TIMEOUT = 30.0


class MCPClient:

    def __init__(self) -> None:

        self._stack: AsyncExitStack|None = None
        self.session: ClientSession|None = None
        self.tools: list = []
        self.server_info: str = ""

    async def open(
        self,
        command:str|None = None,
        args:list[str]|None = None,
        *,
        env:dict[str,str]|None = None,
            cwd:str|None = None
    ) -> None:

        if self.session is not None:
            raise RuntimeError("已经连接过了,先 await close()再重连")

        server_env = dict(os.environ)
        server_env["PYTHONUTF8"] = "1"
        server_env["PYTHONIOENCODING"] = "utf-8"
        if env:
            server_env.update(env)

        params = StdioServerParameters(
            command=command or sys.executable,
            args=args if args is not None else [SERVER_SCRIPT],
            env=server_env,
            cwd=cwd or str(ROOT),
        )

        self._stack = AsyncExitStack()

        read,write = await self._stack.enter_async_context(stdio_client(params))

        self.session = await self._stack.enter_async_context(
            ClientSession(read,write,read_timeout_seconds=CALL_TIMEOUT)
        )


        init = await self.session.initialize()
        info = getattr(init,"server_info",None)
        name = getattr(info,"name","?") or "?"
        ver = (getattr(info,"version","") or "").strip()
        self.server_info = f"{name} v{ver}" if ver else name

    async def close(self) -> None:

        if self._stack is not None:
            await self._stack.aclose()
        self._stack = None
        self.session = None
        self.tools = []

    async def __aenter__(self) ->"MCPClient":
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.close()


    async def list_tools(self) -> list:

        if self.session is None:
            raise RuntimeError("还没有连接:先 await client.open(...)")

        result = await self.session.list_tools()
        self.tools = list(getattr(result,"tools",[]) or [])
        return self.tools

    def openai_tools(self) -> list[dict]:

        out: list[dict] = []
        for t in self.tools:
            schema = getattr(t,"input_schema",None) or {}

            if not isinstance(schema,dict) or schema.get("type") != "object":
                schema = {"type":"object","properties":{},"required":[]}
            schema = json.loads(json.dumps(schema))
            schema.setdefault("properties",{})
            schema.setdefault("required",[])
            out.append(
                {
                    "type":"function",
                    "function":{
                        "name":t.name,
                        "description":getattr(t,"description","") or "",
                        "parameters":schema,
                    },
                }
            )
        return out


    async def call(self,name:str,arguments:str|dict|None = None) -> str:

        if self.session is None:
            raise RuntimeError("还没连接:先 await client.open(...)")

        args = self._normalize_arguments(arguments)
        if args is None:
            return f"错误:工具{name}的参数不是合法的JSON对象:{arguments!r}"

        try:
            result = await asyncio.wait_for(
                self.session.call_tool(name,args),timeout=CALL_TIMEOUT
            )
        except asyncio.TimeoutError:
            return f"错误:调用{name}超时({CALL_TIMEOUT}s),服务端可能卡住了"
        except Exception as e:
            return f"错误:调用{name}失败:{type(e).__name__}:{e}"

        text = self._text_of(result)
        if getattr(result,"is_error",False):
            return text if text.startswith("错误") else f"错误:{text}"
        return text




    @staticmethod
    def _normalize_arguments(arguments:str|dict|None) -> dict|None:

        if arguments is None:
            return {}
        if isinstance(arguments,dict):
            return arguments
        if isinstance(arguments,str):
            s = arguments.strip()
            if not s:
                return {}
            try:
                v = json.loads(s)
            except json.JSONDecodeError:
                return None
            return v if isinstance(v,dict) else None
        return None

    @staticmethod
    def _text_of(result) -> str:

        parts:list[str] = []
        for item in getattr(result,"content",None) or []:
            t = getattr(item,"text",None)
            if t:
                parts.append(t)
            else:
                parts.append(f"[{getattr(item,'type','unknown')}内容]")
        if not parts:
            sc = getattr(result,"structured_content",None)
            return json.dumps(sc,ensure_ascii=False) if sc else "(无返回内容)"
        return "\n".join(parts)


async def _selftest() -> int:

    fails = 0

    def check(no:int,name:str,ok:bool,detail:object="") -> None:

        nonlocal fails
        if not ok:
            fails += 1
        print(f"[{no}]{'PASS ' if ok else 'FAIL'}{name}|{detail}")

    c = MCPClient()
    try:
        await c.open()
        check(1,"连接服务端",bool(c.server_info),c.server_info)

        tools = await c.list_tools()
        names = [t.name for t in tools]
        schema_ok = all(isinstance(getattr(t,"input_schema",None),dict) for t in tools)
        check(2,"list_tools拿到3个工具",len(tools) == 3 and schema_ok,f"names={names}")

        ot = c.openai_tools()
        first_params = ot[0]["function"]["parameters"] if ot else {}
        check(3,"openai_tools翻译正确",len(ot) == len(tools) and all(item["type"] == "function" for item in ot)
              and first_params.get("type") == "object",
              f"{len(ot)}条,{ot[0]['function']['name']} required="
              f"{first_params.get('required') if ot else None}",)

        r = await c.call("search_docs",{"query":"BM25混合检索","k":2})
        check(4,"正常调用search_docs",bool(r) and not r.startswith("错误"),r.replace("\n","")[:90])

        r = await c.call("read_doc",{})
        check(5,"缺参数被服务器挡住",r.startswith("错误"),r.replace("\n","")[:90])

        r = await c.call("no_such_tool",{})
        check(6,"未知工具被挡住",r.startswith("错误"),r.replace("\n","")[:90])

        await c.close()
        raised = False
        try:
            await c.call("search_docs",{"query":"x"})
        except RuntimeError:
            raised = True
        check(7,"close后调用RuntimeError",raised,"状态机正确")


    finally:
        await c.close()

    print(f"\n结果:{'全部通过' if fails == 0 else f'{fails}项失败'}")
    return fails


if __name__ == "__main__":

    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

    print(f"服务器脚本:{SERVER_SCRIPT}")
    if not Path(SERVER_SCRIPT).exists():
        print(f"错误:找不到服务器脚本{SERVER_SCRIPT}")
        raise SystemExit(2)

    raise SystemExit(asyncio.run(_selftest()))











