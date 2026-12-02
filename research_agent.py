"""research_agent.py —— 研究助手主循环（MCP 版）

    messages → chat(tools=...) ─┬─ 有 tool_calls → 执行 → 追加 → 再来一轮
                                └─ 没有 tool_calls → 这就是答案，结束
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
import llm_client
from llm_client import ChatResult
from mcp_client import MCPClient
from trace_log import TraceRecorder
from tool_safety import ToolGuard,quota_report
from skill_loader import skills_prompt


MAX_STEPS = int(os.getenv("AGENT_MAX_STEPS","6"))

SYSTEM_PROMPT = """你是一个本地文档研究助手。你的知识来自工具，不来自记忆。

工作规则：
1. 需要资料时必须调用工具，不要凭记忆编造。
2. 先 search_docs 定位相关片段，再 read_doc 精读；拿到足够信息就停止调用，直接回答。
3. 回答必须标注来源，格式为「文件名#片段号」，例如：RAG流程说明.md#3。
4. 如果工具返回的内容里没有答案，就明确回答「文档中没有提到」，不要推测。
5. 每次只调用一个工具，看到结果再决定下一步。
"""
_SKILL_TEXT = skills_prompt(full=True)
if _SKILL_TEXT:
    SYSTEM_PROMPT = SYSTEM_PROMPT.rstrip() + "\n\n" + _SKILL_TEXT

def _clip(text:str,limit:int=200) -> str:

    one = " ".join(str(text).split())
    if len(one) <= limit:
        return one
    return f"{one[:limit]}...(共{len(one)}字)"


def _assistant_message(result:ChatResult) -> dict:

    msg: dict = {"role":"assistant","content":result.content or ""}
    if result.tool_calls:
        msg["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.name,"arguments": tc.arguments}
            }
            for tc in result.tool_calls
        ]
    return msg

def _acc(stats:dict,result:ChatResult) -> None:

    stats["prompt"] += result.prompt_tokens
    stats["completion"] += result.completion_tokens
    stats["thinking"] += result.thinking_tokens
    stats["cache_hit"] += result.cache_hit
    stats["cache_miss"] += result.cache_miss
    stats["elapsed"] += result.elapsed

async def run(question:str,*,max_steps:int=MAX_STEPS,verbose:bool=True,allow_write:bool=False,
              rec:TraceRecorder|None=None) -> dict:

    llm_client.load_env()

    messages: list[dict] = [
        {"role":"system","content":SYSTEM_PROMPT},
        {"role":"user","content":question},
    ]

    stats: dict = {
        "steps": 0, "tool_call": 0,
        "prompt": 0, "completion": 0, "thinking": 0,
        "cache_hit": 0, "cache_miss": 0,
        "elapsed": 0.0, "answer": "", "stopped": "", "tool_names": [],
    }

    client = MCPClient()
    answer = ""
    rec = rec or TraceRecorder()
    started = False

    guard = ToolGuard(allow_write=allow_write)

    try:
        await client.open()
        await client.list_tools()
        tools = client.openai_tools()

        if verbose:
            print(f"服务端: {client.server_info}")
            print(f"工具  : {[t['function']['name'] for t in tools]} ")
            print(f"问题  : {question}")
            print("-"*70)

        rec.start(
            question,
            model=os.getenv("MODEL_CHAT","deepseek-flash"),
            max_steps=max_steps,
        )
        started = True

        for step in range(1,max_steps + 1):
            stats["steps"] = step

            result = await asyncio.to_thread(
                llm_client.chat,messages,tools=tools,thinking=False
            )
            _acc(stats,result)
            rec.llm(step,result)

            if not result.tool_calls:
                answer = (result.content or "").strip()
                stats["stopped"] = "final"
                if verbose:
                    print(f"[步骤 {step}] 模型给出最终答案({result.elapsed:.2f}s)")
                break

            messages.append(_assistant_message(result))
            if verbose:
                print(f"[步骤 {step}] 请求{len(result.tool_calls)}个工具({result.elapsed:.2f}s)")

            for seq,tc in enumerate(result.tool_calls,1):

                denied = guard.before(tc.name,tc.arguments)
                if denied:

                    messages.append(
                        {"role":"tool","tool_call_id":tc.id,"content":denied}
                    )
                    rec.tool(step,seq,tc.name,tc.arguments,denied,0.0,True)
                    if verbose:
                        print(f"    x{tc.name} 被拦截:{_clip(denied,120)}")
                    continue

                stats["tool_call"] += 1
                stats["tool_names"].append(tc.name)

                t_tool = time.perf_counter()

                observation = await client.call(tc.name,tc.arguments)

                dt_tool = time.perf_counter() - t_tool

                is_error = guard.after(tc.name,tc.arguments,observation)

                rec.tool(
                    step,seq,tc.name,tc.arguments,
                    observation,dt_tool,is_error
                )

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": observation,
                    }
                )

                if verbose:
                    print(f"      ->{tc.name}({_clip(tc.arguments,80)})")
                    print(f"         观察:{_clip(observation,180)}")

        else:
            stats["stopped"] = "max_steps"
            if verbose:
                print(f"[兜底] 步数用尽({max_steps}),强制模型作答")

            messages.append(
                {
                    "role":"user",
                    "content":"步数已用尽。请只根据上面的观察直接作答，不要再调用工具；"
                           "资料不足就明确说明文档中没有提到。"
                }
            )
            result = await asyncio.to_thread(llm_client.chat,messages,thinking=False)
            _acc(stats,result)
            rec.llm(stats["steps"],result)
            stats["steps"] += 1
            answer = (result.content or "").strip()

        stats["answer"] = answer

    finally:
        try:
            if started:
                rec.end(answer,stats,stats.get("stopped") or "aborted")
        finally:
            rec.close()
            await client.close()

    if verbose:
        print("-"*70)
        print(f"步数={stats['steps']} 工具={stats['tool_call']}"
              f" prompt={stats['prompt']} completion={stats['completion']}"
              f" thinking={stats['thinking']} 缓存={stats['cache_hit']}/{stats['cache_miss']}"
              f" 耗时={stats['elapsed']:.2f}s")
        print(f"额度  :{quota_report(guard.quota)}")


    return stats

async def _selftest() -> int:

    fails = 0

    def check(no:int,name:str,ok:bool,detail:object="") -> None:
        nonlocal fails
        if not ok:
            fails += 1
        print(f"[{no}]{'PASS' if ok else 'FAIL'}{name}|{detail}")

    q1 = "BM25混合检索和纯向量检索有什么区别?"
    r1 = await run(q1)

    check(1, "能答的问题给出最终答案", bool(r1["answer"]), _clip(r1["answer"], 90))
    check(2, "确实调用了工具（不是凭记忆答）", r1["tool_call"] >= 1,
          f"tool_calls={r1['tool_call']} tools={r1['tool_names']}")
    check(3, "答案带来源文件名", any(s in r1["answer"] for s in (".md", "片段", "#")),
          "含 .md / 片段 / #")
    check(4, "循环正常退出", r1["stopped"] in ("final", "max_steps"), r1["stopped"])

    print()
    q2 = "公司食堂几点开门"
    r2 = await run(q2)

    check(5, "答不上来时不编造",
          any(k in r2["answer"] for k in ("没有", "未", "无法", "不含")),
          _clip(r2["answer"], 90))
    check(6, "知识库外的问题也正常结束", r2["stopped"] in ("final", "max_steps"), r2["stopped"])

    print(f"\n结果:{'全部通过' if fails == 0 else f"{fails}项失败"}")
    return fails

if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

    argv = sys.argv[1:]
    if argv and argv[0] not in ["-h","--help"]:

        t0 = time.time()
        res = asyncio.run(run(" ".join(argv)))
        print("\n=====最终答案=====")
        print(res["answer"] or "(空)")
        print(f"总耗时{time.time() - t0:.2f}s")
        raise SystemExit(0)

    raise SystemExit(asyncio.run(_selftest()))


































