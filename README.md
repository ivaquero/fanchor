# anchor —— 语言角主持台

为「≤10 人、90 分钟」的平等圆桌生成可直接朗读的主持脚本。同一套引擎、同一份配置，
服务两门语言：

| 形态      | 语言     | 考试体系              | 入口         |
| --------- | -------- | --------------------- | ------------ |
| `french`  | 法语     | DELF / DALF（B1–C2）  | 技能包 + Web |
| `spanish` | 西班牙语 | DELE / SIELE（B1–C2） | 技能包 + Web |

仓库现在有两种交付形态：

- **Web 应用**（`server/` + `engine/` + `data/`）：团队共用的在线版，选场地、定语法点、
  挑话题，产出简报，后续接云端模型生成脚本。
- **技能包**（`french/`、`spanish/`）：原 WorkBuddy 技能形态，整体复制进宿主
  技能目录即可用；引擎由 `engine/` 同步过去，保持逐字节相同。

## 本地运行

后端依赖由 **uv** 管：`pyproject.toml` 是唯一输入，`uv.lock` 钉死版本，`.venv/` 在仓库内。
前端由 **pnpm** 管（Vite，源码 `web/src`，产物 `web/dist`）。

```bash
uv sync                 # 建 .venv 并装运行 + dev 依赖（Python 版本见 .python-version）
pnpm install            # 装 Vite；产物已入库，只改后端时不必跑
pnpm build              # 改过前端就跑，产出 web/dist

# 启动；浏览器打开 http://127.0.0.1:8000
uv run python run.py
```

改前端时更顺手的是两个进程：`uv run python run.py`（8000，接口）+
`pnpm dev`（5173，静态与热更新，`/api` 自动代理到 8000）。

发布环境只有一条约束：**单端口、监听 `$PORT`、绑定 `0.0.0.0`**，`run.py` 已经代劳：

```bash
PORT=8000 python run.py        # 等价于 uvicorn … --host 0.0.0.0 --port $PORT
```

依赖只有 `pyproject.toml` 一个来源（`uv.lock` 是它的解析结果），**没有 `requirements.txt`**。
发布沙箱里只跑 pip，所以部署命令是 `pip install .` —— 项目按 PEP 517 构建一个不含代码的
空 wheel，`Requires-Dist` 带走全部依赖，代码仍从仓库目录直接跑（`python run.py`）。

> `[tool.setuptools] packages = []` 是刻意的，不要改成自动发现：仓库根有 `engine/`
> `server/` `tools/` 多个顶层目录，自动发现会报错；即便猜对，把代码装进 site-packages
> 也会让 `run.py` 的 `Path(__file__).parent.parent` 找不到 `web/dist` 与 `data/`。

```bash
uv add <pkg>            # 或手改 pyproject.toml 后 uv lock
uv run python tools/deps_check.py   # 代码 import 与声明表是否对得上（闸门也会跑）
```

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
│   ├── draft.schema.v2.json  草稿契约（两语言共用）
│   ├── team-codes.json     团队邀请码（改这里换码，不必重新发布）
│   ├── fr/                 profile.json + assets/（配置、题库、schema）
│   └── es/                 同上
├── server/
│   ├── app.py              FastAPI：登录 / intake / 简报 / 生成 / 渲染 / 历史
│   ├── auth.py             邀请码 + HMAC 签名会话（无第三方登录）
│   ├── store.py            历史记录（SQLite，一张表）
│   ├── llm.py              可选的模型通道（OpenAI 兼容 SSE）
│   └── generate.py         三段式生成：骨架 → 逐部分 → 生词表
├── web/                    前端（Vite + 原生 JS）
│   ├── index.html          Vite 入口
│   ├── src/                app.js / style.css
│   └── dist/               构建产物，入库：沙箱只跑 pip，没有 Node
├── package.json            pnpm 依赖与脚本（dev / build）
├── vite.config.js          root=web、产物 dist、/api 开发代理
├── run.py                  发布入口：读 $PORT、绑 0.0.0.0
├── tests/                  引擎回归 + HTTP 冒烟（unittest）
├── french/                 技能包（引擎由 sync 同步）
├── spanish/                同上
├── core/                   旧路径镜像（引擎 + schema 主源）
└── tools/
    ├── sync_core.py        主源 → 各包 scripts/（--check 拦漂移）
    ├── parity_check.py     双生包一致性：字节 / 节骨架 / 配置形状
    ├── deps_check.py       代码 import ↔ pyproject 声明是否对得上
    ├── dist_check.py       重新构建到临时目录，与 web/dist 逐字节比
    └── verify_all.py       一键闸门：上面这些 + 测试 + ruff / ty / rumdl / 行尾 / 表格
```

`pnpm-workspace.yaml` 只放 pnpm 12 的构建脚本白名单（`allowBuilds: esbuild`），
不声明 workspace —— 前端就一个包，没必要多一层。

## 单一真源

`engine/` 是唯一可编辑的引擎副本，`data/<lang>/` 是唯一的语言数据。改完同步：

```bash
python tools/sync_core.py            # 主源 → 三个镜像
python tools/sync_core.py --check    # 只比对，不写盘
python tools/parity_check.py         # 两包一致性与配置形状
python tools/verify_all.py           # 全部门禁，末尾给摘要（uv run python … 亦可）
```

语言身份（包名、语言键、配置名、考试家族、PDF 页眉）只允许落在各包的 `scripts/identity.py`；
Web 端由 `data/<lang>/profile.json` 提供，同一个进程可同时服务多门语言。

## Web 接口

除 `/healthz`、`/api/session`、`/api/login`、`/api/logout` 外，`/api/**` 都要带上会话 cookie。

| 方法   | 路径                  | 说明                                                        |
| ------ | --------------------- | ----------------------------------------------------------- |
| GET    | `/healthz`            | 探活，返回版本与可用语言                                    |
| GET    | `/api/session`        | 是否已登录、当前称呼、服务端有没有配邀请码                  |
| POST   | `/api/login`          | 邀请码 + 称呼换一枚 30 天有效的签名 cookie                  |
| POST   | `/api/logout`         | 清掉 cookie                                                 |
| GET    | `/api/profiles`       | 语言清单（名称、考试体系、场地）                            |
| GET    | `/api/capabilities`   | 模型通道是否可用；前端据此决定按钮文案                      |
| POST   | `/api/answer`         | 提交同屏多题，返回下一轮题；`submits=[]` 只取题             |
| POST   | `/api/brief`          | intake 完成后返回简报 Markdown                              |
| GET    | `/api/draft/schema`   | 草稿 JSON Schema（结构化输出用）                            |
| POST   | `/api/prompt`         | 取提示词：`stage=outline / part / vocab`                    |
| POST   | `/api/generate`       | 简报 → 模型草稿 → 题库 + Markdown；没配通道时 503           |
| POST   | `/api/render`         | 草稿 → 题库 + Markdown + 统计（出稿前跑题库与 md 双闸门）   |
| POST   | `/api/pdf`            | Markdown → PDF；`typst` 缺失时返回 503 并提示改用浏览器打印 |
| POST   | `/api/mock`           | 联调样例：从已有题库反推草稿，响应带 `mock=true`            |
| GET    | `/api/history`        | 团队生成记录，按时间倒序（不含正文）                        |
| POST   | `/api/history`        | 存一条记录；正文、统计、答题参数一起落库                    |
| GET    | `/api/history/{id}`   | 取全文，用于回放与重新下载                                  |
| DELETE | `/api/history/{id}`   | 只能删自己保存的那条                                        |

服务端**无状态**：不写记忆、不存会话状态。记忆由前端带来并回传，这样重启不丢数据、
多用户不会串。唯一落盘的是历史记录与签名密钥。

生成链路的边界很清楚：**模型只产出 `data/draft.schema.v2.json` 那种结构化草稿**
（题文、CEFR、提示词），题号、计数、等级前缀、时间表与 Markdown 全部由服务端推导。
所以「模型写歪了」只会体现为字段级错误，`/api/render` 会回 422 并带 `errors[]`，
前端可以原样丢回模型重试 —— 不会产出一份打不开的稿子。

## 访问控制：团队邀请码

没有账号体系，也没有第三方登录：一个共享邀请码换一枚 HMAC 签名的 cookie，30 天有效。

```bash
# 方式一：环境变量（逗号分隔，可同时有效，方便轮换）
export ANCHOR_TEAM_CODES="code-a,code-b"

# 方式二：改 data/team-codes.json（发布后改这个文件即可换码，不必重新发布）
{"codes": ["anchor-2026-team"]}
```

- 签名密钥优先取 `ANCHOR_SECRET`；没给就在数据目录生成一份 32 字节随机值（0600）。
  换密钥 = 所有人重新登录。
- 同一来源 10 分钟内错 10 次会先被挡一会儿（429），避免拿邀请码当密码撞。
- **一个码都没配时不会默认放行**：`/api/**` 直接 503，登录页写明原因。
- 邀请码在仓库里，等于「拿到仓库的人都能进」。对外开放前请先换掉，或用环境变量覆盖。

## 历史记录

生成完会自动存一条，团队共享：`server/store.py` 用标准库 `sqlite3` 建一张表，
库文件在 `ANCHOR_DATA_DIR`（默认仓库下的 `.data/`）。

- 列表只带元信息（标题、时间、署名、题数、时长），正文按 id 单独取，避免一次拉几 MB。
- 回放页可以直接重新下载 Markdown / PDF；删除只有作者本人能做。
- ⚠️ **发布沙箱的文件系统不保证跨发布保留**。要真正长期留存，得换成云数据库 ——
  云服务激活被拒，所以先落在本地；`store.py` 的接口正是按「可替换」写的，
  换存储只动这一个文件。

## 模型通道

`/api/generate` 走三段式提示词（骨架 → 逐部分题目 → 生词表），每段最多问两次：
首次输出不合格就把坏输出和错误一起回传，第二次仍失败才放弃。通道是 OpenAI 兼容的
`/chat/completions`，由三个环境变量开关：

```bash
export ANCHOR_LLM_BASE_URL=https://api.example.com/v1
export ANCHOR_LLM_API_KEY=sk-...
export ANCHOR_LLM_MODEL=some-model
# 可选，默认 180 秒
export ANCHOR_LLM_TIMEOUT=180
```

三项缺一项就当作没配：`/api/generate` 返回 503 `llm_unavailable`，前端明说「当前只能
用样例走通」并给按钮 —— 不会静默换成样例糊弄过去。Key 只从进程环境读，不进仓库、
不进前端、不落盘。

原方案是浏览器直连云服务（免密钥），但云服务环境未开通，浏览器侧没有可用的模型入口。
现在调用点收在 `server/llm.py` 一处；开通后把它换成浏览器直连即可，`/api/generate`
的契约不变。

## 技能包自检

```bash
cd french                          # 或 spanish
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
`CORNER_STATE_DIR` 覆盖。Web 端不写记忆（随请求进出），只落两样东西到
`ANCHOR_DATA_DIR`（默认 `.data/`）：历史库 `history.db` 与会话密钥 `secret.key`。

## 进度

| 能力                                   | 状态                                        |
| -------------------------------------- | ------------------------------------------- |
| 引擎多语言化（单进程 fr/es）           | 完成                                        |
| intake API + 向导 + 简报               | 完成                                        |
| 草稿契约 + 提示词 + 渲染 + PDF         | 完成                                        |
| 前端（Vite + pnpm，产物入库）          | 完成：`pnpm build` 产物即线上静态资源       |
| 生成通道（OpenAI 兼容，服务端）        | 完成：三段式 + 坏输出回传重试               |
| 团队邀请码登录                         | 完成：签名 cookie，无第三方登录             |
| 历史记录                               | 完成：SQLite 落盘，团队共享 + 回放          |
| 浏览器侧接云端模型（免密钥）           | 云服务激活被拒，暂缓；调用点已收在一处      |
| 历史进云数据库                         | 需要云服务；`store.py` 已按可替换写成接口   |
| 发布（WorkBuddy Sites）                | 已上线：<https://language-corner.app.workbuddy.host>，分享码 `NPQONZA6XA` |

线上站点有两层门：平台层的分享码（`?sharecode=…` 换 `__wb_rsc` cookie）与应用的邀请码
（`anchor_session`）。两者都要过，前者由 WorkBuddy 管理，后者改 `data/team-codes.json`
或环境变量即可。**历史库落在沙箱内的 `.data/history.db`，跨发布是否保留取决于平台是否
复用同一沙箱，不作保证** —— 先按现状用；要长期留存就把 `store.py` 换成云数据库实现。

施工方案与里程碑见 `docs/standalone-plan.md`。
