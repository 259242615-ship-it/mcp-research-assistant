"""mcp_hub.py —— 把多个 MCP server 聚合成一个工具池

和 mcp_client.py 的区别:
    mcp_client : 一个连接、一个 session、一份工具表
    mcp_hub    : N 个连接、N 个 session、工具表带命名空间前缀后合并成一份

工具名规则:
    docs__search_docs        服务器名 __ 工具名
    用双下划线是因为 OpenAI 的 function name 只允许 ^[a-zA-Z0-9_-]{1,64}$，
    点号会被 400 拒掉。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass,field
from pathlib import Path

from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent

CALL_TIMEOUT = float(os.getenv("MCP_CALL_TIMEOUT","60"))

SEP = "__"

def default_specs() -> list[dict]:

    py = sys.executable
    return [
        {"name":"docs","command":py,"args":[str(ROOT/"mcp_server.py")],
         "enabled":True},
        {"name":"fetch","command":"uvx","args":["mcp-server-fetch"],
         "enabled":os.getenv("MCP_FETCH","1") == "1"},
        {"name":"everything","command":"npx",
         "args":["-y","@modelcontextprotocol/server-everything"],
         "enabled":os.getenv("MCP_EVERYTHING","1") == "1"},
    ]


@dataclass
class ServerConn:

    name: str
    session: ClientSession
    tools: list = field(default_factory=list)

class MCPHub:
    def __init__(self,specs:list[dict]|None=None) -> None:
        self.specs = specs if specs is not None else default_specs()
        self._stack: AsyncExitStack|None = None
        self.conns: dict[str,ServerConn] = {}
        self.errors: dict[str,str] = {}

    async def open(self) -> None:

        self._stack = AsyncExitStack()
        await self._stack.__aenter__()

        for spec in self.specs:
            if not spec.get("enabled",True):
                continue
            name = spec["name"]
            try:
                params = StdioServerParameters(
                    command=spec["command"],args=spec.get("args") or []
                )
                read,write = await self._stack.enter_async_context(stdio_client(params))

                session = await self._stack.enter_async_context(
                    ClientSession(read,write,read_timeout_seconds=CALL_TIMEOUT)
                )
                await asyncio.wait_for(session.initialize(),timeout=CALL_TIMEOUT)

                tools = (await session.list_tools()).tools
                self.conns[name] = ServerConn(name, session, tools)
                sys.stderr.write(f"[hub] {name}已经连接,{len(tools)}个工具")

            except Exception as exc:
                self.errors[name] = f"{type(exc).__name__}:{exc}"
                sys.stderr.write(f"[hub] {name}启动失败:{self.errors[name]}\n")

        if not self.conns:
            raise RuntimeError(f"没有可用的MCP server:{self.errors}")

    async def close(self) -> None:

        if self._stack is not None:
            await self._stack.aclose()
            self._stack = None
        self.conns.clear()

    async def __aenter__(self):
        await self.open()
        return self

    async def __aexit__(self, *exc):
        await self.close()

    def _split(self,full_name:str) -> tuple[str,str]:

        srv,sep,tool = full_name.partition(SEP)
        if not sep:
            return "",full_name
        return srv,tool

    def openai_tools(self,allow:set[str]|None=None) -> list[dict]:

        out:list[dict] = []
        for conn in self.conns.values():
            for t in conn.tools:
                full = f"{conn.name}{SEP}{t.name}"
                if allow is not None and full not in allow:
                    continue
                schema = json.loads(json.dumps(t.input_schema or {}))
                schema.setdefault("type","object")
                schema.setdefault("properties",{})
                schema.setdefault("required",[])
                out.append({
                    "type":"function",
                    "function":{
                        "name": full,
                        "description":(t.description or "")[:1024],
                        "parameters": schema,
                    },
                })
        return out

    def tool_names(self) -> list[str]:
        return [f"{c.name}{SEP}{t.name}" for c in self.conns.values() for t in c.tools]

    async def call(self,full_name:str,arguments=None) -> str:

        srv,tool = self._split(full_name)
        conn = self.conns.get(srv)
        if conn is None:
            return (f"错误:服务器{srv or '(无前缀)'}不存在,"
                    f"可用服务器:{list(self.conns)}")

        args = _normalize_args(arguments)
        if args is None:
            return f"错误:工具{full_name}的参数不是合法JSON:{str(arguments)[:200]}"

        try:
            result = await asyncio.wait_for(
                conn.session.call_tool(tool,args),timeout=CALL_TIMEOUT
            )
        except asyncio.TimeoutError:
            return f"错误:工具{full_name}超时({CALL_TIMEOUT:g}秒)"
        except Exception as exc:
            return f"错误:调用{full_name}失败:{type(exc).__name__}:{exc}"

        text = _text_of(result)

        if getattr(result,"is_error",False):

            return text if text.startswith("错误") else f"错误:{text}"
        return text


def _normalize_args(arguments) -> dict|None:

    if arguments is None or arguments == "":
        return {}
    if isinstance(arguments,dict):
        return arguments
    if isinstance(arguments,str):
        try:
            val = json.loads(arguments)
        except (json.JSONDecodeError,ValueError):
            return None
        return val if isinstance(val,dict) else None
    return None

def _text_of(result) -> str:

    parts = []
    for block in (result.content or []):
        text = getattr(block,"text",None)
        if text:
            parts.append(text)
    if parts:
        return "\n".join(parts)
    if getattr(result,"structured_content",None):
        return json.dumps(result.structured_content,ensure_ascii=False)
    return "(工具没有返回文本内容)"





















