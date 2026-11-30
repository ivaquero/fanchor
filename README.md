# fanchor —— 外语活动主持人

为「≤10 人、90 分钟」的平等圆桌生成可直接朗读的主持脚本。同一套引擎、同一份配置结构，
服务三门语言：

| 形态              | 语言     | 考试体系              | 入口         |
| ----------------- | -------- | --------------------- | ------------ |
| `fanchor-english` | 英语     | CEFR（B1–C2）         | 技能包 + Web |
| `fanchor-french`  | 法语     | DELF / DALF（B1–C2）  | 技能包 + Web |
| `fanchor-spanish` | 西班牙语 | DELE / SIELE（B1–C2） | 技能包 + Web |

仓库有两种交付形态：

- **Web 应用**（`server/` + `engine/` + `data/`）：团队共用的在线版，选场地、定语法点、
  挑话题，产出简报，后续接云端模型生成脚本。
- **技能包**（`fanchor-english/`、`fanchor-french/`、`fanchor-spanish/`）：WorkBuddy 技能形态，
  整包复制进宿主技能目录 `~/.workbuddy/skills/` 即可用；引擎由 `engine/` 同步过去，
  保持逐字节相同，改完引擎重跑 `tools/sync_core.py` 后再复制一次。

结构怎么分层、数据怎么流、门禁拦什么，见 **[`docs/design.md`](docs/design.md)**；
施工方案与里程碑见 [`docs/standalone-plan.md`](docs/standalone-plan.md)。这份 README 只留
上手与状态。

## 本地运行

```bash
uv sync                 # 建 .venv 并装运行 + dev 依赖（Python 版本见 .python-version）

# 启动；浏览器打开 http://127.0.0.1:8000
uv run python run.py
```

改前端不用重启、也不用构建：刷新页面即可。保存前跑一次 `oxfmt web` 统一风格，
`oxlint web` 看静态问题。发布环境只给一个端口，所以线上入口是 `PORT=8000 python run.py`；
依赖管理、版本对齐与「为什么没有构建步骤」写在设计文档里。

## 仓库一览

```text
fanchor/
├── engine/  server/  web/  data/      Web 应用：引擎 · 服务 · 前端 · 语言数据
├── fanchor-english/ fanchor-french/ fanchor-spanish/
│                                      技能包（引擎由 tools/sync_core.py 同步）
├── core/  tools/                      schema 主源与门禁工具
└── docs/                              设计说明与施工方案
```

## 进度

| 能力                            | 状态                                                                      |
| ------------------------------- | ------------------------------------------------------------------------- |
| 引擎多语言化（单进程 en/fr/es） | 完成                                                                      |
| intake API + 向导 + 简报        | 完成                                                                      |
| 草稿契约 + 提示词 + 渲染 + PDF  | 完成                                                                      |
| 前端（原生 JS + oxlint/oxfmt）  | 完成：源码直出，无构建、无 npm 依赖                                       |
| 生成通道（OpenAI 兼容，服务端） | 完成：三段式 + 坏输出回传重试                                             |
| BYOK（谁用谁掏额度）            | 完成：Key 随请求转发，不落盘不记录                                        |
| 访问控制                        | 无登录、无身份：平台分享码是唯一的门                                      |
| 历史记录                        | 完成：浏览器 IndexedDB，服务端零存储                                      |
| 质量门                          | 完成：28 步 + GitHub Actions（`--strict`）                                |
| 浏览器侧接云端模型（免密钥）    | 云服务激活被拒，暂缓；调用点已收在一处                                    |
| 历史进云数据库                  | 不再需要：服务端已无存储，多设备共享另议                                  |
| 发布（WorkBuddy Sites）         | 已上线：<https://language-corner.app.workbuddy.host>，分享码 `NPQONZA6XA` |

线上只剩平台层一道门：分享码（`?sharecode=…` 换 `__wb_rsc` cookie），由 WorkBuddy 管。
应用侧不再有邀请码，**拿到带分享码的链接就能用**；生成的额度算使用者自己的 Key。
**历史只在各自浏览器里**，服务端不存，也就不再受「沙箱跨发布保留与否」影响。
