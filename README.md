# fanchor —— 外语活动主持人

为「≤10 人、90 分钟」的语言角生成可直接朗读的主持脚本。先问场地、语法点、水平和话题，
再产出一页主持词（圆桌 30 题 / 实地 5 站）+ 生词表，可导出朗读版 PDF。
同一套引擎服务三门语言，加语言只加数据、不改代码。

**直接用**：<https://language-corner.app.workbuddy.host>，打开链接后向页面索取分享码。
无需安装、无需登录；模型 Key 自己填（BYOK），额度算自己的，历史只存在这台浏览器。
想本地跑或改代码，见[本地开发](#本地开发)。

| 技能包            | 语言     | 考试体系              | 形态         |
| ----------------- | -------- | --------------------- | ------------ |
| `fanchor-english` | 英语     | CEFR（B1–C2）         | 技能包 + Web |
| `fanchor-french`  | 法语     | DELF / DALF（B1–C2）  | 技能包 + Web |
| `fanchor-spanish` | 西班牙语 | DELE / SIELE（B1–C2） | 技能包 + Web |

两项交付形态同源：

- **Web 应用**：`server/` + `engine/` + `data/`，团队共用的在线版。
- **技能包**：三个 `fanchor-<lang>/` 目录，整包复制进 `~/.workbuddy/skills/` 即可在对话里用。
  包内 `scripts/` 与 `assets/` 是**构建产物**（不入库，只有 `scripts/identity.py` 手写）：
  由 `uv run python tools/build_packages.py` 从根 `engine/`、`assets/`、`data/<lang>/`
  按字节物化。改完主源重跑它（`tools/verify_all.py` 第一步会自动跑），再复制一次，
  然后**重启客户端**（技能清单常驻进程）。

## 该读哪份文档

README 只管上手与现状。深入某个问题时按这张表找，不必通读：

| 问题                                                       | 去哪里                             |
| ---------------------------------------------------------- | ---------------------------------- |
| 这个东西怎么设计、数据怎么流、模型通道边界在哪、门禁拦什么 | [`docs/design.md`](docs/design.md) |
| 某个语言包怎么驱动、配置字段谁在读、题库怎么入库           | 该包 `SKILL.md` 与 `references/`   |

技能包目录里的 `SKILL.md` 各约 520 行，是**宿主读取的运行时指令**，正文取值被
`corner_audit.py` 逐条比对配置，不是给人通读的说明；使用者按需查 `references/` 即可。

## 本地开发

```bash
uv sync                    # 建 .venv 并装运行 + dev 依赖（Python 版本见 .python-version）
uv run python run.py       # 启动；浏览器打开 http://127.0.0.1:8000
uv run python tools/verify_all.py   # 改完跑闸门：29 步，末尾给摘要（第一步自动构建包）
```

前端是原生 JS/CSS，源码直出、**没有构建、没有 npm**：改 `web/` 后刷新页面即可，
保存前用系统里的 `oxfmt web` 统一风格、`oxlint web` 查静态问题。发布环境只给一个端口，
线上入口是 `PORT=8000 python run.py`。依赖只有 `pyproject.toml`（`uv.lock` 钉版本），
没有 `requirements.txt`——细节见设计文档。

## 仓库一览

```text
fanchor/
├── engine/  server/  web/  data/      Web 应用：引擎 · 服务 · 前端 · 语言数据
├── fanchor-english/ fanchor-french/ fanchor-spanish/
│                                      技能包（引擎由 tools/sync_core.py 同步）
├── assets/  tools/                    schema 主源与门禁工具
└── docs/                              设计说明、方案、审查与审视记录
```

## 现在能用什么

| 能力                            | 状态                                                 |
| ------------------------------- | ---------------------------------------------------- |
| 引擎多语言化（单进程 en/fr/es） | 完成                                                 |
| intake 向导 + 简报              | 完成                                                 |
| 草稿契约 + 提示词 + 渲染 + PDF  | 完成                                                 |
| 生成通道（OpenAI 兼容）         | 完成：三段式 + 坏输出回传重试                        |
| BYOK（谁用谁掏额度）            | 完成：Key 随请求转发，不落盘不记录                   |
| 历史记录                        | 完成：浏览器 IndexedDB，服务端零存储                 |
| 访问控制                        | 无登录、无身份：平台分享码是唯一的门                 |
| 质量门                          | 完成：29 步 + GitHub Actions（`--strict`）           |
| 发布                            | 已上线：<https://language-corner.app.workbuddy.host> |

### 三条使用边界

1. **分享码是唯一的门**：平台层的 `?sharecode=…` 换 `__wb_rsc` cookie，不带它整站 403，
   由 WorkBuddy 管。应用侧没有邀请码，拿到带分享码的链接就能用。
2. **Key 是自己的**：在页面「模型」里填任意 OpenAI 兼容端点的 Key，随生成请求转发，
   服务端不落盘、不写日志、不进响应。没有 Key 且站方未配通道时，明确提示只能用样例，
   不会静默替换。
3. **历史只在这台浏览器**：生成记录存 IndexedDB（库 `fanchor.history`），服务端不存。
   换浏览器 / 清站点数据 = 换个人；要多设备共享得另加同步层，现在没有。
