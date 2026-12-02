from __future__ import annotations

import re
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DOCS_DIR = ROOT/"docs"
NOTE_DIR = ROOT/"notes"
DOCS_SUFFIXES = (".md",".txt")

LINES_PER_CHUNK = 6
DEFAULT_K = 3
DEFAULT_MAX_CHARS = 1500

_WORD = re.compile(r"[A-Za-z0-9_]+")
_CJK = re.compile(r"[\u4e00-\u9fff]+")
_BAD_NAME = re.compile(r"[\\/:*?<>|\x00-\x1f]") #文件名非法字符


def ensure_dirs() ->None:

    DOCS_DIR.mkdir(parents=True,exist_ok=True)
    NOTE_DIR.mkdir(parents=True,exist_ok=True)


def _readable_docs() ->list[Path]:

    if not DOCS_DIR.is_dir():
        return []
    return sorted(
        p for p in DOCS_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in DOCS_SUFFIXES
    )

def _chunks(path:Path):

    lines = path.read_text(encoding="utf-8",errors="replace").splitlines()
    for i in range(0,len(lines),LINES_PER_CHUNK):
        text = "\n".join(lines[i:i+LINES_PER_CHUNK]).strip()
        if text:
            yield i // LINES_PER_CHUNK + 1,text

def _terms(text:str) ->list[str]:

    low = text.lower()
    out = [w for w in _WORD.findall(low) if len(w) >= 2]
    for seg in _CJK.findall(low):
        if len(seg) >= 2:
            out += [seg[i:i+2] for i in range(len(seg)-1)]
    return out

def _score(qterms:list[str],query:str,text:str) ->float:

    low = text.lower()
    hits = sum(1 for t in set(qterms) if t in low)
    if hits == 0:
        return 0.0
    return float(hits) + (5.0 if query.lower() in low else 0.0)

def _as_int(value,*,name:str,default:int,minimum:int,maximum:int):

    if value is None:
        return default,None
    try:
        n = int(float(value))
    except (TypeError,ValueError):
        return None,f"错误:参数:{name}需要整数,收到{value!r}"
    if n < minimum:
        return None,f"错误:参数:{name}不能小于{minimum},收到{n}"
    if n > maximum:
        return None,f"错误:参数:{name}不能大于{maximum},收到{n}"
    return n,None


def _clip(text:str,max_chars:int = DEFAULT_MAX_CHARS) ->str:

    if len(text) < max_chars:
        return text
    return text[:max_chars] + f"\n...(已截断,原文共{len(text)}字)"


def search_docs(query:str,k:int = DEFAULT_K) -> str:

    k,err = _as_int(k,name="k",default=DEFAULT_K,minimum=1,maximum=10)
    if err:
        return err
    query = (query or "").strip()
    if not query:
        return "错误:参数:query不能为空"

    docs = _readable_docs()
    if not docs:
        return "资料库为空:请在docs/里放入.md或.txt文件"

    qterms = _terms(query)
    hits = []
    for path in docs:
        for chunk_no,text in _chunks(path):
            score = _score(qterms,query,text)
            if score > 0:
                hits.append((score,path.name,chunk_no,text))

    if not hits:
        return f"没有找到与{query}相关的内容(已经检索{len(docs)}个文件)"

    hits.sort(key=lambda x:(-x[0],x[1],x[2]))
    lines = [f"命中{min(k,len(hits))}/{len(hits)}条(按相关度排序)"]
    for i,(score,name,chunk_no,text) in enumerate(hits[:k],1):
        preview = text.replace("\n"," ")[:120]
        lines.append(f"[{i}]{name}#{chunk_no} score={score:.1f}|{preview}")

    return "\n".join(lines)


def read_doc(doc_id:str,chunk:int|None=None,offset:int=0,limit:int=40)->str:

    doc_id = (doc_id or "").strip()
    if not doc_id:
        return "错误:参数:doc_id不能为空"

    name = Path(doc_id).name
    path = DOCS_DIR / name

    if not path.is_file() or path.suffix.lower() not in DOCS_SUFFIXES:
        avail = ",".join(p.name for p in _readable_docs()) or "(空)"
        return f"错误:doc_id{name}不存在,可用文件:{avail}"

    if chunk is not None:
        c,err = _as_int(chunk,name="chunk",default=1,minimum=1,maximum=10**6)
        if err:
            return err
        for no,text in _chunks(path):
            if no == c:
                return _clip(f"{name}#{c}:\n{text}")
        return f"错误:{name}没有{c}个片段"

    off,err = _as_int(offset,name="offset",default=0,minimum=0,maximum=10**6)
    if err:
        return err
    lim,err = _as_int(limit,name="limit",default=40,minimum=1,maximum=200)
    if err:
        return err

    lines = path.read_text(encoding="utf-8",errors="replace").splitlines()
    if not lines:
        return f"{name}是空文件"
    body = "\n".join(lines[off:off+lim])
    head = f"{name} 第{off+1}-{min(off+lim,len(lines))}行/共{len(lines)}行"
    return _clip(f"{head}\n{body}")



def save_note(title:str,content:str)->str:

    title = (title or "").strip()
    content = (content or "").strip()
    if not title:
        return f"错误:参数:title不能为空"
    if not content:
        return "错误:参数:content不能为空"

    safe = _BAD_NAME.sub("_",title)[:60] or "note"
    NOTE_DIR.mkdir(parents=True,exist_ok=True)
    path = NOTE_DIR / f"{safe}.md"

    existed = path.exists()
    path.write_text(f"# {title}\n\n{content},",encoding="utf-8")
    return f"{'已经覆盖' if existed else '已经保存'}:notes/{safe}.md({len(content)}字)"


TOOL_SPECS = [
    {"type":"function","function":{
        "name":"search_docs",
        "description":(
            "在本地资料库 docs/ 中检索，返回相关片段及其来源文件名和片段号。"
            "当问题涉及事实、定义、文档内容时，必须先调用本工具再作答；"
            "不要凭记忆回答资料库里的问题。若返回「没有找到」，说明资料库里没有，"
            "应直接告诉用户没有，不要编造。"
        ),
        "parameters":{"type":"object","properties":{
            "query":{"type":"string","description":"检索关键词,中英文均可"},
            "k":{"type":"integer","description":"返回条数,1-10,默认3"},
        },"required":["query"]}
    }},
    {"type": "function", "function": {
        "name": "read_doc",
        "description": (
            "读取某个文件的原文。用 search_docs 拿到 `文件名#片段号` 后，"
            "传 doc_id 和 chunk 精读该片段；或用 offset/limit 按行扫描长文件。"
            "只在预览信息不足、需要原文细节时调用。"
        ),
        "parameters": {"type": "object", "properties": {
            "doc_id": {"type": "string", "description": "文件名，如 流程说明.md"},
            "chunk": {"type": "integer",
                      "description": "片段号，即 search_docs 结果里 # 后面那个数字"},
            "offset": {"type": "integer", "description": "按行读的起始行，0 起，默认 0"},
            "limit": {"type": "integer", "description": "按行读的行数，1~200，默认 40"},
        }, "required": ["doc_id"]},
    }},
    {"type": "function", "function": {
        "name": "save_note",
        "description": (
            "把结论写成 Markdown 笔记存到 notes/。"
            "仅在用户明确要求「记录/保存/存档」时调用；不要主动保存，"
            "也不要用它来回答用户。"
        ),
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string", "description": "笔记标题，会用作文件名"},
            "content": {"type": "string", "description": "笔记正文，Markdown 格式"},
        }, "required": ["title", "content"]},
    }},
]

TOOL_FUNCS = {
    "search_docs":search_docs,
    "read_doc":read_doc,
    "save_note":save_note,
}


def call_tool(name:str,arguments:str|dict|None=None)->str:

    fn = TOOL_FUNCS.get(name)
    if fn is None:
        return f"错误:未知工具{name}.可用:{','.join(TOOL_FUNCS)}"

    if isinstance(arguments,str):
        raw = arguments.strip()
        if not raw:
            args: dict = {}
        else:
            try:
                args = json.loads(raw)
            except json.JSONDecodeError as e:
                return f"错误:参数不是合法json{e.msg},位置{e.pos}:{raw[:80]}"
    elif arguments is None:
        args = {}
    else:
        args = arguments

    if not isinstance(args,dict):
        return f"错误:参数必须是JSON对象,收到{type(args).__name__}"

    try:
        return fn(**args)
    except TypeError as e:
        return f"错误:参数不匹配({e})"
    except Exception as e:
        return f"错误:工具执行失败:{type(e).__name__}:{e}"


def _selftest()->int:

    ensure_dirs()
    tmp = DOCS_DIR / "_selftest.md"

    tmp.write_text("\n".join(f"第{i}行内容keyword_{i}" for i in range(1,21)),encoding="utf-8")
    fails = 0

    def check(no:int,title:str,ok:bool,detail:str)->None:
        nonlocal fails
        if not ok:
            fails += 1
        print(f"[{no:2d}]{'pass' if ok else 'FAIL'}{title}->{detail[:110]}")

    try:

        n_chunks = len(list(_chunks(tmp)))
        check(1,"切片数量=4(20行/6行每片)",n_chunks==4,f"实际{n_chunks}片")

        r = search_docs("keyword_7",3)
        check(2,"正常检索命中","命中" in r and "_selftest.md#" in r,r)

        r = search_docs("")
        check(3,"空query被挡",r.startswith("错误"),r)

        r = search_docs("keyword",999)
        check(4,"k=999被挡","不能大于10" in r,r)

        r = search_docs("这个词肯定不存在zzz")
        check(5,"无命中未找到","没有找到" in r,r)

        r = read_doc("不存在的文件.md")
        check(6,"文件不存在且列出来可用","可用文件" in r,r)

        r = read_doc("../../.env")
        check(7,"路径穿越被挡住","不存在" in r,r)

        r = read_doc("_selftest.md",chunk=2)
        check(8,"按片段精读","#2" in r and "第7行" in r,r.replace("\n"," "))

        r = read_doc("_selftest.md",offset=0,limit=3)
        check(9,"按行窗口读","第1-3行" in r,r.replace("\n"," "))

        r = save_note("测试/笔记:1","正文内容")
        ok = r.startswith("已经保存") or r.startswith("已经覆盖")
        check(10,"保存笔记并清洗文件名",ok and "_" in r,r)

        r = call_tool("no_such_tool","{}")
        check(11,"未知工具被拦","未知工具" in r,r)

        r1 = call_tool("search_docs","{bad json")
        r2 = call_tool("read_doc","{}")
        check(12,"烂JSON&缺参数被拦",r1.startswith("错误") and r2.startswith("错误"),f"{r1}/{r2}")

    finally:
        tmp.unlink(missing_ok=True)
        (NOTE_DIR/"测试_笔记_1.md").unlink(missing_ok=True)

    print(f"\n结果:{'全部通过' if fails == 0 else f'{fails}项失败'}")
    return fails


if __name__ == "__main__":
    raise SystemExit(_selftest())























