# anchor —— 语言角主持台

为「≤10 人、90 分钟」的平等圆桌生成可直接朗读的主持脚本。同一套引擎、同一份配置结构，
服务三门语言：

| 形态      | 语言     | 考试体系              | 入口         |
| --------- | -------- | --------------------- | ------------ |
| `english` | 英语     | CEFR（B1–C2）         | 技能包 + Web |
| `french`  | 法语     | DELF / DALF（B1–C2）  | 技能包 + Web |
| `spanish` | 西班牙语 | DELE / SIELE（B1–C2） | 技能包 + Web |

仓库现在有两种交付形态：

- **Web 应用**（`server/` + `engine/` + `data/`）：团队共用的在线版，选场地、定语法点、
  挑话题，产出简报，后续接云端模型生成脚本。
- **技能包**（`english/`、`french/`、`spanish/`）：原 WorkBuddy 技能形态，用
  `tools/link_skills.py` 链接进宿主技能目录即可用；引擎由 `engine/` 同步过去，保持逐字节相同。

## 本地运行

后端依赖由 **uv** 管：`pyproject.toml` 是唯一输入，`uv.lock` 钉死版本，`.venv/` 在仓库内。
前端**没有构建步骤、也没有 npm 依赖**：源码 `web/src` 由 FastAPI 直接托管，
格式与静态检查交给系统里的 **oxfmt / oxlint**（不往仓库里装工具链）。

```bash
uv sync                 # 建 .venv 并装运行 + dev 依赖（Python 版本见 .python-version）

# 启动；浏览器打开 http://127.0.0.1:8000
uv run python run.py
```

改前端不用重启、也不用构建：刷新页面即可。保存前跑一次 `oxfmt web` 统一风格，
`oxlint web` 看静态问题。

**Python 统一在 3.11 线上，本地与线上同一条线。** 发布沙箱的运行时是 CPython 3.11.1
（部署日志里解释器路径为 `/root/.pyenv/versions/3.11.1/`），所以 `.python-version`、
`requires-python = ">=3.11"` 与 ruff 的 `target-version = "py311"` 三者对齐，不留双轨。

`.python-version` 写的是 `3.11` 而不是 `3.11.1`：uv 会挑本机最新的 3.11.x（当前 3.11.18），
补丁级差异不引入新语法，真正拦兼容问题的是 `target-version`。把它写成 `py314` 的后果很具体：
`ruff format` 会按 PEP 758 把 `except (A, B):` 压成 `except A, B:` —— 本机全绿，沙箱一启动
就 `SyntaxError`。`target-version` 描述的是**最低支持的运行环境**，不是本地解释器版本。

发布环境只有一条约束：**单端口、监听 `$PORT`、绑定 `0.0.0.0`**，`run.py` 已经代劳：

```bash
PORT=8000 python run.py        # 等价于 uvicorn … --host 0.0.0.0 --port $PORT
```

依赖只有 `pyproject.toml` 一个来源（`uv.lock` 是它的解析结果），**没有 `requirements.txt`**。
发布沙箱里只跑 pip，所以部署命令是 `pip install .` —— 项目按 PEP 517 构建一个不含代码的
空 wheel，`Requires-Dist` 带走全部依赖，代码仍从仓库目录直接跑（`python run.py`）。

> `[tool.setuptools] packages = []` 是刻意的，不要改成自动发现：仓库根有 `engine/`
> `server/` `tools/` 多个顶层目录，自动发现会报错；即便猜对，把代码装进 site-packages
> 也会让 `run.py` 的 `Path(__file__).parent.parent` 找不到 `web/` 与 `data/`。

```bash
uv add <pkg>            # 或手改 pyproject.toml 后 uv lock
uv run python tools/deps_check.py   # 代码 import 与声明表是否对得上（闸门也会跑）
```

## 本地用 WorkBuddy 调用

Web 是团队共用形态。如果就在本机用 WorkBuddy 对话来准备语言角，走技能包这一条：两者共用
同一份 `engine/` 与 `data/`，区别只是技能包内带一份同步副本，可以整个目录搬走。

宿主只认 `<技能目录>/<name>/SKILL.md`，且 `name` 必须等于目录名。所以不必复制，把仓库里
的技能包**链接**进去就行（Windows 走 junction，**不需要管理员权限**）：

```bash
uv run python tools/link_skills.py            # 建立链接，默认 ~/.workbuddy/skills
uv run python tools/link_skills.py --check    # 只检查，全部就位才返回 0
uv run python tools/link_skills.py --unlink   # 摘掉，只删链接本身
uv run python tools/link_skills.py --dir DIR  # 换一个技能目录
```

链接指向仓库**工作副本**：`git pull`、或改完 `engine/` 再跑一次 `tools/sync_core.py` 之后，
技能下次调用就是新的，不用重新挂载。这一步改的是本机环境而不是仓库状态，所以不进闸门。

**挂完要重启 WorkBuddy 客户端。** 技能清单在进程内常驻、只在启动时全量扫描一次，新增的
顶层技能目录不会热加载 —— 删 `.skill-list-cache.json` 也没用，进程握着的是内存里那份。

重启后在对话里直接用触发词：

```text
用 english 技能起一个英语角
用 french 技能准备这周的法语角，圆桌、B1、6 人
用 spanish 技能，这周去艺术博物馆
```

技能会一轮多题问清场地、核心语法点、参与者水平与规模（消息里已给全的会跳过），然后产出：

- **主持脚本**：`<包>/docs/<lang>-<topic>.md` —— 圆桌 30 题 3 部分；户外与场馆 5 站、每站 2–3 题。
- **「上次选择」**：`~/.workbuddy/anchor-state/`，可用 `CORNER_STATE_DIR` 覆盖。
- **朗读版 PDF（可选）**：`python scripts/corner_pdf.py docs/en-x.md`，需要 `typst`。

包内 `docs/` 是产物目录，已 gitignore；审计也要求 `docs/<lang>-*.md` 不出现在包里。

## 结构

```text
anchor/
├── engine/          引擎主源：五份 corner_*.py + profile.py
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
│   ├── index.html          入口，引用 /src/app.js 与 /src/style.css
│   └── src/                app.js / style.css / history.js（本机历史：IndexedDB）
├── .oxfmtrc.json           前端格式化规则（oxfmt 读）
├── .oxlintrc.json          前端静态检查规则（oxlint 读）
├── run.py                  发布入口：读 $PORT、绑 0.0.0.0
├── .github/workflows/verify.yml  CI：干净环境重跑闸门（--strict）
├── tests/                  引擎回归 + HTTP 冒烟（unittest）
│   └── js/                 本机历史的 node 测试（node --test，不走 npm）
├── english/                技能包（引擎由 sync 同步）
├── french/                 同上
├── spanish/                同上
├── core/                   schema 主源（两份 JSON Schema，没有引擎副本）
└── tools/
    ├── sync_core.py        主源 → 各包 scripts/（--check 拦漂移）
    ├── parity_check.py     双生包一致性：字节 / 节骨架 / 配置形状
    ├── deps_check.py       代码 import ↔ pyproject 声明是否对得上
    ├── link_skills.py      把技能包链接进宿主技能目录（本机 WorkBuddy 调用）
    └── verify_all.py       一键闸门：上面这些 + 测试 + ruff / ty / oxlint / oxfmt / rumdl / 行尾 / 表格
```

前端没有构建产物、也没有 npm 依赖：`oxfmt` 统一 `web/` 下四个文件的风格，
`oxlint` 查静态问题。两个都是**系统级工具**（不在仓库里装），闸门里对应两步：
「前端静态检查」与「前端格式」；本机没装时那两步标 `—` 跳过，不会误报成失败。
`.oxlintrc.json` 把 correctness 提成 error 并配 `--deny-warnings` ——
oxlint 默认只把 findings 记为警告，退出码仍是 0，不这样设闸门等于没设。

本机历史（IndexedDB）那段逻辑不靠浏览器验：`tests/js/` 用一个假 `indexedDB`
直接跑真模块，命令是 `node --test tests/js/history.test.mjs`，闸门里是「本机历史」
一步。它同样不需要 npm —— 用系统 node，缺了就跳过。

## 单一真源

`engine/` 是唯一可编辑的引擎副本，`data/<lang>/` 是唯一的语言数据，
`core/assets/*.schema.v1.json` 是唯一可编辑的编辑器 schema。改完同步：

```bash
python tools/sync_core.py            # 主源 → 三个技能包
python tools/sync_core.py --check    # 只比对，不写盘
python tools/parity_check.py         # 三包一致性与配置形状
python tools/verify_all.py           # 全部门禁，末尾给摘要（uv run python … 亦可）
```

语言身份（包名、语言键、配置名、考试家族、PDF 页眉）只允许落在各包的 `scripts/identity.py`；
Web 端由 `data/<lang>/profile.json` 提供，同一个进程可同时服务多门语言。

## 闸门与 CI

`tools/verify_all.py` 是唯一的入口（27 步）：同步、三包一致性、每个包各自的配置/题库/
审计/自检、ruff、ty、依赖声明、oxlint、oxfmt、本机历史、单元测试、rumdl、行尾、表格。

本机缺某个工具时那一步标 `—` 跳过、不红灯 —— 但 CI 不能这样：少装一个工具，闸门悄悄
变短却仍报绿，比直接红更危险。所以 `.github/workflows/verify.yml` 用 `--strict` 跑，
并且在干净环境里自己装**钉住版本**的 oxlint / oxfmt / ruff / ty / rumdl。这一步的意义
只有一条：拦住「本机绿、线上炸」—— 上次 `target-version` 写成 py314 就是这样漏过去的。

## Web 接口

没有登录，接口也不设门，**也没有身份**：服务端不认识人，每个请求都是匿名的。
历史记录不进服务端，存在浏览器的 IndexedDB 里。

| 方法   | 路径                  | 说明                                                        |
| ------ | --------------------- | ----------------------------------------------------------- |
| GET    | `/healthz`            | 探活，返回版本与可用语言                                    |
| GET    | `/api/profiles`       | 语言清单（名称、考试体系、场地）                            |
| GET    | `/api/capabilities`   | 站方有没有配通道、是否支持 BYOK；前端据此决定按钮文案       |
| POST   | `/api/answer`         | 提交同屏多题，返回下一轮题；`submits=[]` 只取题             |
| POST   | `/api/brief`          | intake 完成后返回简报 Markdown                              |
| GET    | `/api/draft/schema`   | 草稿 JSON Schema（结构化输出用）                            |
| POST   | `/api/prompt`         | 取提示词：`stage=outline / part / vocab`                    |
| POST   | `/api/generate`       | 简报 → 模型草稿 → 题库 + Markdown；可带 `llm` 块自带 Key    |
| POST   | `/api/render`         | 草稿 → 题库 + Markdown + 统计（出稿前跑题库与 md 双闸门）   |
| POST   | `/api/pdf`            | Markdown → PDF；`typst` 缺失时返回 503 并提示改用浏览器打印 |
| POST   | `/api/mock`           | 联调样例：从已有题库反推草稿，响应带 `mock=true`            |

服务端**纯计算、零存储**：不存会话、不写记忆、不留历史。答题状态由前端每次带来，
生成的脚本由前端存进 IndexedDB；**Key 也不落盘**，只在一次生成请求的内存里过一遍。

生成链路的边界很清楚：**模型只产出 `data/draft.schema.v2.json` 那种结构化草稿**
（题文、CEFR、提示词），题号、计数、等级前缀、时间表与 Markdown 全部由服务端推导。
所以「模型写歪了」只会体现为字段级错误，`/api/render` 会回 422 并带 `errors[]`，
前端可以原样丢回模型重试 —— 不会产出一份打不开的稿子。

## 访问控制：链接即入口

没有账号、没有邀请码、没有第三方登录。拿到链接就能用；平台层的分享码
（`?sharecode=…`）是唯一的门，由 WorkBuddy 管，代码里关不掉也不该关。

身份这个概念已经从服务端删掉了：没有 uid、没有会话表、没有 `Set-Cookie`。之前那套
「浏览器生成随机 id、服务端按字符串比对」的弱身份，随着历史搬进浏览器一起废弃 ——
既然没有服务端数据需要隔离，身份就没有存在的理由。

- 谁拿到链接谁就能用，用多少算自己填的 Key 的账。
- 老的邀请码早删了：`data/team-codes.json`、`ANCHOR_TEAM_CODES`、`ANCHOR_SECRET`
  都不再读取。

## 历史记录：只在这台浏览器里

生成完自动存一条，落在 **IndexedDB**（库 `anchor.history`，表 `runs`），读写都在
`web/src/history.js` 里。服务端不参与，因此也不存在「发布之后历史没了」这回事。

- 列表只带元信息（标题、时间、题数、时长），正文按 id 单独取，避免一次读几十 MB。
- 回放页可以直接重新下载 Markdown / PDF；PDF 仍走 `POST /api/pdf`（本地 md 发给服务端排版）。
- 换浏览器 / 清站点数据 = 换个人，旧记录不会跟过来。这是「服务端零存储」的代价，
  界面上写明了。
- 浏览器不给存储（隐私模式、配额用尽）时，提示是「历史没存上：…」，答题与生成照常。
- 想多设备共享，需要另加同步层（云库或导出文件）；现在没有，也不假装有。

## 模型通道

`/api/generate` 走三段式提示词（骨架 → 逐部分题目 → 生词表），每段最多问两次：
首次输出不合格就把坏输出和错误一起回传，第二次仍失败才放弃。通道是 OpenAI 兼容的
`/chat/completions`。

### 谁付钱：BYOK

额度算在**使用者**头上，不是部署者：页面上「模型」里填自己的 Key（DeepSeek / Kimi /
OpenRouter / 任何 OpenAI 兼容端点），生成时随请求带上：

```json
POST /api/generate
{"lang": "fr", "answers": {…},
 "llm": {"base_url": "https://api.deepseek.com/v1",
         "api_key": "sk-…", "model": "deepseek-chat"}}
```

- Key 只存在浏览器 `localStorage["anchor.llm"]`；服务端收到后转手发给模型服务，
  **不落盘、不写日志、不进响应**（`LlmSettings.api_key` 的 `repr` 被关掉，防止异常回溯
  把它打出来）。
- 三项缺一项、或 `base_url` 不是 http(s)，当场 400，不拿半套去请求。
- 服务商回 401/403 → `llm_auth`，前端提示「检查 Key、余额与模型名」，不会说成服务故障。
- 浏览器直连也能用（实测 DeepSeek / Moonshot / OpenRouter 的预检都放行），但三段式
  编排、题型校验与重试都在服务端，所以走服务端转发一份，逻辑只有一处。

### 站方通道（可选）

部署者也可以用环境变量提供一条公共通道，给不想填 Key 的人用：

```bash
export ANCHOR_LLM_BASE_URL=https://api.example.com/v1
export ANCHOR_LLM_API_KEY=sk-...
export ANCHOR_LLM_MODEL=some-model
# 可选，默认 180 秒
export ANCHOR_LLM_TIMEOUT=180
```

两条都没有时 `/api/generate` 返回 503 `llm_unavailable`，前端明说「当前只能用样例走通」
并给按钮 —— 不会静默换成样例糊弄过去。站方通道存在时按钮会写明「站方额度」，
不会把部署者的额度伪装成使用者的。

## 技能包自检

```bash
cd english                         # 或 french / spanish
python scripts/corner_config.py           # 加载并校验 assets/*-corner-config.json
python scripts/corner_bank.py check       # 校验 assets/questions/ 下全部题库
python scripts/corner_audit.py            # schema / 身份 / 文档 ↔ 配置 / 纯度
python scripts/corner_skill.py selftest   # intake 状态机自检
```

`corner_pdf.py` 的朗读版 PDF 走两条通道：PyPI `typst` 包（自带二进制，已写进
`pyproject.toml` 的依赖）优先，PATH 上的 `typst` CLI 兜底；两者都没有时只影响 PDF，
不影响 md，前端会提示改用浏览器打印。

## 运行期状态

技能包的「上次选择」写在包外，默认 `~/.workbuddy/anchor-state/`，可用
`CORNER_STATE_DIR` 覆盖。Web 端**不写任何东西**：记忆随请求进出，历史存在浏览器
的 IndexedDB，服务端连一个数据目录都不需要。**模型 Key 不落盘**，无论是使用者的
（BYOK）还是部署者的（环境变量）。

## 进度

| 能力                                   | 状态                                        |
| -------------------------------------- | ------------------------------------------- |
| 引擎多语言化（单进程 en/fr/es）        | 完成                                        |
| intake API + 向导 + 简报               | 完成                                        |
| 草稿契约 + 提示词 + 渲染 + PDF         | 完成                                        |
| 前端（原生 JS + oxlint/oxfmt）         | 完成：源码直出，无构建、无 npm 依赖         |
| 生成通道（OpenAI 兼容，服务端）        | 完成：三段式 + 坏输出回传重试               |
| BYOK（谁用谁掏额度）                   | 完成：Key 随请求转发，不落盘不记录          |
| 访问控制                               | 无登录、无身份：平台分享码是唯一的门        |
| 历史记录                               | 完成：浏览器 IndexedDB，服务端零存储        |
| 质量门                                 | 完成：27 步 + GitHub Actions（`--strict`）  |
| 浏览器侧接云端模型（免密钥）           | 云服务激活被拒，暂缓；调用点已收在一处      |
| 历史进云数据库                         | 不再需要：服务端已无存储，多设备共享另议    |
| 发布（WorkBuddy Sites）                | 已上线：<https://language-corner.app.workbuddy.host>，分享码 `NPQONZA6XA` |

线上只剩平台层一道门：分享码（`?sharecode=…` 换 `__wb_rsc` cookie），由 WorkBuddy 管。
应用侧不再有邀请码，**拿到带分享码的链接就能用**；生成的额度算使用者自己的 Key。
**历史只在各自浏览器里**，服务端不存，也就不再受「沙箱跨发布保留与否」影响。

施工方案与里程碑见 `docs/standalone-plan.md`。
