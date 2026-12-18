# English 外语角包的架构与取值

> `SKILL.md` 的配套材料。`SKILL.md` 讲「怎么用」，本文讲「它由什么构成、谁读哪些字段、
> 本包的具体取值是什么」。改引擎、加语言、查某个字段被谁消费时读这一份。

## 技能包标准布局

```text
fanchor-english/
├── SKILL.md                    宿主读的说明书（流程 / 风格 / 方法论）
├── references/
│   ├── corner-architecture.md  本文件：布局、管线、字段消费方
│   └── field-visit.md          实地场景的取材与现场清单
├── assets/
│   ├── en-corner-config.json   唯一数据源（选项、时间、等级、题单）
│   ├── corner-config.schema.v1.json     编辑器 schema
│   └── question-bank.schema.v1.json     题库 schema
└── scripts/
    ├── identity.py             本包身份（包名 / 语言键 / 配置名 / 页眉）
    ├── profile.py              语言档案（把身份包成 Profile）
    ├── corner_config.py        读配置 + 全部结构校验 + 简报渲染
    ├── corner_skill.py         intake 编排（问什么、怎么记、何时完成）
    ├── corner_bank.py          题库：new / append / check / dump / verify
    ├── corner_pdf.py           md → 朗读版 PDF（typst）
    └── corner_audit.py         机械闸门：身份 / schema / 文档 ↔ 配置 / 题库
```

`scripts/` 下除 `identity.py` 外**全部逐字节**来自仓库根的 `engine/`：改引擎只改主源，
再跑 `python tools/sync_core.py` 同步；`--check` 只比不写。这条规则的理由是「整包可复制」——
包要能单独拷进宿主技能目录使用，就不能依赖仓库里的其它目录。

## 运行时管线

```text
identity.py ──> profile.py ──> corner_config.load_config()
                                   │
                     ┌─────────────┴──────────────┐
                     ▼                            ▼
            corner_skill（intake）        corner_bank（题库）
                     │                            │
              简报 en-corner-brief.md      题目块（dump）
                     └─────────────┬──────────────┘
                                   ▼
                          主持脚本 docs/en-*.md
                                   │
                                   ▼
                          corner_pdf（可选 PDF）
```

四段职责不重叠：

- `corner_config` **只读不写**：解析、校验、把 answers 渲染成简报文本。
- `corner_skill` **只问不生成**：按 `question_plan` 决定问什么，把答案写进 state 与记忆。
- `corner_bank` **只管题**：题的增删改查与三道闸门（结构 / 等级 / 纯度）。
- `corner_pdf` **只排版不改字**：题目与提示词一律从 md 取，故 PDF 与题库天然一致。

## 顶层键的消费方

| 键                   | 谁读                            | 读来做什么                                 |
| -------------------- | ------------------------------- | ------------------------------------------ |
| `meta`               | `corner_audit`、`corner_skill`  | 身份一致性、简报文件名、版本号             |
| `constraints`        | `corner_skill`、`corner_audit`  | 人数 / 时长 / 选项上限 / 拆组 / 提示词条数 |
| `grammar_points`     | `corner_skill`                  | Q4 一级选项、Q5 二级选项、按场地推荐       |
| `participant_levels` | `corner_skill`                  | Q6 选项                                    |
| `scales`             | `corner_skill`                  | Q8 选项；分钟合计的校验基准                |
| `topic_dimensions`   | `corner_skill`（提示用）        | 话题生成方法论                             |
| `topic_pool`         | `corner_skill`                  | Q7 题库选项 + 随机抽取                     |
| `scenarios`          | `corner_skill`                  | Q1 选项、推荐语法点、默认话题              |
| `cities` / `venues`  | `corner_skill`、`corner_bank`   | Q2 / Q3 两级选项、题库三段命名             |
| `field_visit`        | `corner_skill`、`corner_bank`   | 站点数、单站时长、站内节奏、题量区间       |
| `time_allocation`    | `corner_config`、`corner_audit` | 简报与 md 的「环节时间分配」表             |
| `vocab_targets`      | `corner_config`                 | 简报里的词汇量区间                         |
| `exam`               | `corner_config`、`corner_bank`  | 等级标签、rubric、家族前缀                 |
| `question_plan`      | `corner_skill`                  | 问什么、什么顺序、什么时候跳过             |
| `style`              | `corner_config`、`corner_pdf`   | 输出路径、词性分组、阶段标签、i18n 文案    |

**没有任何字段是「写着好看」的**：上表里每个键都有明确消费者，加字段前先确认它在表里；
不在表里的字段要么删掉，要么先补消费方。

## 本包实例取值

- 语言键 `en`，包名 `fanchor-english`，配置名 `en-corner-config.json`。
- 规模：≤10 人 / 90 分钟；两档（2–4 人默认、>4 人）。
- 题量：圆桌 30 题 3 部分（每题 3–5 个提示词）；实地 5 站、每站 2–3 题。
- 等级：CEFR B1–C2，标签形如 `(CEFR B2)`；英语角不绑 IELTS / TOEFL。
- 场地六类：圆桌、户外、历史博物馆、艺术博物馆、科技博物馆、超市购物。
- 三城九馆：London / Beijing / Shanghai × 历史 / 艺术 / 科技。
- 输出：`docs/en-{topic}.md`（相对文档仓库根，**不是**包根）。

## 预置题库

`assets/questions/` 随包附带 5 份起始题库，开箱即可复用。`bank_paths()` 按目录扫描，
**文件名即 slug**，代码里不登记清单；下表是给读者的清单（运行期新生成的题库由
`corner_bank.py new` 写入同一目录，不在此表）。

| 文件                                | 类型 | 话题 / 场地                  | 题量 |
| ----------------------------------- | ---- | ---------------------------- | ---- |
| `assets/questions/cinema.json`      | 圆桌 | Cinema                       | 31   |
| `assets/questions/food.json`        | 圆桌 | Food                         | 31   |
| `assets/questions/music.json`       | 圆桌 | Music                        | 31   |
| `assets/questions/supermarket.json` | 实地 | Supermarket（默认话题 Food） | 15   |
| `assets/questions/travel.json`      | 圆桌 | Travel                       | 31   |

## 按语法点的题型骨架

每条一级语法点给三档骨架，把 `{S}` 换成话题、再按档位打标签即可。一次生成只查其中几条。

| 语法点         | 第 1–3 题（B1）                                | 第 4–7 题（B1–B2）                                                 | 第 8–10 题（B2–C2）                                     |
| -------------- | ---------------------------------------------- | ------------------------------------------------------------------ | ------------------------------------------------------- |
| 时态与体       | 描述一次经历：_What did you do last…?_         | 对比两个时间点：_How has it changed since…?_                       | 反事实：_What would have happened if…?_                 |
| 情态动词       | 能力与许可：_Can you…? Do you have to…?_       | 推测：_Why might someone…?_                                        | 评价：_Should we have…? What must they be thinking?_    |
| 条件与假设     | 真实条件：_If it rains, what will you do?_     | 假设：_If you could change one thing about {S}, what would it be?_ | 反事实：_Had you known, would you still have…?_         |
| 从句与连接     | 限定：_Which {S} do you mean — the one that…?_ | 让步：_Although…, do you still…?_                                  | 名词性从句：_What strikes you most is that…_            |
| 名词与冠词     | 指认：_Where is the…? Is there a…?_            | 量化：_How much / many…?_                                          | 抽象：_What does {S} mean to society?_                  |
| 动词搭配与语态 | 搭配：_Do you enjoy…? When did you stop…?_     | 短语动词：_What do you put up with at…?_                           | 被动与使役：_How is {S} affected by…? Who has it done?_ |
| 常用碎片       | 比较：_Is {S} better than it used to be?_      | 疑问与省略：_So do I — and you?_                                   | 话语标记：_However…, on the other hand…_                |

## 两处「逐字节相同」的约定

1. **引擎**：`corner_config` / `corner_skill` / `corner_bank` / `corner_brief` /
   `corner_memory` / `corner_pdf` / `corner_audit` /
   `profile.py` 与主源逐字节相同，语言差异只能落在 `identity.py`。
   `engine/` 里的 `draft.py` / `render.py` / `sample.py` 只服务 Web 端，不进语言包。
2. **schema**：`corner-config.schema.v1.json` 与 `question-bank.schema.v1.json` 同样来自主源。

两条都靠 `tools/sync_core.py --check` 与 `tools/parity_check.py` 把守：前者比字节，
后者比结构（章节骨架、配置形状、按场地推荐标签）。绕过同步手改副本，闸门会红。

## 新增一门语言的成本

代码 0 行：引擎与 `Profile` 早就语言无关。

手写内容是四份：`assets/<lang>-corner-config.json`（语法点 / 话题 / 场馆 / 文案）、
`SKILL.md`（正文里的取值被审计逐条比对）、`references/` 两份、以及若干起始题库。
其中配置与 `SKILL.md` 必须**同时改**——只改一边，`corner_audit.py` 会报「取值未出现」。
