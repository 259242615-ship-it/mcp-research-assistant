"""trace_log.py —— Agent 运行轨迹记录器（JSONL）与回放器

为什么需要它：
    Agent 出问题时，你看到的是「答得不对」，但不知道它中间做了什么。
    trace 的作用是把「每一步看到了什么、决定了什么」落盘，
    事后可以一行一行往回看，而不是靠猜、靠重跑。

一条命令回放：
    python trace_log.py --replay traces/trace.jsonl
"""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TRACE_DIR = ROOT / "traces"
DEFAULT_FILE = TRACE_DIR / "trace.jsonl"

_MAX_TEXT = 4000

_KEEP_REASONING = os.getenv("TRACE_KEEP_REASONING","0") == "1"

def _now() -> tuple[str,float]:

    t = time.time()
    return datetime.fromtimestamp(t).isoformat(timespec="milliseconds"),t

def _cut(text,limit:int=_MAX_TEXT) -> str:

    s = "" if text is None else str(text)
    if len(s) <= limit:
        return s
    return s[:limit] + f"...[截断,原长{len(s)}]"


class TraceRecorder:

    def __init__(self,path:Path|str|None = None) -> None:
        self.path = Path(path) if path else DEFAULT_FILE
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.run_id = uuid.uuid4().hex[:8]
        self._fh = None
        self._count = 0

    def _write(self,event:dict) -> None:

        if self._fh is None:
            self._fh = open(self.path,"a",encoding="utf-8",newline="\n")

        ts,epoch = _now()
        record = {"ts":ts,"epoch":epoch,"run_id":self.run_id}
        record.update(event)

        self._fh.write(json.dumps(record,ensure_ascii=False) + "\n")
        self._fh.flush()
        self._count += 1

    def start(self,question:str,*,model:str,max_steps:int) -> str:

        self._write({
            "step": 0,
            "event": "run_start",
            "question": _cut(question),
            "model": model,
            "max_steps": max_steps
        })
        return self.run_id

    def llm(self,step:int,result) -> None:

        ev = {
            "step": step,
            "event": "llm_call",
            "finish_reason": result.finish_reason,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "thinking_tokens": result.thinking_tokens,
            "cache_hit": result.cache_hit,
            "cache_miss": result.cache_miss,
            "elapsed": round(result.elapsed,3),
            "content": _cut(result.content),
            "tool_calls": [
                {"id":tc.id,"name":tc.name,"arguments":_cut(tc.arguments,1000)}
                for tc in result.tool_calls
            ],
        }
        if _KEEP_REASONING:
            ev["reasoning"] = _cut(result.reasoning)
        self._write(ev)


    def tool(self,
             step:int,
             seq:int,
             name:str,
             arguments,
             observation:str,
             elapsed:float,
             is_error:bool,
    ) -> None:

        self._write({
            "step": step,
            "event": "tool_call",
            "seq": seq,
            "name": name,
            "arguments": _cut(arguments,1000),
            "is_error": bool(is_error),
            "elapsed": round(elapsed,3),
            "observation": _cut(observation),
        })

    def end(self,answer:str,stats:dict,stopped:str) -> None:

        self._write({
            "step": stats.get("steps",0),
            "event": "run_end",
            "stopped": stopped,
            "answer": _cut(answer),
            # 字段名保持 tool_calls（前端 onEnd 读的就是它），但取值必须用 stats 的真实键
            # research_agent 里是单数 stats["tool_call"]。写错成 "tool_calls" 时 .get 的
            # 默认值 0 会把「键名写错」伪装成「一次都没调」，页面永远显示「工具 0 次」。
            "tool_calls": stats.get("tool_call",0),
            "prompt_tokens": stats.get("prompt",0),
            "completion_tokens": stats.get("completion",0),
            "cache_hit": stats.get("cache_hit",0),
            "cache_miss": stats.get("cache_miss",0),
            "elapsed": round(stats.get("elapsed",0.0),3),

        })

    def close(self) -> None:

        if self._fh is not None:
            self._fh.close()
            self._fh = None





def read_events(path:Path|str) -> list[dict]:

    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"找不到轨迹文件:{p}")

    events:list[dict] = []
    skipped = 0
    with p.open(encoding="utf-8") as f:
        for i,line in enumerate(f,1):
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                skipped += 1
                print(f"[跳过] 第{i}行不是合法JSON")
        if skipped:
            print(f"共跳过{skipped}行坏数据")
        return events

def replay(path:Path|str,*,only_run:str|None=None) -> str:

    events = read_events(path)

    runs: dict[str,list[dict]] = {}
    for e in events:
        runs.setdefault(e.get("run_id","?"),[]).append(e)

    if only_run:
        if only_run not in runs:
            print(f"没找到 run_id={only_run}")
            print(f"文件里有:{list(runs)[:10]}")
            return 1
        runs = {only_run: runs[only_run]}

    for rid,evs in runs.items():
        head = evs[0]
        t0 = head.get("epoch",0.0)

        print("="*78)
        print(f"run {rid}|{head.get('ts','')}|模型={head.get('model','?')}")
        print(f"问题:{head.get('question','')}")
        print("-"*78)

        for e in evs[1:]:
            dt = e.get("epoch",t0) - t0
            kind = e.get("event")

            if kind == "llm_call":
                calls = e.get("tool_calls") or []
                print(
                    f"[{dt:6.2f}s] 步骤{e.get('step')} 模型->{e.get('finish_reason')}"
                    f"prompt={e.get('prompt_tokens')} completion={e.get('completion_tokens')}"
                    f"缓存={e.get('cache_hit')}/{e.get('cache_miss')}({e.get('elapsed')}s)"
                )
                for c in calls:
                    print(f"    想调{c['name']}({c['arguments']})")
                if not calls and e.get("content"):
                    print(f"    作答{e['content'][:70]}")

            elif kind == "tool_call":
                flag = "错误" if e.get("is_error") else "OK"
                print(
                    f"[{dt:6.2f}s] 步骤{e.get('step')} 工具#{e.get('seq')}"
                    f"{e.get('name')}->{flag}({e.get('elapsed')}s)"
                )
                print(f"    观察{e.get('observation','')[:100]}")

            elif kind == "run_end":
                print('-'*78)
                print(
                    f"[{dt:6.2f}s] 结束 原因={e.get('stopped')} 步数={e.get('step')}"
                    f"工具={e.get('tool_calls')} prompt={e.get('prompt_tokens')}"
                    f"缓存={e.get('cache_hit')}"
                )
                print(f"答案:{e.get('answer','')[:180]}")

        print("="*78)
        return 0



def stats_view(path:Path|str) -> int:

    events = read_events(path)
    ends = [e for e in events if e.get("event") == "run_end"]
    if not ends:
        print("这个文件中没有 run_end 事件")
        return 1

    print(f"共{len(ends)}次运行")
    print(f"{'run_id':10} {'结束原因':10} {'步数':>4} {'工具':>4}"
          f"{'prompt':>7} {'命中':>7} {'命中率':>7} {'耗时':>8}")

    for e in ends:
        p = e.get("prompt_tokens",0) or 0
        h = e.get("cache_hit",0) or 0
        rate = f"{h/p*100:.1f}%" if p else "-"
        print(
            f"{e.get('run_id','?'):10} {e.get('stopped','?'):10} "
            f"{e.get('step',0):>4} {e.get('tool_calls',0):>4} "
            f"{p:>7} {h:>7} {rate:>7} {e.get('elapsed',0):7.2f}s"
        )

    return 0



def _selftest() -> int:

    import tempfile
    from types import SimpleNamespace as NS

    fails = 0

    def check(no:int,name:str,ok:bool,detail:object="") -> None:
        nonlocal fails
        if not ok:
            fails += 1
        print(f"[{no}]{'PASS' if ok else 'FAIL'}{name}|{detail}")

    tmp = Path(tempfile.gettempdir()) / f"trace_selftest_{int(time.time())}.jsonl"
    tmp.unlink(missing_ok=True)

    t = TraceRecorder(tmp)
    rid = t.start("测试问题",model="deepseek-flash",max_steps=6)

    r1 = NS(
        finish_reason="tool_calls",prompt_tokens=100,completion_tokens=20,
        thinking_tokens=0,cache_hit=0,cache_miss=100,elapsed=1.0,content="",
        reasoning="",
        tool_calls=[
            NS(id="call_1",name="search_docs",arguments={"query":"x"}),
            NS(id="call_2",name="read_doc",arguments={"doc_id":"a.md"})
        ],
    )

    t.llm(1,r1)
    t.tool(1,1,"search_docs",'{"query":"x"}',"命中1/1条...",0.02,False)
    t.tool(1,2,"read_doc",'{"doc_id":"a.md"}',"x"*5000,0.05,False)

    r2 = NS(
        finish_reason="stop", prompt_tokens=200, completion_tokens=30,
        thinking_tokens=0, cache_hit=128, cache_miss=72, elapsed=0.8,
        content="这是答案", reasoning="", tool_calls=[],
    )
    t.llm(2,r2)
    t.end(
        "这是答案",
        {"steps": 2, "tool_call": 2, "prompt": 300, "completion": 50,
         "cache_hit": 128, "cache_miss": 172, "elapsed": 1.8},
        "final",
    )
    t.close()


    lines = [ln for ln in tmp.read_text(encoding="utf-8").splitlines() if ln.strip()]
    check(1,"写了6行",len(lines) == 6,f"{len(lines)}行")

    evs = [json.loads(ln) for ln in lines]
    check(2,"每行合法且run_id一致",all(e["run_id"] == rid for e in evs),rid)
    check(
        3,
        "事件顺序正确",
        [e["event"] for e in evs]
        == ["run_start","llm_call","tool_call","tool_call","llm_call","run_end"],
        [e["event"] for e in evs],
    )
    check(4,"一次两个tool_calls都拍到了",
          len(evs[1]["tool_calls"]) == 2 and evs[1]["tool_calls"][1]["name"] == "read_doc",
          [c["name"] for c in evs[1]["tool_calls"]])
    check(5,"超长观察被截断并标注原长",evs[3]['observation'].endswith("...[截断,原长5000]"),
            evs[3]["observation"][-24:])
    check(6,"close可以重复调用",(t.close() or True),"第二次无异常")

    print()
    replay(tmp)
    tmp.unlink(missing_ok=True)
    print(f"\n结果:{'全部通过' if fails == 0 else f"{fails}项失败"}")
    return fails


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    args = sys.argv[1:]

    if not args or "--help" in args:
        print(__doc__)
        print("用法:")
        print("  python trace_log.py --selftest")
        print("  python trace_log.py --replay [文件] [--run RUN_ID]")
        print("  python trace_log.py --stats  [文件]")
        raise SystemExit(0)

    if "--selftest" in args:
        raise SystemExit(_selftest())

    target: Path | str = DEFAULT_FILE
    only: str | None = None
    for i, a in enumerate(args):
        if a in ("--replay", "--stats") and i + 1 < len(args) and not args[i + 1].startswith("--"):
            target = args[i + 1]
        if a == "--run" and i + 1 < len(args):
            only = args[i + 1]

    if "--stats" in args:
        raise SystemExit(stats_view(target))
    raise SystemExit(replay(target, only_run=only))



































