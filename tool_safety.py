"""tool_safety.py —— 工具调用的四道闸：准入 / 参数校验 / 额度 / 审计

为什么需要它：
    模型的输出是"建议"，不是"命令"。它不会恶意，但它没有边界感。
    边界必须由执行方（你这一侧的代码）来划，不能写在 system prompt 里。

四道闸的顺序与理由：
    1. check_policy  —— 这个工具本轮允不允许用   （最便宜的判断放最前）
    2. validate_args —— 参数里有没有越界的东西   （路径穿越 / 内网地址 / 超长）
    3. Quota         —— 这一轮还用得起吗         （防止死循环烧钱）
    4. Audit         —— 放行和拒绝都留一条记录   （所以放最后，能覆盖前三个结果）
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass,field
from enum import Enum
import ipaddress
import socket
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent

_PATH_ARGS = {"doc_id","title","path","file","filename"}

_TEXT_ARGS = {"content","text","query","body"}
_MAX_TEXT = 20_000

_ALLOWED_SCHEMES = {"http","https"}

_BLOCKED_HOST_SUFFIX = (".local",".internal",".localhost",".home.arpa")

def _is_private_host(host:str) -> str|None:

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None

    if ip is not None:
        if (ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_multicast):
            return f"地址 {host} 属于内网或保留级"
        return None

    low = host.lower()
    if low == "localhost" or low.endswith(_BLOCKED_HOST_SUFFIX):
        return f"主机名 {host} 指向本机或内网"

    try:
        infos = socket.getaddrinfo(host,None)
    except socket.gaierror:
        return f"主机名 {host} 无法解析"

    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved:
            return f"主机名 {host} 解析到内网地址 {addr}"


class Risk(str,Enum):

    READ = "read"
    WRITE = "write"
    NETWORK = "network"
    DANGER = "danger"

POLICY: dict[str,Risk] = {
    "docs__search_docs": Risk.READ,
    "docs__read_doc": Risk.READ,
    "docs__save_note": Risk.WRITE,

    "fetch__fetch": Risk.NETWORK,

    "everything__echo": Risk.READ,
    "everything__get-annotated-message": Risk.READ,
    "everything__get-sum": Risk.READ,
    "everything__get-tiny-image": Risk.READ,
    "everything__get-structured-content": Risk.READ,
    "everything__get-resource-links": Risk.READ,
    "everything__get-resource-reference": Risk.READ,
    "everything__simulate-research-query": Risk.READ,
    "everything__gzip-file-as-resource": Risk.WRITE,

    "everything__toggle-simulated-logging": Risk.DANGER,  # 关掉日志 → 你查不到问题
    "everything__toggle-subscriber-updates": Risk.DANGER,  # 让订阅端收不到消息
    "everything__trigger-long-running-operation": Risk.DANGER,  # 故意拖长，烧时间烧钱

    "everything__get-env": Risk.DANGER,

}
_DEFAULT_SERVER = "docs"


def _canonical(full_name:str) -> str:

    if "__" in full_name:
        return full_name
    return f"{_DEFAULT_SERVER}__{full_name}"

def check_policy(full_name:str,*,allow_write:bool = False) -> str|None:

    risk = POLICY.get(_canonical(full_name))

    if risk is None:
        return f"错误:工具 {full_name} 未在安全策略中登记,已拒绝调用"

    if risk is Risk.DANGER:
        return f"错误:工具 {full_name} 属于 DANGER 级,永久禁用"

    if risk is Risk.WRITE and not allow_write:
        return (f"错误:工具 {full_name} 会写入数据,需要用户确认."
                f"请先说明你打算写什么,得到同意后再调用")

    return None

def validate_args(full_name:str,args:dict) -> str|None:

    for key in _PATH_ARGS:
        val = args.get(key)
        if not isinstance(val,str) or not val:
            continue

        target = (ROOT/val).resolve()

        if target != ROOT and ROOT not in target.parents:
            return f"错误:参数 {key} 指向项目目录之外,已经拒绝"

    url = args.get("url")
    if isinstance(url,str) and url:
        parts = urlsplit(url)

        if parts.scheme.lower() not in _ALLOWED_SCHEMES:
            return f"错误:只允许 http/https,收到 {parts.scheme or '(空)'}"

        host = parts.hostname or ""
        if not host:
            return "错误:URL 里面没有主机名"

        reason = _is_private_host(host)
        if reason:
            return f"错误:{reason},已经拒绝访问"

    for key in _TEXT_ARGS:
        val = args.get(key)
        if isinstance(val,str) and len(val) > _MAX_TEXT:
            return f"错误:参数 {key} 长度 {len(val)} 超过上限 {_MAX_TEXT}"

    return None

@dataclass
class Quota:

    max_calls_per_run: int = 20
    max_calls_per_tool: int = 5
    used: dict[str,int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(self.used.values())

    def try_take(self,full_name:str) -> str|None:

        if self.total >= self.max_calls_per_run:
            return (f"错误:本轮工具调用上限 {self.max_calls_per_run} 次."
                    f"请基于现有信息直接作答")

        n = self.used.get(full_name,0)
        if n >= self.max_calls_per_tool:
            return (f"错误:工具 {full_name} 本轮已经调用 {n} 次,达到上限"
                    f"{self.max_calls_per_tool}次.请换一种方法,或基于已有信息作答")

        self.used[full_name] = n + 1
        return None


def quota_report(q:Quota) -> str:

    if not q.used:
        return "0 次"
    parts = [f"{k.split("__")[-1]}×{v}" for k,v in sorted(q.used.items())]
    return f"共 {q.total}/{q.max_calls_per_run}次:" + ", ".join(parts)


AUDIT_FILE = ROOT / "logs" / "tool_audit.jsonl"

def _short(obj:object,limit:int=500) -> str:

    try:
        s = json.dumps(obj,ensure_ascii=False,default=str)
    except (TypeError,ValueError):
        s = str(obj)
    if len(s) <= limit:
        return s
    return f"{s[:limit]}...[共{len(s)}字]"

class Audit:

    def __init__(self,path:Path|None=None) -> None:
        self.path = path or AUDIT_FILE

        self.path.parent.mkdir(parents=True,exist_ok=True)

    def record(self,full_name:str,args:object,*,verdict:str,gate:str,
               reason:str="",result_chars:int=0,elapsed:float=0.0) -> None:

        event = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "tool": full_name,
            "verdict": verdict,
            "gate": gate,
            "reason": reason,
            "args": _short(args),
            "result_chars": result_chars,
            "elapsed": round(elapsed,3),
        }

        with self.path.open("a",encoding="utf-8") as f:
            f.write(json.dumps(event,ensure_ascii=False) + "\n")
            f.flush()



def _as_dict(raw:object) -> tuple[dict,str|None]:

    if raw is None:
        return {},None

    if isinstance(raw,dict):
        return raw,None

    if isinstance(raw,str):
        s = raw.strip()
        if not s:
            return {},None
        try:
            obj = json.loads(s)
        except json.JSONDecodeError as e:
            return {},(f"错误:工具参数不是合法JSON:{e.msg}"
                       f"第{e.lineno}行 第{e.colno}列,原文:{_short(s,80)}")
        if not isinstance(obj,dict):
            return {},(f"错误:工具参数必须是JSON对象,收到{type(obj).__name__}")
        return obj,None

    return {},(f"错误:工具参数类型不支持:{type(raw).__name__}")

class ToolGuard:

    def __init__(self,*,allow_write:bool=False,quota:Quota|None=None,
                 audit:Audit|None=None):
        self.allow_write = allow_write
        self.quota = quota if quota is not None else Quota()
        self.audit = audit if audit is not None else Audit()
        self._t0: dict[str,float] = {}

    def before(self,full_name:str,raw_args:object) -> str|None:

        reason = check_policy(full_name,allow_write=self.allow_write)
        if reason:
            self.audit.record(full_name,raw_args,verdict="deny",gate="policy",reason=reason)
            return reason

        args,bad = _as_dict(raw_args)
        if bad:
            self.audit.record(full_name,raw_args,verdict="deny",gate="args",reason=bad)
            return bad

        reason = validate_args(full_name,args)
        if reason:
            self.audit.record(full_name,args,verdict="deny",gate="args",reason=reason)
            return reason

        reason = self.quota.try_take(full_name)
        if reason:
            self.audit.record(full_name,args,verdict="deny",gate="quota",reason=reason)
            return reason

        self._t0[full_name] = time.perf_counter()
        return None

    def after(self,full_name:str,raw_args:object,result:object) -> bool:

        started = self._t0.pop(full_name,None)
        elapsed = time.perf_counter() - started if started is not None else 0.0

        text = result if isinstance(result,str) else str(result)
        is_error = text.startswith("错误")

        self.audit.record(full_name,raw_args,verdict="allow",gate="call",
                          reason=("工具报错" if is_error else ""),
                          result_chars=len(text),elapsed=elapsed)

        return is_error


def _selftest() -> int:
    fails = 0

    def check(no:int,name:str,ok:bool,detail:object="") -> None:
        nonlocal fails
        if not ok:
            fails += 1
        print(f"[{no}]{'PASS'if ok else 'FAIL'} {name}|{detail}")

    g = ToolGuard()

    check(1, "DANGER永久禁用",
          "永久禁用" in (g.before("everything__get-env", {}) or ""))
    check(2, "WRITE需要确认",
          "需要用户确认" in (g.before("docs__save_note", {"title": "t", "content": "x"}) or ""))
    check(3, "未登记fail-closed",
          "未在安全策略" in (g.before("nope__nope", {}) or ""))
    check(4, "路径穿越被挡",
          "项目目录之外" in (g.before("docs__read_doc", {"doc_id": "../../.env"}) or ""))
    check(5, "坏JSON被挡",
          "不是合法JSON" in (g.before("docs__search_docs", '{"query":BM25}') or ""))
    check(6, "正常调用放行",
          g.before("docs__search_docs", {"query": "BM25"}) is None)

    g2 = ToolGuard(quota=Quota(max_calls_per_run=10,max_calls_per_tool=1))
    g2.before("docs__search_docs",{"query":"a"})
    check(7, "单工具额度",
          "达到上限" in (g2.before("docs__search_docs", {"query": "b"}) or ""))

    g3 = ToolGuard(allow_write=True)
    check(8,"allow_write放行写操作",
          g3.before("docs__save_note",{"title":"t","content":"x"}) is None)

    g4 = ToolGuard()
    denied = g4.before("docs__search_docs",{"query":"z"})
    is_err = g4.after("docs__search_docs",{"query":"z"},"命中一条")
    check(9,"after返回is_error",
          denied is None and is_err is False)

    lines = [l for l in AUDIT_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
    denies = sum(1 for l in lines if "deny" in l)
    allows = sum(1 for l in lines if "allow" in l)
    check(10, "审计同时有allow和deny", denies >= 5 and allows >= 1,
          f"{len(lines)}行/{denies}deny/{allows}allow")

    print(f"\n结果:{'全部通过' if fails == 0 else f"{fails}项失败"}")
    return 0 if fails == 0 else 1

if __name__ == "__main__":
    raise SystemExit(_selftest())







































