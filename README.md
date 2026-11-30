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

```bash
# 依赖（uv 或 pip 均可）；虚拟环境放仓库外，免得 eolcheck 扫进去
uv venv D:/venvs/anchor
uv pip install --python D:/venvs/anchor/Scripts/python.exe -r server/requirements.txt

# 启动；浏览器打开 http://127.0.0.1:8000
D:/venvs/anchor/Scripts/python.exe -m uvicorn server.app:app --host 127.0.0.1 --port 8000
```

发布环境只有一条约束：**单端口、监听 `$PORT`、绑定 `0.0.0.0`**。

```bash
uvicorn server.app:app --host 0.0.0.0 --port "$PORT"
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
│   ├── fr/                 profile.json + assets/（配置、题库、schema）
│   └── es/                 同上
├── server/
│   ├── app.py              FastAPI：intake / 简报 / 提示词 / 渲染 / PDF
│   ├── web/                原生前端（index.html / app.js / style.css）
│   └── requirements.txt
├── tests/                  引擎回归 + HTTP 冒烟（unittest）
├── french/                 技能包（引擎由 sync 同步）
├── spanish/                同上
├── core/                   旧路径镜像（引擎 + schema 主源）
└── tools/
    ├── sync_core.py        主源 → 各包 scripts/（--check 拦漂移）
    ├── parity_check.py     双生包一致性：字节 / 节骨架 / 配置形状
    └── verify_all.py       一键闸门：上面这些 + 测试 + ruff / ty / rumdl / 行尾 / 表格
```

## 单一真源

`engine/` 是唯一可编辑的引擎副本，`data/<lang>/` 是唯一的语言数据。改完同步：

```bash
python tools/sync_core.py            # 主源 → 三个镜像
python tools/sync_core.py --check    # 只比对，不写盘
python tools/parity_check.py         # 两包一致性与配置形状
python tools/verify_all.py           # 全部门禁，末尾给摘要
```

语言身份（包名、语言键、配置名、考试家族、PDF 页眉）只允许落在各包的 `scripts/identity.py`；
Web 端由 `data/<lang>/profile.json` 提供，同一个进程可同时服务多门语言。

## Web 接口

| 方法 | 路径                | 说明                                                        |
| ---- | ------------------- | ----------------------------------------------------------- |
| GET  | `/healthz`          | 探活，返回版本与可用语言                                    |
| GET  | `/api/profiles`     | 语言清单（名称、考试体系、场地）                            |
| GET  | `/api/capabilities` | 模型通道是否可用；前端据此决定按钮文案                      |
| POST | `/api/answer`       | 提交同屏多题，返回下一轮题；`submits=[]` 只取题             |
| POST | `/api/brief`        | intake 完成后返回简报 Markdown                              |
| GET  | `/api/draft/schema` | 草稿 JSON Schema（结构化输出用）                            |
| POST | `/api/prompt`       | 取提示词：`stage=outline / part / vocab`                    |
| POST | `/api/generate`     | 简报 → 模型草稿 → 题库 + Markdown；没配通道时 503           |
| POST | `/api/render`       | 草稿 → 题库 + Markdown + 统计（出稿前跑题库与 md 双闸门）   |
| POST | `/api/pdf`          | Markdown → PDF；`typst` 缺失时返回 503 并提示改用浏览器打印 |
| POST | `/api/mock`         | 联调样例：从已有题库反推草稿，响应带 `mock=true`            |

服务端**无状态**：不写记忆、不存会话。记忆由前端带来并回传，这样重启不丢数据、
多用户不会串。

生成链路的边界很清楚：**模型只产出 `data/draft.schema.v2.json` 那种结构化草稿**
（题文、CEFR、提示词），题号、计数、等级前缀、时间表与 Markdown 全部由服务端推导。
所以「模型写歪了」只会体现为字段级错误，`/api/render` 会回 422 并带 `errors[]`，
前端可以原样丢回模型重试 —— 不会产出一份打不开的稿子。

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

`corner_pdf.py` 的朗读版 PDF 走两条通道：PyPI `typst` 包（自带二进制，已在
`server/requirements.txt`）优先，PATH 上的 `typst` CLI 兜底；两者都没有时只影响 PDF，
不影响 md，前端会提示改用浏览器打印。

## 运行期状态

技能包的「上次选择」写在包外，默认 `~/.workbuddy/anchor-state/`，可用
`CORNER_STATE_DIR` 覆盖。Web 端不落盘：记忆随请求进出，生成记录将存云数据库。

## 进度

| 能力                                   | 状态                                        |
| -------------------------------------- | ------------------------------------------- |
| 引擎多语言化（单进程 fr/es）           | 完成                                        |
| intake API + 向导 + 简报               | 完成                                        |
| 草稿契约 + 提示词 + 渲染 + PDF         | 完成                                        |
| 生成通道（OpenAI 兼容，服务端）        | 完成：三段式 + 坏输出回传重试               |
| 浏览器侧接云端模型（免密钥）           | 待云服务开通后切换；调用点已收在一处        |
| 登录 / 云库 / 历史 / 分享              | 待接入                                      |
| 发布（WorkBuddy Sites）                | 待首次发布                                  |

施工方案与里程碑见 `docs/standalone-plan.md`。
