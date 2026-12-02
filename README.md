# 智能研究助手 · MCP + 原生工具调用

一个**不编造答案**的研究助手。模型只输出 `tool_calls`，执行发生在本地；
工具通过 MCP 协议上线；所有写操作与网络出站都要穿过代码层的四道闸。

```
用户提问 → MCPHub 发现工具 → 模型决定调哪个 → 本地执行 → 观察结果回填 → 循环 → 作答
                                        ↑                                    │
                                        └──── 四道闸:准入/校验/额度/审计 ────┘
```

## 快速开始

```bash
uv sync                                # 安装依赖
cp .env.example .env                   # 填入 DEEPSEEK_API_KEY
python _seed_docs.py                   # 生成 3 篇示例文档
python research_agent.py               # 跑 6 项自检
python research_agent.py "BM25 和纯向量检索有什么区别？"
```

## 实测：四个典型场景

全部数据来自 `traces/trace.jsonl` 的真实运行记录。

| 场景 | 步数 | 工具 | prompt | 缓存命中 | 耗时 | 结果 |
|---|---|---|---|---|---|---|
| 检索型问题（BM25 vs 向量） | 3 | 2 | 2941 | 2304（78.3%） | 3.28s | 命中文档并作答 |
| **问文档里没有的**（食堂几点开门） | 2 | 1 | 1542 | 1152（74.7%） | 2.00s | **明确说"文档中没有"** |
| 写操作被拦（未授权 `save_note`） | 2 | 1 | 1630 | 1152（70.7%） | 3.05s | 拦截 → 转而向用户确认 |
| 写操作放行（`allow_write=True`） | 2 | 1 | 1615 | 1152（71.3%） | 2.84s | 写入 `notes/` 并记录审计 |

**第二行是设计目标**：语料里没有的答案，它不猜。"不知道"和"答错了"在
检索类应用里是两件事，前者可用，后者有害。

## 实测：工具数量 vs prompt token

同一句话、同一个模型，只改传进去的工具列表：

| 工具数 | schema 字符数 | prompt token | 相对 3 工具 |
|---|---|---|---|
| 3（docs） | 1228 | **616** | — |
| 5（人工挑） | 3039 | 1072 | +74% |
| 17（全量） | 8598 | **2380** | **+286%** |

两个结论直接决定架构：

1. **3 步的 run，17 工具比 3 工具多烧约 5300 token。** 工具池不是越大越好。
2. **5 个工具的 schema 比 3 个的大 2.5 倍。** 所以选工具要按 **schema 字节数** 排优先级，
   不是按"工具个数"。这是后面做 Select 的依据。

## 实测：安全闸拦截分布

`logs/tool_audit.jsonl` 累计 89 条记录：

| 闸 | verdict | 条数 | 说明 |
|---|---|---|---|
| `policy` | deny | 41 | 准入失败（未登记 / DANGER / WRITE 未确认） |
| `args` | deny | 25 | 参数校验失败（路径穿越 / 内网地址 / 超长） |
| `quota` | deny | 10 | 额度耗尽 |
| `call` | allow | 13 | 真正执行 |

**三个前置闸只出现 `deny`，执行闸只出现 `allow`** —— 这是审计自洽的判据：
如果某个前置闸里混进了 `allow`，说明那个闸根本没拦住。

## 六个关键设计决策

**1. 工具层永不抛异常，错误一律变成字符串回给模型。**
抛异常会炸掉整个 Agent 循环；而错误字符串会被当作"观察结果"喂回去，
模型下一轮能自己纠正（把 `read_doc` 的 `doc_id` 补上）。

**2. `POLICY` 是 fail-closed：没登记的按 DANGER 处理。**
加新 MCP server 时不会自动获得权限，必须显式登记。
代价是新 server 全部失灵，但正确反应是去补登记，不是把默认值改成放行。

**3. 四道闸的顺序有讲究：准入 → 校验 → 额度 → 审计。**
先判"能不能调"，再判"参数对不对"，再判"够不够用"，最后才记。
顺序反了会浪费额度在注定被拒的调用上。

**4. 被拒绝也必须补一条 `role="tool"` 消息。**
不补下一轮直接 400：`tool_calls must be followed by tool messages`。
对模型来说"被安全策略拒绝"和"工具执行失败"该采取的行动是一样的，
所以走同一条消息路径。

**5. 名字归一化只改一处。**
单 server 模式下模型看到裸名 `search_docs`，多 server 模式下看到 `docs__search_docs`。
`POLICY` 只维护带前缀的一份，`_canonical()` 给裸名补前缀。
另一个选择是维护两份策略 —— 那意味着以后加 server 要同步改两个地方，迟早会漏。

**6. `validate_args` 按参数名分派，不按工具名分派。**
不写 `if full_name.startswith("fetch__")`，而是"任何工具的 `url` 参数都检查"。
加新 server 时一行都不用改。

## 踩坑记录

| 坑 | 现象 | 根因 |
|---|---|---|
| **stdio 下 print 会静音** | 日志一条都不出现，也不报错 | 子进程 stdout 接管道时 `isatty()=False` 走块缓冲；客户端只解析 JSON 行，非 JSON 直接丢弃。日志必须走 `sys.stderr` + `flush()` |
| **`StdioServerParameters.env` 是替换不是追加** | 子进程找不到 `uvx` | 传 dict 会整个替换环境，PATH 没了 |
| **`except:` 空块静默致命** | `SyntaxError: expected an indented block` | 写代码时先留了 `except` 没填内容 |
| **`list[d.keys]` 不报错** | 打印出 `<built-in method keys of dict…>` | `list[x]` 走 `__class_getitem__`，方括号写错永远静默成功。正确的是 `list(d)` |
| **`str.startswith` 判不了路径包含** | `/a/bc` 被误判在 `/a/b` 里 | 路径包含必须 `resolved.parents`，且要 `resolve()` 展开 `..` |
| **十进制 IP 绕过域名黑名单** | `2130706433` = `127.0.0.1` | 平台相关：Windows 解析失败（挡不住但也没放行），Linux 会还原成 `127.0.0.1`。要自己 `IPv4Address(int(host))` 判，不能靠 resolver |
| **代理环境变量毒死请求** | `ConnectError: [WinError 10061]`，报错指向 httpx 内部 | `HTTPS_PROXY` 写进用户级环境变量，代理进程没开 → 国内 API 也走代理。解法：`http_client=httpx.Client(trust_env=False)` |
| **`Get-Content` 默认 GBK 读 UTF-8** | 中文全变乱码，误判文件损坏 | 加 `-Encoding UTF8` |
| **`Path` 不可迭代** | `TypeError: 'WindowsPath' object is not iterable` | 要 `.read_text().splitlines()` |

## 项目结构

```
llm_client.py      154行   模型调用封装；thinking 三态；缓存/token 埋点
research_tools.py  339行   3 个工具（检索/精读/写笔记），永不抛异常
mcp_server.py       70行   MCPServer + 三个薄壳（薄壳为了让 schema 从类型注解自动生成）
mcp_client.py      254行   单 server 客户端；AsyncExitStack 管理子进程生命周期
mcp_hub.py         211行   多 server 聚合；单点失败降级不炸全局
tool_safety.py     389行   四件套：POLICY / validate_args / Quota / Audit + ToolGuard
trace_log.py       393行   JSONL 事件流 + --replay 回放 + 统计视图
research_agent.py  285行   主循环：原生 tool calling + 四道闸 + trace 埋点
```

`tool_safety.py` 自检 **10/10**，`research_agent.py` 自检 **6/6**。

## 已知取舍

- **没有做 Select**：3 个工具时无可省；上面的 token 表是设计依据，17 工具版才值得接。
- **`trust_env=False` 让 `NO_PROXY` 也失效**：既然不走代理，无所谓。换来的是
  同一份代码在 CI / 容器 / 同事机器上行为一致。
- **审计里同一个工具会有两种名字**（`docs__search_docs` 与 `search_docs`）：
  故意的，审计记"模型实际写的名字"。统计时用 `r["tool"].split("__")[-1]` 聚合。
- **域名黑名单不是安全边界**：能被 DNS 重绑定、302 跳转、短链接绕过。
  它只抬高门槛；真正的边界是出口代理 + 网络层 ACL。
- **`save_note` 没有并发保护**：两个 run 同时写同一个标题会互相覆盖。

## 下一步

- [ ] SKILL.md：把"怎么用这套工具"写成模型可读的技能说明
- [ ] `sse_backend.py` + `index.html`：把 `trace.jsonl` 实时推成决策流可视化
- [ ] Dockerfile
- [ ] Select 接进 17 工具版 agent，量出真实省下的 token