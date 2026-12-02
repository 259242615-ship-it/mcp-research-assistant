"""极简 Skills 加载器。

支持两种接入模式：
  A. 全量模式  skills_prompt(full=True)  → 正文全拼进 system prompt（1 个技能时最优）
  B. 按需模式  skills_prompt()           → 只拼 name + description；
                                          模型需要时调 load_skill(name) 读正文

判据：技能正文总长 < 1500 token 用 A；超过或技能数 > 2 用 B。
"""
import sys
from pathlib import Path


SKILL_DIR = Path(__file__).resolve().parent/"skills"

def _parse_front(text:str) -> tuple[dict[str,str],str]:

    if not text.startswith("---"):
        return {},text.strip()
    parts = text.split("---",2)
    if len(parts) < 3:
        return {},text.strip()
    meta: dict[str,str] = {}
    for line in parts[1].splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        key,_,val = line.partition(":")
        meta[key.strip()] = val.strip()
    return meta,parts[2].strip()

def list_skills() -> list[dict]:

    out:list[dict] = []
    if not SKILL_DIR.exists():
        return out
    for md in sorted(SKILL_DIR.glob("*/SKILL.md")):
        meta,body = _parse_front(md.read_text(encoding="utf-8"))
        meta["path"] = str(md)
        meta["chars"] = len(body)
        out.append(meta)
    return out

def load_skills(name:str) -> str|None:

    for md in SKILL_DIR.glob("*/SKILL.md"):
        meta,body = _parse_front(md.read_text(encoding="utf-8"))
        if meta.get("name") == name:
            return body
    return None

def skills_prompt(*,full:bool=False) -> str:

    items = list_skills()
    if not items:
        return ""
    if full:
        blocks = []
        for it in items:
            body = load_skills(it.get("name","")) or ""
            blocks.append(body)
        return "\n\n".join(blocks)

    lines = ["可用技能(判断相关后可用 load_skill 工具读全文) : "]
    for it in items:
        lines.append(f"- {it.get('name','?')}:{it.get('description','')}")
    return "\n".join(lines)


def _selftest() -> int:
    fails = 0

    def check(no:int,name:str,ok:bool,detail:object="") -> None:
        nonlocal fails
        if not ok:
            fails += 1
        print(f"[{no}] {'PASS' if ok else 'FAIL'} {name} | {detail}")

    items = list_skills()
    check(1,"发现技能",len(items) >= 1,f"{len(items)} 个")
    if not items:
        print("\n结果:失败")
        return 1

    it = items[0]
    check(2,"frontmatter 有 name",bool(it.get("name")),it.get("name",""))
    check(3,"frontmatter 有 description",bool(it.get("description")),it.get("description","")[:40])

    body = load_skills(it["name"])
    check(4,"能读正文",bool(body),f"{len(body or '')} 字")

    # 关键：frontmatter 不能被算进正文（否则会重复拼进 prompt）
    check(5,"正文不含 frontmatter",
          bool(body) and not body.startswith("---") and "name:" not in (body or "")[:20],
          repr((body or "")[:20]))

    check(6, "full 模式比清单长",
          len(skills_prompt(full=True)) > len(skills_prompt(full=False)),
          f"{len(skills_prompt(full=True))} > {len(skills_prompt(full=False))}")

    check(7, "未知技能返回 None", load_skills("no_such_skill") is None, None)

    print(f"\n结果:{'全部通过' if fails == 0 else f'{fails} 项失败'}")
    return 0 if fails == 0 else 1

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8",errors="replace")
    raise SystemExit(_selftest())




























