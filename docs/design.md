# fanchor 设计说明

这份文档展开 `README.md` 里没有细说的设计：代码怎么分层、一次生成经过哪些环节、
「单一真源」靠什么机制守住、模型通道的边界画在哪、门禁拦的是哪一类错误。
上手步骤与功能清单留在 README，这里只谈结构上的取舍。

## 分层

四层，依赖单向朝下，没有环：

- **`web/`** 前端，原生 JS/CSS，源码直出。持有两样东西：Key（`localStorage`）与历史（IndexedDB）。
- **`server/`** FastAPI，纯计算、零存储。负责 HTTP 契约、三段式编排、Key 转发。
- **`engine/`** 确定性引擎：草稿校验、题目编号、时间表、Markdown 与 PDF 全在这里推导。
- **`data/<lang>/`** 语言数据：`profile.json` 加题库，是唯一的内容来源。

```mermaid
flowchart TB
    subgraph Browser["浏览器 · 原生 JS，无构建"]
        UI["index.html + app.js"]
        IDB[("IndexedDB<br/>本机历史")]
        LS["localStorage<br/>使用者自己的 Key"]
        UI --- IDB
        UI --- LS
    end

    subgraph Server["server/ · 纯计算，零存储"]
        API["app.py<br/>HTTP 端点 + 安全头"]
        GEN["generate.py<br/>三段式编排"]
        LLM["llm.py<br/>通道与出站守卫"]
        API --> GEN
        GEN --> LLM
    end

    subgraph Engine["engine/ · 确定性引擎"]
        SKILL["corner_skill.py<br/>intake 状态机 + 简报"]
        DRAFT["draft.py<br/>草稿契约"]
        RENDER["render.py<br/>题库 + Markdown"]
        CPDF["corner_pdf.py<br/>朗读版 PDF"]
        DRAFT --> RENDER
        RENDER --> CPDF
    end

    DATA[("data/ 各语言<br/>配置 + 题库")]
    UP["OpenAI 兼容端点"]

    UI -->|"JSON over HTTP"| API
    API -->|"答题 / 简报"| SKILL
    API -->|"草稿"| DRAFT
    API -->|"md"| CPDF
    GEN -->|"草稿 JSON"| DRAFT
    DATA --> RENDER
    LLM -->|"提示词"| UP
    UP -->|"草稿 JSON"| LLM
```

一条边界值得单独记住：**稿子的文字只能由 `engine/` 推导**。服务端不拼字符串，前端不换算编号，
模型只交结构化字段。所以「格式不对」是引擎里的一个 bug，可以被测试复现；
「内容不好」才是模型的问题。

## 目录结构

```text
fanchor/
├── engine/          引擎主源：七份 corner_*.py + profile.py
│   ├── corner_config.py    配置解析 / 校验 / intake 状态机（单一事实来源）
│   ├── corner_memory.py    运行期记忆：上次的城市 / 场馆 / 水平（包外落盘）
│   ├── corner_brief.py     简报排版（answers → 一页 Markdown）
│   ├── corner_bank.py      题库：校验 / 骨架 / dump / verify
│   ├── corner_audit.py     包自检：身份 / 文档 ↔ 配置 / 引用 / 题库
│   ├── corner_skill.py     intake 会话与自检（技能包入口）
│   ├── draft.py            草稿契约（模型只出这份 JSON）
│   ├── prompt.py           三段式提示词（大纲 / 单部分 / 生词表）
│   ├── render.py           草稿 → 题库 → Markdown（出稿前自检）
│   ├── sample.py           联调样例：从题库反推草稿（不调模型）
│   └── corner_pdf.py       朗读版 PDF（render_pdf_text 可直接吃字符串）
├── data/
│   ├── draft.schema.v2.json  草稿契约（各语言共用）
│   ├── en/                 profile.json + assets/（配置、题库、schema）
│   ├── fr/                 同上
│   └── es/                 同上
├── server/
│   ├── app.py              FastAPI：intake / 简报 / 生成 / 渲染 / PDF（零存储）
│   ├── llm.py              模型通道：BYOK + 可选的站方通道（OpenAI 兼容 SSE）
│   └── generate.py         三段式生成：骨架 → 逐部分 → 生词表
├── web/                    前端（原生 JS/CSS，源码直出）
│   ├── index.html          入口，引用 /app.js 与 /style.css
│   ├── app.js              前端逻辑
│   ├── history.js          本机历史：IndexedDB
│   └── style.css           样式
├── .oxfmtrc.json           前端格式化规则（oxfmt 读）
├── .oxlintrc.json          前端静态检查规则（oxlint 读）
├── run.py                  发布入口：读 $PORT、绑 0.0.0.0
├── .github/workflows/verify.yml  CI：干净环境重跑闸门（--strict）
├── tests/                  引擎回归 + HTTP 冒烟（unittest）
│   └── js/                 本机历史的 node 测试（node --test，不走 npm）
├── fanchor-english/        技能包（引擎由 sync 同步）
├── fanchor-french/         同上
├── fanchor-spanish/        同上
├── assets/                 schema 主源（仅两份 JSON Schema，无引擎副本）
└── tools/
    ├── build_packages.py   主源 → 各包 scripts/ + assets/（默认不覆盖，检出差异即退出）
    ├── sync_core.py        主源 → 各包 scripts/（--check 拦漂移）
    ├── parity_check.py     语言包一致性：SKILL.md 节骨架 / 主源配置形状
    ├── deps_check.py       代码 import ↔ pyproject 声明是否对得上
    └── verify_all.py       一键闸门：上面这些 + 测试 + ruff / ty / oxlint / oxfmt / rumdl / 行尾 / 表格
```

## 单一真源

`engine/` 是唯一可编辑的引擎副本，`data/<lang>/` 是唯一的语言数据，
根 `assets/*.schema.v1.json` 是唯一可编辑的编辑器 schema。技能包里那三份 `scripts/`
与 `assets/`（以及 `data/<lang>/assets/` 里的 schema 副本）是**同步产物**，改它们
等于改副本，下次同步就被覆盖。三层同名目录各有分工：根 `assets/` 只放 schema 主源，
`data/<lang>/assets/` 放语言数据与 schema 中转，`<包>/assets/` 是分发形态。

```mermaid
flowchart LR
    subgraph SOURCE["主源（唯一可编辑）"]
        E["engine/"]
        C["assets/"]
        D["data/&lt;lang&gt;/assets<br/>配置 + 题库"]
    end
    E -->|"同步"| S["&lt;包&gt;/scripts<br/>逐字节相同"]
    C -->|"同步"| D
    D -->|"同步"| A["&lt;包&gt;/assets<br/>逐字节相同"]
    S --> CHK{"sync_core.py --check<br/>逐字节比对"}
    A --> CHK
    CHK -->|"一致"| OK["闸门放行"]
    CHK -->|"漂移"| BAD["红灯：副本被改过，或忘了同步"]
```

语言数据也要同步，是因为它**被两处读**：Web 服务从 `data/<lang>/assets` 读配置与题库，
技能包从 `<包>/assets` 读（`default_profile()` 把 root 指到包根）。两份内容不同步，就是
同一份配置有两个版本，而各自的审计只看自己那一份 —— 全绿，却在说两套话。闸门以前对
这一跳完全没有检查，只有人记得。

```bash
python tools/sync_core.py            # 主源 → 三个技能包
python tools/sync_core.py --check    # 只比对，不写盘
python tools/parity_check.py         # 手写文档骨架与主源配置形状（不查生成物）
python tools/verify_all.py           # 全部门禁，末尾给摘要（uv run python … 亦可）
```

语言身份（包名、语言键、配置名、考试家族、PDF 页眉）只允许落在各包的 `scripts/identity.py`；
Web 端由 `data/<lang>/profile.json` 提供，同一个进程可同时服务多门语言。

副本之间的比对是**逐字节**的，所以「同一份代码」必须连行尾也对齐：四份 schema
共用同一个 blob，检出到任何平台结果都一致。放宽成「忽略行尾」会让这条约定名存实亡 ——
下次真的漂移时，检查也就不报了。

## 生成管线

一次生成分三段问模型（骨架 → 逐部分题目 → 生词表），**每段最多问两次**：首次输出不合格，
就把坏输出连同错误一起回传，第二次仍失败才放弃。通道是 OpenAI 兼容的
`/chat/completions`。

```mermaid
sequenceDiagram
    autonumber
    participant B as 浏览器
    participant S as server/
    participant L as 模型端点
    B->>S: POST /api/brief（intake 答案）
    S-->>B: 简报 Markdown
    B->>S: POST /api/generate（简报 + llm 块）
    S->>L: 提示词：骨架
    L-->>S: outline JSON
    loop 每个部分
        S->>L: 提示词：单部分
        L-->>S: 题目 JSON
        Note over S: 不合格时回传坏输出，重试一次
    end
    S->>L: 提示词：生词表
    L-->>S: 词表 JSON
    S->>S: validate_bank_dict + verify_md_text
    S-->>B: 题库 + Markdown + 统计
    B->>S: POST /api/pdf（md）
    S-->>B: PDF 字节，或 503 / 422
```

边界很清楚：**模型只产出 `data/draft.schema.v2.json` 那种结构化草稿**（题文、CEFR、提示词），
题号、计数、等级前缀、时间表与 Markdown 全部由引擎推导。所以「模型写歪了」只会体现为
字段级错误，`/api/render` 会回 422 并带 `errors[]`，前端可以原样丢回模型重试 ——
不会产出一份打不开的稿子。

渲染器出稿前自跑两道闸门（题库校验 + md 文本校验），不带病出稿；契约错误 `DraftError`
（422 `draft_invalid`，可回传模型）与渲染故障 `RenderError` 分开，前者是「模型的问题」，
后者是「我们的 bug」，混在一起就没法判该重试还是该改代码。

### 骨架先验，再出题

骨架是整条链路的岔路口，所以它的校验**必须在第一次之后、第二次之前**发生：

- `parts` 必须是**对象数组**。模型偶尔回 `"parts": ["Intro", "Body", "Close"]`；以前直接
  `.get("label")`，`str.get` 一炸就是 500，前端连「再试一次」的理由都拿不到；
- 段数必须等于档案里声明的那一份：圆桌 `corner_parts`（三段）、实地 `stations`
  （五站）。少了不等同于「短一点」—— 让全篇题目都生成完再在 `/api/render` 拦下来，
  是四五次白烧的调用。稿件类型由**配置**决定（`field_visit.applies_to`），模型只有
  声明 `drill` 时才作数：否则一份「超市购物」会被悄悄写成 30 题围坐稿。

两者都归到 `llm_bad_outline`，并进可重试集合：坏输出连同原因回传一次，第二次仍不合格才放弃。

### 总时限

一次生成是 5–7 次连续调用（圆桌 3 部分约 5 次；实地稿按 5 站逐站问，约 7 次），
单次超时 180 s 乘起来能到半小时 —— 而浏览器里那个人等不了，
也分不清「慢」和「卡死」。所以整条链路有一个**总预算**（`FANCHOR_LLM_DEADLINE`，默认
240 s）：每次调用前看剩余预算，并把单次超时**钳到剩余量**，超了就抛 `llm_timeout`。
只设单次超时管不到这件事：每次都没超时，合起来照样能跑半小时。

前端另有一条退路：生成时按钮旁边会出现「取消」，走 `AbortController` 断开请求
（服务端那边的调用仍会跑到自己的时限，但人不必一直盯着转圈）。

## Web 接口

没有登录，接口也不设门，**也没有身份**：服务端不认识人，每个请求都是匿名的。
历史记录不进服务端，存在浏览器的 IndexedDB 里。

| 方法 | 路径                | 说明                                                                              |
| ---- | ------------------- | --------------------------------------------------------------------------------- |
| GET  | `/healthz`          | 探活，返回版本与可用语言                                                          |
| GET  | `/api/profiles`     | 语言清单（名称、考试体系、场地）                                                  |
| GET  | `/api/capabilities` | 站方有没有配通道、是否支持 BYOK；前端据此决定按钮文案                             |
| POST | `/api/answer`       | 提交同屏多题，返回下一轮题；`submits=[]` 只取题                                   |
| POST | `/api/brief`        | intake 完成后返回简报 Markdown                                                    |
| GET  | `/api/draft/schema` | 草稿 JSON Schema（**对外**：给自建前端 / curl，本站前端不调用）                   |
| POST | `/api/prompt`       | 取提示词 `stage=outline / part / vocab`（**对外**，同上）                         |
| POST | `/api/generate`     | 简报 → 模型草稿 → 题库 + Markdown；可带 `llm` 块自带 Key；并发满了 429 `llm_busy` |
| POST | `/api/render`       | 草稿 → 题库 + Markdown + 统计（出稿前跑题库与 md 双闸门）                         |
| POST | `/api/pdf`          | Markdown → PDF；`typst` 缺失时返回 503 并提示改用浏览器打印                       |
| POST | `/api/mock`         | 联调样例：从已有题库反推草稿，响应带 `mock=true`                                  |

服务端**纯计算、零存储**：不存会话、不写记忆、不留历史。答题状态由前端每次带来，
生成的脚本由前端存进 IndexedDB；**Key 也不落盘**，只在一次生成请求的内存里过一遍。

`/api/history*` 这类路径是**故意不存在**的，测试会断言它们返回 404。删掉的东西要有守卫，
否则下次「顺手加个云同步」就悄悄把零存储的约定破掉了。

`/api/prompt` 与 `/api/draft/schema` 是**对外契约**，本站前端一次都不调用（生成走
`/api/generate`，草稿由服务端自己组装）。留着是因为「用自己的模型、自己的界面拼一份草稿」
需要这两样东西，而它们本身只是 `engine/prompt.py` 的薄壳，不会单独漂移。

## 模型通道

### 谁付钱：BYOK

额度算在**使用者**头上，不是部署者：页面上「模型」里填自己的 Key（DeepSeek / Kimi /
OpenRouter / 任何 OpenAI 兼容端点），生成时随请求带上：

```json
POST /api/generate
{"lang": "fr", "answers": {…},
 "llm": {"base_url": "https://api.deepseek.com/v1",
         "api_key": "sk-…", "model": "deepseek-chat"}}
```

- Key 只存在浏览器 `localStorage["fanchor.llm"]`；服务端收到后转手发给模型服务，
  **不落盘、不写日志、不进响应**（`LlmSettings.api_key` 的 `repr` 被关掉，防止异常回溯
  把它打出来）。
- 三项缺一项、或 `base_url` 不是 http(s)，当场 400，不拿半套去请求。
- 上游的**错误响应体不回显**给浏览器，只写服务端日志（并先抹掉 Key）：那段文本里常常
  带着上游的内部主机名，而错误信息是原样送到前端的。
- 服务商回 401/403 → `llm_auth`，前端提示「检查 Key、余额与模型名」，不会说成服务故障。
- 通道类错误（401、连不上、超时、上游 5xx）**不重试**；只有模型输出不合格（坏 JSON、
  截断、空、骨架结构不对）才回传重试一次 —— 否则一次 401 要打两遍上游，超时还得等两倍。
- 请求体带 `response_format: {"type": "json_object"}`（DeepSeek / OpenAI / Moonshot
  都认）：模型少了「先说两句再给 JSON」的空间，`llm_bad_json` 重试显著变少 —— 一次重试
  就是一份完整的稿子。老网关不认这个字段时会回 400 并点名字段，服务端**只在这种情况下**
  去掉它重发一次；其余 4xx 一律按失败上报，不拿额度换运气。
- 浏览器直连也能用（实测 DeepSeek / Moonshot / OpenRouter 的预检都放行），但三段式
  编排、题型校验与重试都在服务端，所以走服务端转发一份，逻辑只有一处。

### 出站守卫

`base_url` 由使用者给，请求却由**服务端**发 —— 它等于一条出站通道（SSRF 面）。
所以地址要过一层判定，看的是**解析后的 IP**，不是字符串：

```mermaid
flowchart TD
    A["POST /api/generate 带 llm 块"] --> B{"三项齐全且 base_url 是 http(s)?"}
    B -->|"否"| E1["400：三项没填全<br/>或 base_url 协议不对"]
    B -->|"是"| C{"解析后的 IP 属于哪里?"}
    C -->|"链路本地 169.254/16"| E2["400 llm_bad_base_url<br/>任何模式都拒绝"]
    C -->|"环回 / 私网"| D{"FANCHOR_LLM_ALLOW_PRIVATE=1?"}
    D -->|"否"| E2
    D -->|"是"| F["转发给上游"]
    C -->|"公网"| F
    F --> R{"上游怎么回?"}
    R -->|"200"| J["取 JSON 草稿"]
    R -->|"401 / 403"| AUTH["llm_auth：查 Key、余额、模型名"]
    R -->|"超时 / 连不上 / 5xx"| DOWN["llm_timeout · llm_unreachable<br/>llm_http_error：不重试"]
    J --> V{"契约校验通过?"}
    V -->|"否"| RT["回传坏输出重试一次<br/>llm_bad_json / truncated / empty<br/>llm_bad_outline"]
    V -->|"是"| DONE["出稿"]
```

判定看解析后的 IP，所以 `127.0.0.1.nip.io` 这类解析到内网的域名一样过不去。
要连本机的 Ollama / vLLM，由部署者设 `FANCHOR_LLM_ALLOW_PRIVATE=1`（链路本地仍然拒绝）：
「我知道自己在连内网」必须是部署者的决定，不能由请求方一句话解锁。

### 并发闸：别让生成把线程池占满

`/api/generate` 是同步端点，跑在 anyio 的线程池里（默认 40 个槽），**和其他所有接口
共用**。一次生成最长要几分钟，放任它占槽，「答题 / 简报 / PDF」会跟着一起排队。

实测过一次：起一个每请求睡 12 s 的假上游，然后并发打 45 个生成请求 ——

| 场景              | `/api/profiles` 延迟 |
| ----------------- | -------------------- |
| 空闲              | 25 ms                |
| 45 个并发生成在跑 | 10 005 ms            |

45 个里 40 个在 12 s 返回、5 个在 24 s 返回：漏斗正好卡在 40，就是线程池的槽位数。

所以生成单独有一道闸（`FANCHOR_LLM_CONCURRENCY`，默认 3）：**拿不到槽立刻 429
`llm_busy`**，带 `Retry-After: 20`，而不是让请求在队列里烂着 —— 排队比拒绝更糟，
用户看到的是转圈，线程池却已经被占住。槽位在 `finally` 里释放，失败路径也一样。

### 站方通道（可选）

部署者也可以用环境变量提供一条公共通道，给不想填 Key 的人用：

```bash
export FANCHOR_LLM_BASE_URL=https://api.example.com/v1
export FANCHOR_LLM_API_KEY=sk-...
export FANCHOR_LLM_MODEL=some-model
# 可选，默认 180 秒
export FANCHOR_LLM_TIMEOUT=180
# 可选：允许「自带 Key」指向内网（本机 Ollama 之类），默认只放公网
export FANCHOR_LLM_ALLOW_PRIVATE=1
# 可选：同时进行的生成数（1–16，默认 3）；调大之前先想清线程池还剩几个槽给快请求
export FANCHOR_LLM_CONCURRENCY=3
# 可选：整次生成的总预算（秒，默认 240），超了抛 llm_timeout
export FANCHOR_LLM_DEADLINE=240
```

两条通道的优先级：请求体里的 `llm` 块（BYOK）优先，环境变量兜底。都缺时
`/api/generate` 返回 503 `llm_unavailable`，前端明说「当前只能用样例走通」并给按钮 ——
不会静默换成样例糊弄过去。站方通道存在时按钮会写明「站方额度」，
不会把部署者的额度伪装成使用者的。

## 访问控制：链接即入口

没有账号、没有邀请码、没有第三方登录。拿到链接就能用；平台层的分享码
（`?sharecode=…`）是唯一的门，由 WorkBuddy 管，代码里关不掉也不该关。

身份这个概念已经从服务端删掉了：没有 uid、没有会话表、没有 `Set-Cookie`。之前那套
「浏览器生成随机 id、服务端按字符串比对」的弱身份，随着历史搬进浏览器一起废弃 ——
既然没有服务端数据需要隔离，身份就没有存在的理由。

- 谁拿到链接谁就能用，用多少算自己填的 Key 的账。
- 老的邀请码早删了：`data/team-codes.json`、`FANCHOR_TEAM_CODES`、`FANCHOR_SECRET`
  都不再读取。

安全头是硬要求，不是加分项：CSP `default-src 'self' blob:`、`script-src 'self'`、
`frame-ancestors 'none'`、`object-src 'none'`，加上 `Referrer-Policy: no-referrer`、
`nosniff`、`X-Frame-Options: DENY`，由 `server/app.py` 的中间件统一下发。
代价是**页面里不许有内联 `onclick=`** —— `script-src 'self'` 会让它静默失效，测试会拦。
之所以这么严：Key 就存在 `localStorage` 里，一次注入等于 Key 被读走。

## 历史记录：只在这台浏览器里

生成完自动存一条，落在 **IndexedDB**（库 `fanchor.history`，表 `runs`），读写都在
`web/history.js` 里。服务端不参与，因此也不存在「发布之后历史没了」这回事。

- 列表只带元信息（标题、时间、题数、时长），正文按 id 单独取，避免一次读几十 MB。
- 回放页可以直接重新下载 Markdown / PDF；PDF 仍走 `POST /api/pdf`（本地 md 发给服务端排版）。
- 换浏览器 / 清站点数据 = 换个人，旧记录不会跟过来。这是「服务端零存储」的代价，
  界面上写明了。
- 浏览器不给存储（隐私模式、配额用尽）时，提示是「历史没存上：…」，答题与生成照常。
- 想多设备共享，需要另加同步层（云库或导出文件）；现在没有，也不假装有。

这段逻辑不靠浏览器验：`tests/js/` 用一个假 `indexedDB` 直接跑真模块，命令是
`node --test tests/js/history.test.mjs`，闸门里是「本机历史」一步。它同样不需要 npm ——
用系统 node，缺了就跳过。

## 运行期状态

技能包的「上次选择」写在包外，默认 `~/.workbuddy/fanchor-state/`，可用
`CORNER_STATE_DIR` 覆盖。Web 端**不写任何东西**：记忆随请求进出，历史存在浏览器
的 IndexedDB，服务端连一个数据目录都不需要。**模型 Key 不落盘**，无论是使用者的
（BYOK）还是部署者的（环境变量）。

## 技能包自检与 PDF 双通道

```bash
cd fanchor-english                          # 或 fanchor-french / fanchor-spanish
python scripts/corner_config.py           # 加载并校验 assets/*-corner-config.json
python scripts/corner_bank.py check       # 校验 assets/questions/ 下全部题库
python scripts/corner_audit.py            # schema / 身份 / 文档 ↔ 配置 / 纯度
python scripts/corner_skill.py selftest   # intake 状态机自检
```

`corner_pdf.py` 的朗读版 PDF 走两条通道：PyPI `typst` 包（自带二进制，已写进
`pyproject.toml` 的依赖）优先，PATH 上的 `typst` CLI 兜底。失败分两种：

- **两条通道都缺** → 503 `pdf_unavailable`，能力缺失，前端提示改用浏览器打印。
- **稿件自己编不出来** → 422 `pdf_invalid`，要改的是 md，不是环境。

分开的理由很实际：合成一个错误码，提示必然指错方向 —— 环境没问题的人去重装 typst，
写得有问题的人以为环境坏了。两种都不影响 md，md 永远可以先拿走。

## 门禁与 CI

语言包不再把引擎与数据各存三份副本：`fanchor-<lang>/scripts/`（引擎 8 个文件）与
`fanchor-<lang>/assets/`（配置、题库、schema）全部是 `tools/build_packages.py` 的产物，
只有 `scripts/identity.py` 是每包手写的身份文件。判定依据是实测——按 `sync_core` 的规则
重建出的 52 个文件与仓库现状**逐字节相同、零差异**，所以副本承载的独有信息为 0。
`tools/verify_all.py` 的第一步负责物化，因此干净 clone 只要跑闸门就能自愈；
`build_packages.py` 默认**不覆盖**与主源不同的已有文件（那意味着有人直接改了生成物），
需要以主源为准时显式 `--force`。

`tools/verify_all.py` 是唯一的入口（29 步）：

```mermaid
flowchart TB
    G["uv run python tools/verify_all.py"]
    G --> A["构建与一致性<br/>build_packages · sync_core --check · parity_check"]
    G --> B["三包 × 4<br/>配置 · 题库 · 审计 · 自检"]
    G --> C["代码质量<br/>执行位 · ruff check · ruff format · ty"]
    G --> D["依赖与前端<br/>deps_check · oxlint · oxfmt"]
    G --> E["测试与文档<br/>Web 自检 · 本机历史 · rumdl · 行尾 · 表格"]
    A --> R{"任一失败?"}
    B --> R
    C --> R
    D --> R
    E --> R
    R -->|"是"| RED["红灯：摘要列出失败步骤"]
    R -->|"否"| GREEN["绿灯：29/29"]
    CI["GitHub Actions<br/>verify.yml --strict"] -.->|"缺工具也算失败"| G
```

本机缺某个工具时那一步标 `—` 跳过、不红灯 —— 但 CI 不能这样：少装一个工具，闸门悄悄
变短却仍报绿，比直接红更危险。所以 `.github/workflows/verify.yml` 用 `--strict` 跑，
并且在干净环境里自己装**钉住版本**的 oxlint / oxfmt / ruff / ty / rumdl。

`--strict` 有个盲区值得记住：它拦「跳过」，拦不到「没被加进步骤表」。行尾与两个表格
步骤原先挂在 `.workbuddy/tools/`（gitignore），CI 里那些文件不存在，于是整个步骤根本
没被构造出来 —— 闸门在 CI 上悄悄只有 24 步，还报绿。现在 `eolcheck.py` / `tablecheck.py`
已纳入 `tools/`，三个文档类步骤无条件加入，本地与 CI 都是 29 步。

这一步的意义只有一条：拦住「本机绿、线上炸」。上次 `target-version` 写成 `py314`
就是这样漏过去的 —— Windows 上看不见的问题（文件执行位、行尾差异、PEP 758 语法压缩），
只有 Linux 跑一遍才现形。

执行位是其中唯一已经「补上本地检查」的一类。ruff 的 EXE001 只在 Linux 报，Windows 上
`git status` 也看不见模式变化，于是 `git add -A` 抹掉执行位这件事连着发生两次，每次都靠
CI 才发现。现在 `tools/execbit.py` 直接读索引模式（`git ls-files -s`），两个平台结论一致；
`--fix` 走 `git update-index --chmod=+x`，只改索引、不动 blob，提交出来是纯模式变更。
行尾差异没有这个待遇，仍只能靠 Linux 暴露。

## 工程约定：依赖、版本与发布

### 依赖只有一个来源

后端依赖由 **uv** 管：`pyproject.toml` 是唯一输入，`uv.lock` 钉死版本，`.venv/` 在仓库内。
依赖只有这一个来源（`uv.lock` 是它的解析结果），**没有 `requirements.txt`**。

```bash
uv add <pkg>                        # 或手改 pyproject.toml 后 uv lock
uv run python tools/deps_check.py   # 代码 import ↔ 声明表是否对得上（闸门也会跑）
```

发布沙箱里只跑 pip（没有 uv），所以部署命令是 `pip install .`。这是仓库里唯一被允许照抄
pip 的地方 —— 它陈述的是沙箱的既有约束，不是给开发者的建议；本仓一切安装与运行命令仍
按上面的 uv 写法。项目按 PEP 517 构建一个不含代码的空 wheel，`Requires-Dist` 带走全部
依赖，代码仍从仓库目录直接跑（`python run.py`）。

> `[tool.setuptools] packages = []` 是刻意的，不要改成自动发现：仓库根有 `engine/`
> `server/` `tools/` 多个顶层目录，自动发现会报错；即便猜对，把代码装进 site-packages
> 也会让 `run.py` 的 `Path(__file__).parent.parent` 找不到 `web/` 与 `data/`。

### 前端：源码直出，没有构建

前端**没有构建步骤、也没有 npm 依赖**：`web/index.html` 由 FastAPI 直接返回，同目录下
的另三个文件挂到根路径静态托管。风格与静态问题交给系统里的两个工具 —— `oxfmt` 统一
`web/` 下四个文件的风格，
`oxlint` 查正确性问题。两个都**不在仓库里装**，闸门里对应「前端静态检查」与「前端格式」
两步；本机没装时那两步标 `—` 跳过，不会误报成失败。

`.oxlintrc.json` 把 correctness 提成 error 并配 `--deny-warnings`：oxlint 默认只把 findings
记为警告，退出码仍是 0，不这样设闸门等于没设。

仓库里没有 `web/dist`，也不该有 —— 部署工具上传时排除构建产物，那个目录永远传不上去。

### 视觉系统：编辑部印刷品

站点的视觉方向是**一张为语言角排好的节目单**，不是后台面板：暖纸底、墨黑宋体大标题、
发丝规则线、条目带 folio 编号，唯一的强调色只留给关键动作。记忆点是首屏那条
通栏墨线右端骑着的「十席环」印记；背景只留暖纸底与两层极淡的色彩晕染，不再放
贯穿全屏的装饰线与圆环。

- **字体只用本机已装的字面**：思源宋体 / Noto Serif SC / Songti 做展示，Noto Sans SC /
  PingFang 做正文，Cascadia Mono 做数据与稿件。CSP 是 `default-src 'self'`，
  外链字体与 CDN 一律加载不了 —— 想换字体得把字体文件放进仓库并自托管。
- **令牌集中在 `:root`**：纸墨三档（`--paper` / `--paper-lift` / `--paper-sink`）、
  三档线（其中 `--line-control` 是控件边框，必须 ≥3:1）、1.25 比例的模块化字阶、
  4→84px 的间距梯度、560ms 的入场时长。强调色按语言切换（朱红 / 群青 / 赭红 / 松绿），
  这是这门应用唯一的内容维度，切换它应该看得见。
- **中文标题要 `word-break: keep-all`**：浏览器默认「字字可断」，大标题会被切成
  「准备 / 成」这种碎行；keep-all 只在标点与空格处换行，真放不下时由 `overflow-wrap`
  兜底。
- **动效只有一次编排**：`.app > *` 按 70ms 阶梯入场，标题区内部再错峰一层；降级由
  `prefers-reduced-motion` 统一关掉，不靠 JS 判断。
- **打印样式是需求不是彩蛋**：产物本来就是拿去朗读的纸，`@media print` 会去掉全部
  站点外壳，只留稿件正文。

两个只在真机上看得到、靠代码读不出来的坑：`.opt` 的真输入框是 1px 透明元素，
键盘焦点必须用 `:has(input:focus-visible)` 画到整张选项卡上；`replaceChildren` 会把
`null` 当字符串插进 DOM，条件节点必须先过滤掉（简报与结果页各修过一次）。

### Python 版本：一条线，不留双轨

**Python 统一在 3.11 线上，本地与线上同一条线。** 发布沙箱的运行时是 CPython 3.11.1
（部署日志里解释器路径为 `/root/.pyenv/versions/3.11.1/`），所以 `.python-version`、
`requires-python = ">=3.11"` 与 ruff 的 `target-version = "py311"` 三者对齐，不留双轨。

`.python-version` 写的是 `3.11` 而不是 `3.11.1`：uv 会挑本机最新的 3.11.x（当前 3.11.18），
补丁级差异不引入新语法，真正拦兼容问题的是 `target-version`。把它写成 `py314` 的后果很具体：
`ruff format` 会按 PEP 758 把 `except (A, B):` 压成 `except A, B:` —— 本机全绿，沙箱一启动
就 `SyntaxError`。`target-version` 描述的是**最低支持的运行环境**，不是本地解释器版本。

### 发布入口

发布环境只有一条约束：**单端口、监听 `$PORT`、绑定 `0.0.0.0`**，`run.py` 已经代劳：

```bash
PORT=8000 python run.py        # 等价于 uvicorn … --host 0.0.0.0 --port $PORT
```
