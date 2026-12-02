from dataclasses import dataclass,field
import os,dotenv,time
from pathlib import Path

from openai import (
    OpenAI,
    APIConnectionError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    RateLimitError,
)

# openai 内部用的是 httpx2（本机实测 openai._base_client.httpx2，没有 .httpx 属性）。
# 显式传 http_client 并设 trust_env=False：不读 HTTPS_PROXY/HTTP_PROXY 这类环境变量。
# 原因：本机用户级代理变量指向 127.0.0.1:7897，Clash 一关就变成死端口，
# 所有请求会得到 ConnectError [WinError 10061]；而 api.deepseek.com 是国内接口，
# 本来不需要代理。trust_env=False 让代码在 Clash 开或关时都能直连。
try:
    import httpx2 as _hx
except ImportError:
    import httpx as _hx



_ENV_PATH = Path(__file__).resolve().parent/".env"

def load_env()->None:
    """加载同目录下的.env"""
    if not _ENV_PATH.exists():
        raise FileNotFoundError(f"找不到.env")
    dotenv.load_dotenv(_ENV_PATH)


def get_client()->OpenAI:
    """返回客户端"""
    load_env()
    key = os.getenv("DEEPSEEK_API_KEY")
    if not key:
        raise RuntimeError("没读到DEEPSEEK_API_KEY,检查.env这一行")
    client = OpenAI(
        api_key=key,
        base_url=os.getenv("DEEPSEEK_BASE_URL","https://api.deepseek.com"),
        timeout=60.0,        # SDK 默认 600s，工具卡住要等 10 分钟
        max_retries=2,       # 只对 429/5xx 生效；402/401 不重试
        http_client=_hx.Client(trust_env=False, timeout=60.0),
    )
    return client

@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str

@dataclass
class ChatResult:
    content: str
    finish_reason: str
    raw_message: object
    tool_calls: list[ToolCall] = field(default_factory=list)

    prompt_tokens: int= 0
    completion_tokens: int= 0
    thinking_tokens: int= 0
    cache_hit: int= 0
    cache_miss: int= 0
    reasoning: str=""
    elapsed: float= 0.0

def chat(messages:list[dict],*,model:str|None=None,tools:list[dict]|None=None,thinking:bool|None=None,temperature:float=0.0)->ChatResult:

    kwargs = {
        "messages":messages,
        "model": model or os.getenv("MODEL_CHAT","deepseek-flash"),
        "temperature":temperature,
    }
    if tools:
        kwargs["tools"] = tools
    if thinking is not None:
        kwargs["extra_body"] = {"thinking":{"type":"enabled" if thinking else "disabled"}}

    try:
        t0 = time.time()
        response = get_client().chat.completions.create(**kwargs)
        elapsed = time.time() - t0
    except AuthenticationError as e:
        raise RuntimeError("鉴权失败:检查.env里的DEEPSEEK_API_KEY") from e
    except RateLimitError as e:
        raise RuntimeError("被限流了:等几秒再试") from e
    except APITimeoutError as e:
        raise RuntimeError("请求超时,请检查网络代理") from e
    except APIConnectionError as e:
        raise RuntimeError("连不上服务器:检查base_url/代理") from e
    except BadRequestError as e:
        raise ValueError(f"请求不合法(模型名?参数?):{e}") from e

    choice = response.choices[0]
    msg = choice.message
    usage = response.usage

    calls = [
        ToolCall(
            id=tc.id,
            name=tc.function.name,
            arguments=tc.function.arguments
        )

        for tc in (msg.tool_calls or [])
    ]

    details = getattr(usage,"completion_tokens_details",None)

    return ChatResult(content=msg.content or "",
                      finish_reason=choice.finish_reason,
                      raw_message=msg,
                      tool_calls=calls,
                      prompt_tokens=getattr(usage,"prompt_tokens",0) or 0,
                      completion_tokens=getattr(usage,"completion_tokens",0) or 0,
                      thinking_tokens=(getattr(details,"reasoning_tokens",0) or 0) if details else 0,
                      cache_hit= getattr(usage,"prompt_cache_hit_tokens",0) or 0,
                      cache_miss=getattr(usage,"prompt_cache_miss_tokens",0) or 0,
                      reasoning=getattr(msg,"reasoning_content","") or "",
                      elapsed=elapsed,
                      )


if __name__ == "__main__":
    load_env()
    long_sys = {"role":"system",
                "content":"你是一个严谨的知识讲解助手,回答要简介准确,不要展开."*30}
    q = {"role":"user","content":"请用一句话解释什么是向量检索"}

    print("== C1.同一段prompt连发三次(看缓存)")
    for i in range(1,4):
        r = chat([long_sys,q])
        print(f"第{i}次 prompt={r.prompt_tokens} completion={r.completion_tokens} "
              f"thinking={r.thinking_tokens} hit={r.cache_hit} miss={r.cache_miss} "
              f"{r.elapsed:.2f}s")

    print("== C2.thinking 三态(同一句话) ==")
    for label,flag in [("不传",None),("开启",True),("关闭",False)]:
        r = chat([q],thinking=flag)
        print(f"{label} completion={r.completion_tokens} thinking={r.thinking_tokens} "
              f"思考正文长度={len(r.reasoning)}")

    print("== C3.鉴权失败归一化 ==")
    real = os.environ.get("DEEPSEEK_API_KEY")
    os.environ["DEEPSEEK_API_KEY"] = "sk-bad-key-for-test"
    try:
        chat([q])
    except RuntimeError as e:
        print("捕获到RuntimeError:",e)
    finally:
        if real is not None:
            os.environ["DEEPSEEK_API_KEY"] = real












