
from __future__ import annotations

import sys

from mcp.server.mcpserver import MCPServer

import research_tools as rt

server = MCPServer(
    name = "research_tools",
    instructions = (
        "本地资料库研究助手。回答事实类问题前先用 search_docs 检索；"
        "预览不足时用 read_doc 精读；用户要求存档时用 save_note。"
        "资料库里没有的内容不要编造。"
    )
)

def _log(msg:str) -> None:

    sys.stderr.write(f"[server] {msg}\n")
    sys.stderr.flush()


@server.tool(
    name = "search_docs",
    description=(
            "在本地资料库 docs/ 中检索，返回相关片段及其来源文件名和片段号。"
            "问题涉及事实、定义、文档内容时必须先调用；不要凭记忆回答。"
    ),
)
def search_docs(query:str,k:int = 3) -> str:

    _log(f"search_docs(query={query!r}),k={k}")
    return rt.search_docs(query,k)



@server.tool(
    name="read_doc",
    description=(
        "读取某个文件的原文。传 doc_id 加 chunk 精读指定片段；"
        "或传 offset/limit 按行扫描长文件。仅在预览信息不足时调用。"
    ),
)
def read_doc(doc_id:str,chunk:int|None=None,offset:int=0,limit:int=40) -> str:

    _log(f"read_doc(doc_id={doc_id!r},chunk={chunk},offset={offset},limit={limit})")
    return rt.read_doc(doc_id,chunk=chunk,offset=offset,limit=limit)

@server.tool(
    name="save_note",
    description=(
        "把结论写成 Markdown 笔记存到 notes/。"
        "仅在用户明确要求记录/保存时调用，不要主动保存。"
    ),
)
def save_note(title:str,content:str) -> str:

    _log(f"save_note(title={title!r},{len(content)}字)")
    return rt.save_note(title,content)

if __name__ == "__main__":
    rt.ensure_dirs()
    _log("stdio启动,等待客户端连接")
    server.run(transport="stdio")




