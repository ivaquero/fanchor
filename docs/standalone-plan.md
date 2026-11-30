# anchor 独立软件化施工方案

> 版本 v0.4（2026-11-30）· 状态：**M1–M4 已实现并上线；生成通道暂走服务端可选通道**
> 目标：把 `french` / `spanish` 两个 WorkBuddy 技能包，改造成一个可在线发布、
> 团队成员共用的 Web 应用；保留现有引擎与闸门，不重写已验证的逻辑。

## 0. 一句话结论

**Python 引擎留在服务端做「题单、校验、渲染、PDF」，对话式 intake 搬到 Web，
内容生成交给大模型（模型只出结构化草稿），应用以单端口 FastAPI 发布，记录落云数据库。**

四条基线决策：

1. 不把 5.5k 行 Python 引擎重写成 TypeScript —— 重写等于把审计闸门和硬约束全部重做一遍。
2. 不让大模型直接写 Markdown —— 它只输出**结构化 JSON**，Markdown 与 PDF 由服务端渲染，
   题文 / 等级 / 提示词从同一份数据出，天然通过现有 `corner_bank verify`。
3. 大模型调用原计划放在**浏览器**（WorkBuddy 云服务 SDK，免密钥）；该环境未开通，
   改为**服务端可选通道**（OpenAI 兼容，Key 只从部署环境变量读）。调用点收在
   `server/llm.py` 一处，云服务开通后换回浏览器直连，`/api/generate` 契约不变。
4. 前端不放框架、不引状态库；**构建交给 Vite**（2026-11-30 调整，见文末「工具链变更」），
   产物由同一个 FastAPI 进程托管，部署仍然只有一个端口。

## 1. 现状盘点

| 资产                                             | 现在的角色                   | 改造动作                                        |
| ------------------------------------------------ | ---------------------------- | ----------------------------------------------- |
| `engine/`（5 个引擎 + 审计 + 草稿管线，5.5k 行） | 技能包唯一真源               | 参数化语言身份、拆出纯函数、暴露 HTTP 层        |
| `assets/*-corner-config.json`                    | 选项与取值的唯一数据源       | 原样迁入 `data/<lang>/`，补 `structure` 段      |
| `assets/questions/*.json`                        | 题库（8 份）                 | 作为初始题库导入云库，继续走 verify             |
| `SKILL.md`（510 行）                             | 方法论 + 审计比对基准        | 拆成「运行时 prompt 模板」与「维护文档」        |
| `tools/sync_core.py` 等                          | 防漂移、双包一致性、一键闸门 | 保留，扫描范围扩到 `data/` 与 `server/`         |
| 两个技能包目录                                   | WorkBuddy 聊天入口           | V1 冻结为镜像（仍可同步），Web 稳定后再决定去留 |

可直接复用的部分比想象中多：`ask_next()` 返回的就是**已排好序、带 `recommended` 标记的
问题负载**，前端可以通用渲染，不必重写「推荐置顶 / 分组 / 依赖题」的逻辑。

## 2. 目标与非目标

### 目标

- 团队成员打开链接即可用：选语言 → 走完 intake → 生成主持脚本 → 在线预览 / 下载 md 与 PDF。
- 历史记录、题库复用、团队内分享；主持人不需要懂 Python、不需要装 typst。
- 同一份配置同时服务法语（DELF/DALF）与西语（DELE/SIELE），加语言只加数据。
- 一次发布，链接固定；后续改版覆盖同一条链接。

### 非目标（本版明确不做）

- 不做小程序、不做桌面壳、不做离线单机版。
- 不做多人实时协同编辑同一份脚本。
- 不替换现有审计闸门，也不降低「题库是题目唯一真源」的约束。
- 不在服务端保存大模型 API Key（云服务免密钥是基线）。

## 3. 总体架构

```mermaid
flowchart LR
  subgraph 浏览器
    W[向导 / 预览 / 历史]
    S[云 SDK]
  end
  subgraph 云服务 ["WorkBuddy 云服务"]
    A[Auth 登录]
    D[(云数据库)]
    F[文件存储]
    L[LLM 免密钥调用]
  end
  subgraph 沙箱 ["发布沙箱 · 单端口"]
    P[FastAPI]
    E[anchor 引擎]
    T[Typst]
  end
  W -->|/api/answer /api/render /api/generate| P
  P --> E
  E --> T
  P -->|可选：OpenAI 兼容通道| L
  S --> A
  S --> D
  S --> F
```

请求怎么走：

1. 向导每一步把「已有答案 + 本次选择」发给 `/api/answer`，服务端用现有 `SkillSession`
   校验（上限、跨组累计、场地矛盾、随机哨兵），返回下一轮问题负载。
2. intake 完成后 `/api/brief` 返回简报 Markdown（不落盘），浏览器拿简报 + 语言 prompt
   调云端大模型，要求按 schema 输出 JSON。
3. JSON 回传 `/api/render`：服务端校验结构、对齐配置与题库、生成 Markdown 与题库 JSON，
   顺手跑一遍 `verify`；不通过就把错误清单回给浏览器，只重试出错的那一部分。
4. `/api/pdf` 用 Typst 编译朗读版 PDF，直接回字节流；文件可由浏览器上传到云存储供分享。

三条边界要守住：

- **服务端无状态**：不写 `~/.workbuddy/anchor-state/`，记忆由浏览器从云库带来。
- **生成在浏览器**：云服务 SDK 的 `publishableKey` 与 Origin 绑定，服务端代调属于绕过设计。
- **渲染在服务端**：Markdown 版式、DELF/DELE 标签、时间分配表、生词分组全部由代码拼，
  模型只填内容，不碰格式。

## 4. 仓库改造

```text
anchor/
├── engine/                     # 唯一可编辑的引擎副本（由 core 演进而来）
│   ├── profile.py              # 语言档案（取代模块级 identity 常量）
│   ├── corner_config.py        # 配置加载与记忆
│   ├── corner_skill.py         # intake 状态机（记忆改为注入）
│   ├── corner_bank.py          # 题库校验 / 渲染（校验拆成纯函数）
│   ├── corner_audit.py         # 审计（可 import）
│   ├── corner_pdf.py           # 朗读版 PDF（暴露 render_pdf_text）
│   ├── draft.py                # 草稿契约（JSON → 校验 → 归一化）
│   ├── prompt.py               # 配置 + 模板 → 三段提示词
│   ├── render.py               # 草稿 → 题库 + Markdown
│   └── sample.py               # 联调样例：题库反推草稿
├── data/
│   ├── fr/{corner-config.json, questions/, prompts/, references/}
│   └── es/{同上}
├── server/
│   ├── app.py                  # FastAPI：/api/* + 静态托管
│   └── web/                    # 前端源码（后迁到 web/src，见文末工具链变更）
├── pyproject.toml              # 依赖唯一来源（uv 解析成 uv.lock；沙箱 `pip install .`）
├── french/              # V1 保留为镜像（由 data + engine 同步生成）
├── spanish/
├── tools/                      # sync / parity / verify_all（扫描范围扩展）
└── docs/
```

迁移顺序反过来做会痛：先搬数据与引擎、再动包目录，能保证任何一步 `verify_all` 都是绿的。

## 5. 引擎改造清单

| #   | 改造         | 文件                         | 要点                                                                                                          |
| --- | ------------ | ---------------------------- | ------------------------------------------------------------------------------------------------------------- |
| 1   | 身份参数化   | `identity.py` → `profile.py` | `Profile(lang, skill_name, config_name, exam_tags, kicker)`；`load_config(profile)`；保留旧 `identity` 兼容壳 |
| 2   | 记忆可注入   | `session.py` / `config.py`   | `SkillSession(memory=...)`；服务端传请求里的记忆，自检仍写临时目录                                            |
| 3   | 校验纯函数化 | `bank.py` / `audit.py`       | `validate_bank_dict(bank, cfg)`、`audit_script(md, cfg)`；CLI 只做文件包装                                    |
| 4   | 结构数据化   | `corner-config.json`         | 新增 `structure`（3 部分 × 10 题、5 站），审计校验 3×10=30                                                    |
| 5   | prompt 生成  | `prompt.py`                  | 模板 + 配置渲染；启动时断言占位符全部解析，模板内不写死数字                                                   |
| 6   | 渲染器       | `render.py`                  | 固定版式，输出必须过 `verify` 与 `audit_script`；`lead_fr` 缺失时用过渡句池轮换                               |
| 7   | PDF 依赖     | `pdf.py`                     | 优先 `typst` 包（PyPI 自带二进制），退回 PATH 上的 `typst`，再退回 HTML 打印                                  |

第 1 项是唯一有连锁反应的重构（5 个文件都 `from identity import`），但机械、可一次做完；
其余都是加法。改造期间 `tools/parity_check.py` 继续跑，防止两语言引擎漂移。

## 6. 生成管线

```mermaid
sequenceDiagram
  participant B as 浏览器
  participant S as FastAPI
  participant M as 云端 LLM
  B->>S: POST /api/brief（answers）
  S-->>B: brief.md + 结构约束
  B->>M: ① 大纲（3 部分主题 + 递进）
  M-->>B: outline.json
  B->>M: ② 每部分题目（可并行 3 次）
  M-->>B: part.json × 3
  B->>M: ③ 生词表
  M-->>B: vocab.json
  B->>S: POST /api/render（draft）
  S->>S: schema → 题库校验 → 渲染 → verify
  alt 校验失败
    S-->>B: errors[]（带题号 / 字段）
    B->>M: 仅重试出错部分（≤ 2 次）
  else 通过
    S-->>B: md + bank + 统计
  end
```

为什么拆三段：一次要 30 题 + 提示词 + 生词，输出过长容易截断，且一处不合格就要整篇重来；
分部分生成能把重试范围压到单部分，成本和时间都更可控。实地场景同理，一站一次。

草稿 JSON 契约（节选，正式版落 `data/<lang>/draft.schema.v2.json`）：

```json
{
  "meta": {"slug": "voyage", "topic_label": "Voyage", "kind": "table"},
  "host": {"ouverture": "…", "brise_glace": "…", "theme": "…", "cloture": "…"},
  "parts": [
    {"label": "Partie 1", "intro": "…",
     "questions": [{"text": "…", "cefr": "B1", "hints": ["…", "…", "…"]}]}
  ],
  "vocab": [{"pos": "Noms", "word": "…", "example": "…"}]
}
```

字段全部对应现有题库结构；`id`、等级前缀、`question_count`、`question_ids` 由渲染器补，
不让模型算——这类计数正是以前最容易出错的地方。

## 7. 数据模型与 API

云库 4 张表（RLS：本人可读写，团队可见的记录只读）：

| 表        | 关键字段                                                                                           | 用途                        |
| --------- | -------------------------------------------------------------------------------------------------- | --------------------------- |
| `scripts` | id, owner_id, lang, scenario, level, topics, title, md, bank_slug, pdf_url, visibility, created_at | 生成记录与历史              |
| `banks`   | id, lang, slug, kind, topic_id, payload, version, owner_id                                         | 题库复用与续号              |
| `members` | user_id, display_name, role, joined_at                                                             | 角色：host / admin / viewer |
| `shares`  | token, script_id, expires_at                                                                       | 只读分享链接                |

HTTP 接口（全部无状态）：

| 方法 | 路径            | 入                                   | 出                           |
| ---- | --------------- | ------------------------------------ | ---------------------------- |
| GET  | `/healthz`      | —                                    | `{ok, version}`              |
| GET  | `/api/profiles` | —                                    | 语言清单（名称、考试体系）   |
| POST | `/api/answer`   | lang, answers, key, choices, memory  | 新 answers、下一轮问题、done |
| POST | `/api/brief`    | lang, answers                        | brief.md、resolved 摘要      |
| POST | `/api/render`   | lang, answers, draft, existing_bank? | md、bank、统计、warnings     |
| POST | `/api/pdf`      | lang, md, filename                   | `application/pdf`            |

错误一律 `{code, message, field?, hint?}`；`/api/answer` 复用 `ConfigError` 的中文文案，
前端直接展示——这些文案已经打磨过，不要重写。

## 8. 前端

页面只有 5 个：入口（选语言）、向导、草稿复核、结果、历史；管理页 V1.1 再做。

- 向导按服务端返回的 `payload` 通用渲染：`header` / `question` / `options[]` /
  `recommended` / `note` 都是现成字段，前端不判断业务规则。
- 交互要还原三件事：选项超 6 个分组显示（`Q4#1`）、依赖题等前置答完再出、自填项走 `Other`。
- 草稿复核页允许**改题**，但改完必须重新走 `/api/render`——题文进题库、渲染出 md，
  顺序不能反。
- 结果页：正文 + 时间表 + 生词表，一键复制、下载 md / pdf、生成分享链接。
- 移动端优先（现场主持人多在半路上用），桌面端做双栏预览。

## 9. 团队、权限与分享

> 本节是原计划的设想。实际落地改成了「无登录 + 本机 uid + BYOK」，
> 理由与代价见文末进度段；云服务 Auth 一旦开通，这一节可以按原样接回来。

- 登录：WorkBuddy 账号 / 微信扫码（云服务 Auth），首次登录填昵称；邀请码或邮箱白名单入组。
- 角色：`host` 可生成与查看自己的记录；`admin` 可改题库、看全部；`viewer` 只读。
- 分享：默认私有，可切「团队可见」；对外分享用带 token 的只读链接，默认 30 天过期。
- 导出：md 与 pdf 都由浏览器直接下载；需要长期留存的再上传云存储。

## 10. 部署与发布

1. 依赖：只写在 `pyproject.toml`（`fastapi`、`uvicorn[standard]`、`pydantic`、`typst`），
   沙箱装依赖用 `pip install .` —— 按 PEP 517 构建一个不含代码的空 wheel，
   依赖随 `Requires-Dist` 装上，代码仍从仓库目录跑。
2. 启动：`uvicorn server.app:app --host 0.0.0.0 --port $PORT`，静态目录同进程托管。
3. 健康检查：`/healthz` 必须 200，发布工具据此判定启动成功。
4. 云服务：`workbuddy_cloud_service` 先 `inspect` 再 `activate`（UI 弹窗确认，不代用户决策），
   拿到 `publicConfig` 后写入 `server/web/cloud.config.json`（公开值，不含密钥）。
5. 发布：`workbuddy_sites_deploy`，`language: python`，`appName: 语言角主持台`；
   **务必复用同一 `applicationId`**，换域名会让云登录的 Origin 校验失败。
6. 数据边界：沙箱只有单端口，没有常驻数据库进程；持久化只能走云库或 SQLite。
   V1 用云库，SQLite 仅作本地开发。
7. 回滚：发布前打 tag；云库改动走增量 SQL，不删列；发布失败回退上一 tag 重发。
8. 本地开发：`localhost` 与云服务的 Origin 校验不匹配，云登录与免密钥 LLM 只在发布域名下可用。
   开发期用 mock 生成器或 `ANCHOR_LLM_API_KEY`，**首次发布后必须补一次云端端到端验收**。

## 11. 里程碑

| 阶段 | 内容               | 交付物                                       | 验收                                         | 人日 |
| ---- | ------------------ | -------------------------------------------- | -------------------------------------------- | ---- |
| M0   | 骨架与发布预演     | 空壳 FastAPI + 静态页 + 云服务开通           | 链接可开，`/healthz` 正常                    | 1    |
| M1   | 引擎参数化与服务化 | `engine/`、`/api/answer`、`/api/brief`       | 200 组随机状态与 `ask_next()` 输出逐字节一致 | 4    |
| M2   | 向导前端           | 5 个页面、通用 payload 渲染                  | 8 道题全流程可走完，移动端可用               | 4    |
| M3   | 生成与渲染         | prompt、草稿 schema、`render.py`、`/api/pdf` | 8 组样例全部过 verify + audit，PDF 可编译    | 5    |
| M4   | 团队能力           | 登录、云库、历史、题库复用、分享             | 两人并发互不串数据，历史可回看               | 4    |
| M5   | 闸门与上线         | CI 扩充、压测、灰度发布                      | `verify_all` 全绿，发布可回滚                | 2    |

合计约 **20 人日**（单人 4 周）。若要更快的 V1 闭环，可砍 M4 的历史与分享（省 2–3 天），
先做「生成 → 下载」，登录沿用邀请码。

**当前进度（2026-11-30）**：M1–M4 已完成、`verify_all` 21/21 通过，**已发布上线**：
<https://language-corner.app.workbuddy.host>（分享码 `NPQONZA6XA`）。云服务四次激活都没成功
（`declinedByUser` + `useLocalImplementation`，按文档对应「账号应用配额用尽」），
M4 的团队能力最终按下面这套落地：

- 访问控制 = **无登录**：平台分享码是唯一的门，应用侧不再有邀请码
  （`data/team-codes.json`、`ANCHOR_TEAM_CODES`、`ANCHOR_SECRET` 均已废弃并删除）。
- 身份 = 浏览器本地 16 字节随机 uid（`server/identity.py`），走 `X-Anchor-Uid` 头，
  只用于历史归属；拿别人 uid 能读其记录，是**弱身份**，不当权限边界。
- 额度 = **BYOK**：使用者在页面填自己的 Key，随 `/api/generate` 的 `llm` 块传入，
  服务端转手发出、不落盘不记录；环境变量保留为「站方通道」，前端会标明用的是哪种。
- 历史 = SQLite 单表（`server/store.py`），按 uid 隔离，接口按「可替换存储」写。

线上验收已跑通：intake（fr/es）→ 渲染 30 题 → 存/列/取/删历史 → PDF 17.8 KB；
BYOK 路径用本地假模型跑通（无环境变量、无真 Key，30 题 5144 字节 md）。

**为什么没做成「谁用谁消耗积分」**：云服务的模型调用以应用（发布者账号）为单位计配额，
SDK 明确不暴露调用量、剩余额度与计费，也没有「按访客扣费」的接口（见
`cloud-service/references/llm/management.md` 的 Not Exposed Through the SDK）。所以
「谁用谁掏」只能用使用者的 Key 实现，即 BYOK；积分体系只能自建记账，钱仍走平台外。
发布时踩到一个只在部署沙箱暴露的坑：`pyproject.toml` 里 `target-version = "py314"` 会让
`ruff format` 按 PEP 758 把 `except (A, B):` 压成 `except A, B:`，3.14 以下直接语法错误 ——
已钉回 `py311`。

下一步若要真正的云库与免密钥模型，需要重新开通云服务；激活弹窗出现时选择「允许」即可，
代码侧只需替换 `store.py` 的存储实现与 `llm.py` 的调用位置。历史库目前在沙箱内的
`.data/history.db`，跨发布是否保留取决于平台是否复用同一沙箱，不作保证。

## 12. 质量门与回归

沿用「闸门先行」的做法，新增三道：

- **intake 一致性**：随机 200 组状态，对比 `/api/answer` 与 `SkillSession.ask_next()` 的负载。
- **生成物闸门**：每份产物必须过 `validate_bank` + `corner_bank.verify` + `audit_script`；
  黄金样例 8 组（2 语言 × 圆桌/户外/三类场馆/混合水平）。
- **版式回归**：同一份 md 的 PDF 页数与关键锚点（题号、等级标签、表格行数）固定。

人工评审只看两件事：法语/西语是否地道、30 题递进是否合理。格式问题交给机器。

## 13. 风险与对策

| 风险                          | 等级 | 影响             | 对策                                                  |
| ----------------------------- | ---- | ---------------- | ----------------------------------------------------- |
| 云 LLM 结构化输出不稳         | 高   | 反复重试、体验差 | schema 严格 + 分段生成 + 只重试错段 + 服务端渲染兜底  |
| 沙箱重启丢本地文件            | 高   | 记录与题库丢失   | 记录只进云库；沙箱内不存唯一副本                      |
| 沙箱无 typst                  | 中   | 无法出 PDF       | 用 PyPI `typst` 包；仍失败则前端打印降级，md 不受影响 |
| 换域名导致云登录失效          | 中   | 登录全挂         | 始终复用 `applicationId`；`publicConfig` 不写死       |
| 两套真源漂移（技能包 vs Web） | 中   | 行为不一致       | 引擎只有 `engine/` 一份，包内为生成物；CI 跑 parity   |
| 免费额度 / 并发限制           | 中   | 生成排队或失败   | 串行队列 + 明确报错 + 单次生成上限                    |
| 模型把中文写进题库            | 低   | verify 失败      | 校验器已有 CJK 检测，失败即回传重试                   |
| 分享链接外泄                  | 低   | 内容外流         | 默认私有、token + 过期、可随时撤销                    |

## 14. 成本与运维

- 生成量按每周 4 次、每次 4 次模型调用估算，月调用约 70 次；单次输出 6–8k token，成本可忽略。
- 云资源只有数据库与少量文件存储；PDF 不建议长期堆在沙箱。
- 运维三件事：`/healthz` 探活、生成失败率、云库容量；日志不记邮箱与 token。

## 15. 待确认的四件事

| #   | 决策                                                      | 建议                                                   |
| --- | --------------------------------------------------------- | ------------------------------------------------------ |
| A   | 生成通道：浏览器免密钥 / 服务端自带 Key / 双通道          | 浏览器免密钥，另留 `ANCHOR_LLM_API_KEY` 作本地开发兜底 |
| B   | 登录范围：WorkBuddy 账号 + 邀请码 / 邮箱验证码 / 共享口令 | 最终改为**无登录**（uid 只归属历史），额度靠 BYOK      |
| C   | 两个技能包：保留镜像并冻结 / 立即删除                     | V1 保留镜像，Web 稳定一个版本后再删                    |
| D   | 题库：团队共享一份 / 每人私有草稿                         | 团队共享 + 生成时追加续号，符合现有题库语义            |

确认 A–D 之后，从 M0 开始：先出一个能打开的壳，把发布链路跑通，再往里填引擎。

## 附：工具链变更（2026-11-30）

原方案打算「前端零构建，原生 HTML/CSS/JS 直接托管」。实际落地时改成两件标准的包管理，
理由与代价一并记在这里：

| 项           | 之前                            | 现在                                                                                       |
| ------------ | ------------------------------- | ------------------------------------------------------------------------------------------ |
| Python 依赖  | 手写 `server/requirements.txt`  | 只在 `pyproject.toml`；`uv sync` 建仓库内 `.venv`，沙箱 `pip install .`（空 wheel 带依赖） |
| 前端         | 源码在 `server/web/`，直接托管  | 源码 `web/src`，Vite 构建到 `web/dist`，由 FastAPI 托管                                    |
| 部署         | `pip install` + `python run.py` | 不变（**产物入库，沙箱不需要 Node/pnpm**）                                                 |
| 新增闸门     | —                               | 「依赖声明」（代码 import ↔ pyproject）、「前端产物」（临时目录重建后逐字节比）            |

为什么不部署时构建：沙箱只保证一个 HTTP 端口和 pip，前端构建失败会让人站点直接打不开。
产物入库把失败点挪到本地闸门，代价是「改了前端忘了 build」——`dist_check.py` 就是为此存在，
它比 `git status` 可靠：只跟构建内容有关，不受未提交状态干扰。

`requirements.txt` 曾在中间版本存在过（`tools/reqsync.py` 从 `uv.lock` 导出给沙箱的 pip），
后来去掉了：多这一份文件就多一处漂移。现在 `pip install .` 直接读 `pyproject.toml`，
而「代码 import 了没声明」的风险由 `tools/deps_check.py` 反向检查兜住。
