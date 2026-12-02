"""SSE 后端：把 research_agent 的每一步实时推到浏览器。

依赖只用已装的三个包：starlette / sse-starlette / uvicorn。

核心设计：零侵入 agent。不改 run() 的执行流程，只在 trace 落盘的同一个
出口（TraceRecorder._write）复制一份事件塞进队列 —— trace.jsonl 是唯一
真相源，页面看到的内容和文件里的完全一致，可以互相核对。
"""
import asyncio
import json
import sys
from pathlib import Path

import uvicorn
from sse_starlette.sse import EventSourceResponse
from starlette.applications import Starlette
from starlette.responses import HTMLResponse,JSONResponse
from starlette.routing import Route

import research_agent as ra
from trace_log import TraceRecorder

ROOT = Path(__file__).resolve().parent
INDEX = ROOT / "index.html"

QMAX = 200

class QueueRecoder(TraceRecorder):

    def __init__(self,q:asyncio.Queue,path=None) -> None:
        super().__init__(path)
        self.q = q

    def _write(self,event:dict) -> None:
        super()._write(event)
        payload = {"run_id": self.run_id,**event}

        try:
            self.q.put_nowait(payload)
        except asyncio.QueueFull:
            pass

async def index(request):

    if not INDEX.exists():
        return HTMLResponse("<h1>index.html 不存在</h1>",status_code=500)
    return HTMLResponse(INDEX.read_text(encoding="utf-8"))

async def run_stream(request):

    question = request.query_params.get("q","").strip()
    if not question:
        return JSONResponse({"error":"缺少q参数"},status_code=400)
    allow_write = request.query_params.get("write","0") == "1"

    q:asyncio.Queue = asyncio.Queue(maxsize=QMAX)
    rec = QueueRecoder(q)

    task = asyncio.create_task(
        ra.run(question,verbose=False,allow_write=allow_write,rec=rec)
    )

    async def gen():

        while True:
            try:
                ev = await asyncio.wait_for(q.get(),timeout=0.5)
            except asyncio.TimeoutError:
                if task.done():
                    break
                continue
            yield {
                "event": ev.get("event","message"),
                "data": json.dumps(ev,ensure_ascii=False)
            }
            if ev.get("event") == "run_end":
                break
        if task.done() and not task.cancelled() and task.exception():
            exc = task.exception()
            yield {
                "event": "fail",
                "data": json.dumps({"message":f"{type(exc).__name__}: {exc}"},
                                   ensure_ascii=False),
            }

    return EventSourceResponse(gen(),ping=15)

app = Starlette(routes=[
    Route("/",index),
    Route("/run",run_stream),
])

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8",errors="replace")
    uvicorn.run(app,host="127.0.0.1",port=8000,log_level="warning")



