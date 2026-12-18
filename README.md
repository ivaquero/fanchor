# fanchor

fanchor 是一个**外语活动主持词生成器**：为多人参与的语言角，生成可直接朗读的主持脚本。

先回答几个问题（场地、水平、语法点、话题等），即可得到一页主持词（圆桌 30 题 / 实地 5 站）
和一份生词表，支持导出朗读版 PDF。同一套引擎服务三门语言；新增语言只需加数据，不改代码：

| 语言包            | 语言     | 考试体系              |
| ----------------- | -------- | --------------------- |
| `fanchor-english` | 英语     | CEFR（B1–C2）         |
| `fanchor-french`  | 法语     | DELF / DALF（B1–C2）  |
| `fanchor-spanish` | 西班牙语 | DELE / SIELE（B1–C2） |

## 两种用法

### 1. 在线直接用

打开 <https://language-corner.app.workbuddy.host/?sharecode=NPQONZA6XA> 即可使用（链接已带分享码）。
无需安装，无需注册登录。

### 2. 在 WorkBuddy 对话中使用

把需要的语言包目录（`fanchor-english/`、`fanchor-french/`、`fanchor-spanish/`）整包复制到
`~/.workbuddy/skills/`，**重启客户端**后即可在对话中调用。

## 使用前须知

1. **分享码是唯一的钥匙**：链接里的 `?sharecode=…` 用于换取访问凭据，不带它整站返回 403。
   应用本身没有账号、邀请码或身份体系，拿到完整链接就能用。
2. **模型 Key 自己提供**：在页面「模型」处选服务商并填入对应 Key（内置 DeepSeek、通义千问、
   智谱 GLM、Kimi、硅基流动、火山方舟、OpenRouter 预设，也可填任意 OpenAI 兼容端点）。Key 仅随本次请求转发，服务端不保存、不写日志、不写回响应。未填 Key 且站方也
   未配置通道时，页面会明确提示只能使用样例，不会悄悄替换。
3. **记录只留在当前浏览器**：生成记录保存在浏览器本地（IndexedDB，库名 `fanchor.history`），
   服务端不存任何数据。换浏览器或清除站点数据后记录不可见，目前也不支持跨设备同步。

## 设计

### 四层结构

依赖单向朝下，没有环：

- **`web/`** —— 前端，原生 JS / CSS。持有两样只该留在浏览器里的东西：模型 Key（`localStorage`）
  与历史（IndexedDB）。
- **`server/`** —— FastAPI，纯计算、零存储。负责 HTTP 接口、三段式编排与 Key 转发。
- **`engine/`** —— 确定性引擎：草稿校验、题目编号、时间表、Markdown 与 PDF 全部在这里推导。
- **`data/<lang>/`** —— 语言数据：`profile.json` 加配置与题库，是唯一的内容来源。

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
模型只交结构化字段。所以「格式不对」是引擎里的 bug，「内容不好」才是模型的问题。

### 生成管线

一次生成分三段问模型（骨架 → 逐部分题目 → 生词表），**每段最多问两次**：首次输出不合格，
就把坏输出连同错误一起回传，第二次仍失败才放弃。模型端点走 OpenAI 兼容的 `/chat/completions`。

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

**模型只产出结构化草稿**（`data/draft.schema.v2.json`：题文、CEFR、提示词），题号、计数、
等级前缀、时间表与 Markdown 全部由引擎推导。模型写歪只会表现为字段级错误，`/api/render`
返回 422 并带 `errors[]`，前端可以原样丢回模型重试 —— 不会产出一份打不开的稿子。
契约错误（`DraftError`，422 `draft_invalid`）与渲染故障（`RenderError`）分开：前者是模型的问题，
后者是我们的 bug —— 混在一起就分不清该重试还是该改代码。

骨架是整条链路的岔路口，必须在第一次输出后立刻校验：

- `parts` 必须是**对象数组**；模型偶尔回字符串数组，直接取值会炸成 500，连重试的理由都没有。
- 段数必须等于档案声明的那一份：圆桌 `corner_parts`（三段）、实地 `stations`（五站）。
  少给不等同于「短一点」—— 让全部题目生成完再在 `/api/render` 拦下，是四五次白烧的调用。
- 稿件类型由**配置**决定（`field_visit.applies_to`），模型只有声明 `drill` 时才作数；
  否则一份「超市购物」会被悄悄写成 30 题围坐稿。

以上都归入 `llm_bad_outline`，进入可重试集合。

整条链路还有一个**总预算**（`FANCHOR_LLM_DEADLINE`，默认 240 秒）：一次生成是 5–7 次连续调用，
只设单次超时（180 秒）管不住总时长。每次调用前看剩余预算，并把单次超时钳到剩余量，
用完抛 `llm_timeout`。前端生成时另有「取消」按钮（`AbortController`），人不必一直盯着转圈。

### 朗读版 PDF

`corner_pdf.py` 的朗读版 PDF 走两条通道：PyPI `typst` 包优先，PATH 上的 `typst` CLI 兜底。
失败分两种：

- **两条通道都缺** → 503 `pdf_unavailable`：能力缺失，前端提示改用浏览器打印。
- **稿件自己编不出来** → 422 `pdf_invalid`：要改的是 md，不是环境。

分开的理由很实际：合成一个错误码，提示必然指错方向。两种都不影响 Markdown，稿件永远可以先拿走。
