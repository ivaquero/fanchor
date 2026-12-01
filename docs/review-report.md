# fanchor 全仓库审查报告

> 审查日期：2026-11-30 · 审查方式：全仓库 · 全维度 · 关键路径式深审
> 执行：静态审读 + 实跑 `verify_all` 闸门 + 本地冒烟探测 + 线上只读探测
> 处置约定：**只报告，不修复**。本报告所有发现均未改动仓库代码。

---

## 0. 结论摘要

fanchor 的**核心架构承诺（服务端纯计算零存储、模型只出结构化草稿、引擎推导排版、单一真源、BYOK 与出站守卫、本机历史）在代码与运行时两个层面基本真实兑现**，质量闸门在正常环境下 28/28 全绿，线上部署存活且与仓库声明相符。仓库整体处于"可上线、可维护"的健康状态。

但审查在**闸门的兜底逻辑**上发现一处**阻断级**缺陷，在**生成管线、出站守卫、同步一致性**三条关键路径上各发现一处**严重**缺陷。这些缺陷的共同特征是：**文档承诺的防护在实现层面存在可被绕过或未被完全兑现的窗口**，且多数恰好落在"本机绿、线上炸"或"守卫存在但拦不彻底"的失效模式上。

**按严重度统计**：

| 严重度 | 数量 | 一句话概括                                                              |
| ------ | ---- | ----------------------------------------------------------------------- |
| 阻断   | 1    | `deps_check` 本地模块白名单被 `.venv` 污染，"import↔声明"防线可静默绕过 |
| 严重   | 3    | 总预算流式空窗 · SSRF DNS 重绑定 · parity_check 行尾归一化              |
| 一般   | 12   | 错误分类、契约漂移、覆盖盲区、校验强度不足等                            |
| 建议   | 20+  | 文档措辞、纵深防御、运维提示等                                          |

**建议的处置优先级**：阻断与 3 处严重应优先修复；一般级中涉及"守卫强度/契约准确性"的应纳入下一轮；建议级可随文档与运维顺手处理。

---

## 1. 审查范围与方法

- **对象**：fanchor 全仓库——`engine/`、`server/`、`web/`、`data/`（en/fr/es）、三个技能包、`tools/`、`docs/`、`pyproject.toml`/`uv.lock`、CI 配置。
- **维度**：① 正确性与安全 ② 文档-实现一致性 ③ 数据质量 ④ 工程质量。
- **深度**：关键路径式深审五条——生成管线、出站守卫、同步一致性、访问控制与历史、闸门覆盖盲区；数据质量单独成维度；其余模块抽查。
- **方法**：六路并行静态深审（子代理）+ 主代理亲自核验关键发现 + 实跑闸门 + 本地 TestClient 冒烟探测 + 线上只读探测。
- **基准**：文档（README、`docs/design.md`、`docs/standalone-plan.md`）即规格；冲突处查清事实后标注"代码缺陷 / 文档漂移"。

**事实基础**：

- 本机工具链九件（python/uv/ruff/ty/oxlint/oxfmt/rumdl/typst/node）全部在场。
- `verify_all` 28 步：**干净环境下 28/28 全绿、零跳过**（沙箱内曾报 5 个失败，经核实全部为沙箱临时区写权限与 node 子进程 spawn EPERM 的环境边界，非仓库问题）。
- 线上 `language-corner.app.workbuddy.host` 只读探测：`/healthz` 存活、`/api/profiles` 无分享码 403（平台分享码门生效）、带分享码返回三语言清单、`/api/capabilities` 返回 `llm:false/byok:true/mock:true`、根页与 `/app.js` 源码直出——与 README 声明相符。

---

## 2. 阻断级发现

### B1 ｜ `deps_check` 本地模块白名单被 `.venv` 污染，"import↔声明"防线可静默绕过

- **位置**：`tools/deps_check.py:68-71`（`_local_names`）、`:111`（判定）
- **描述**：`_local_names()` 用 `ROOT.rglob("*.py")` 递归收集**全部** `.py` 的 stem 作为"仓库内模块"白名单，但**没有套用第 34 行的 `SKIP_DIRS`**（`.venv` 被排除是 `_files()` 的事，白名单这里没排）。于是 `.venv/Lib/site-packages/` 里任何**传递依赖的同名 `.py`** 的 stem 都会进入白名单；第 111 行 `if module in stdlib or module in local: continue` 会让这些模块名被当作"仓库内模块"直接放行。
- **证据（主代理实证）**：本机 `.venv` 内实测存在 `fastapi/requests.py`、`starlette/requests.py`、`httpcore/_backends/anyio.py`；复现 `_local_names()` 后，`requests` 与 `anyio` **均在白名单内**（白名单总大小 348）。而 `requests`、`anyio` 均**未**声明在 `pyproject.toml`（`anyio` 仅为 fastapi/uvicorn 的传递依赖）。这意味着：若代码里写 `import requests`（根本不在 `uv.lock`）或 `import anyio`，`deps_check` 会直接 `continue`、退出 0。
- **影响**：该工具 docstring（`deps_check.py:4-8`）明确声称其目的是防"**本机绿、干净沙箱 ModuleNotFoundError**"，而此污染**恰好使这一失效模式无法被拦截**，且本地与 CI（`uv sync` 生成的 `.venv` 结构一致）**同时失守**。属于闸门核心承诺被击穿的阻断级缺陷。
- **判定**：代码缺陷（阻断）。
- **修复方向**（仅建议，未动手）：`_local_names()` 排除 `SKIP_DIRS`，或改为只按 `git ls-files` 计算仓库内模块名。

---

## 3. 严重级发现

### S1 ｜ 总预算钳制存在流式调用空窗，单次调用可突破总时限

- **位置**：`server/generate.py:65-83`（`_clamp_timeout`）、`server/llm.py:273-274`（`opener.open`）、`:328-349`（`_collect`）
- **描述**：文档承诺整次生成有总预算 `FANCHOR_LLM_DEADLINE`（默认 240s），"超了就抛 `llm_timeout`"。实现上 `_clamp_timeout` 把**单次 socket 超时**钳到剩余预算，预算≤1s 才抛。但传入 urllib 的 `timeout` 是**单个 socket 操作级**超时，而 SSE 逐帧累积的 `_collect` 在 `with` 块内持续读：只要上游以**间隔小于超时**的小块持续吐数据，**单次调用可无限拉长且永不触发超时**，`deadline` 只在**下一次 `_ask` 之前**才检查。
- **证据（主代理读码确认）**：`_clamp_timeout`（generate.py:75-82）只钳 `settings.timeout`，无整次调用级硬截止；`_collect`（llm.py:328-349）在 `opener.open` 的 `with` 块内循环读帧。
- **判定**：代码缺陷（严重）。一次生成实际可超过 240s，与文档承诺的"总时限"存在窗口。

### S2 ｜ SSRF 守卫存在 TOCTOU / DNS 重绑定窗口（校验与连接未绑定同一 IP）

- **位置**：`server/llm.py:140-170`（`check_base_url`）、`:273`（`opener.open`）、`:181-183`（重定向守卫）
- **描述**：`check_base_url` 用 `socket.getaddrinfo` 解析并校验 IP，但随后 `opener.open(request)` 是**再次按 hostname 解析并连接**，两者不是同一个 IP。文档（`llm.py:14-16`）承诺"先解析 DNS 再判 IP，否则 `127.0.0.1.nip.io` 能绕过"——这对**静态解析**成立（已验证），但**没有把实际连接固定到校验通过的那个 IP**。攻击者控制域名 DNS 时，可在校验时刻返回公网 IP、连接时刻返回内网/元数据 IP，形成重绑定绕过。重定向分支（`_PublicOnlyRedirect`）同样存在该窗口。
- **证据**：`llm.py:150` 的 `getaddrinfo` 仅用于判定；`:273` 用 `cfg.endpoint` 的 hostname 重新解析；代码中无"按校验过的 IP 直连 + 固定 Host 头"的钉扎逻辑。
- **判定**：代码缺陷（严重，设计级）。注：此发现由出站守卫与访问控制两条路径的审查**独立**报出，相互印证。
- **修复方向**（仅建议）：解析后直接用该 IP 建立连接、并用原始 Host 头请求，而非依赖 urllib 二次解析。

### S3 ｜ `parity_check` 的"逐字节一致"实际用文本模式哈希，行尾归一化使其承诺名存实亡

- **位置**：`tools/parity_check.py:51-64`（`_read`/`_sha`）、`:107-136`（Tier 1）
- **描述**：Tier 1 承诺"byte-identical: files declared identical must hash identical"，但 `_read` 用 `path.read_text(encoding="utf-8")` 读文本，Python 文本模式的通用换行会把 CRLF 归一化为 LF，`_sha` 哈希的是**归一化文本**而非原始字节——**行尾漂移对本层完全不可见**。
- **证据（主代理读码 + 审查代理实证）**：对真实文件 `assets/corner-config.schema.v1.json`（24146 字节、764 个 CRLF、0 裸 LF）实测：`read_text` 哈希 `6d96036e4bd3` ≠ `read_bytes` 哈希 `0315a8f24e17`。即同一份代码若一包 CRLF、另一包 LF，`parity_check` 判绿。
- **缓解因素**：主闸门 `sync_core --check` 用 `read_bytes`（`sync_core.py:168、:226`），同一漂移仍会被主闸门拦住，**并非完全失守**；但两道闸门比对口径不一致，`parity_check` 自身契约已破。
- **判定**：代码缺陷（严重）。

---

## 4. 一般级发现

### 生成管线

#### G1 ｜ 连接超时被误分类为 `llm_unreachable`

- 位置：`server/llm.py:279-284`。
- 描述：urllib 在**连接阶段**把 `socket.timeout` 包装为 `URLError`，被 `:279-282` 分支先捕获，报"连不上模型服务"；只有**读流阶段**的超时才落 `:283-284` 报 `llm_timeout`。两者均不可重试，不影响重试策略，但前端文案会把"超时"说成"连不上"。
- 判定：代码缺陷（分类小错）。

#### G2 ｜ `structure_hint` 写死"三个部分"

- 位置：`engine/prompt.py:193`。
- 描述：`f"全篇共 {total} 题（含破冰）：破冰 1 题 + 三个部分合计 {total-1} 题"`，而 `part_count` 取自档案 `corner_parts`（`:184`）并在模板里以"分 ${part_count} 个部分"（`:59`）下发；若某档案 `corner_parts≠3`，同一提示词内自相矛盾。当前三份档案均为 3，暂无实际影响。
- 判定：代码缺陷。

#### G3 ｜ 骨架段 schema 与该段提示词承诺的输出形状矛盾

- 位置：`engine/prompt.py:307-317`（对照 `:66-69`）。
- 描述：`_outline_schema` 直接复用完整 parts schema，要求每项 `required` 含 `questions` 且 `minItems=1`（`:371、:375`），但 `OUTLINE_USER` 要求模型只输出 `{"label","intro"}`（`:69`）。schema 字段实际不会发给模型（`llm.py:250-257` 的 payload 无 schema），运行时不会因此失败，但这是真实的 schema↔提示词脱节，按 `/api/prompt` 或 `/api/draft/schema` 自建客户端的契约会与生成端形状对不上。
- 判定：代码缺陷（契约定义不一致）。

### 出站守卫

#### G4 ｜ 未捕获的 500 响应不经过安全头中间件，会丢 CSP/nosniff 等头

- 位置：`server/app.py:253-258`（`security_headers` 中间件）。
- 描述：安全头通过 `@app.middleware("http")`（Starlette `BaseHTTPMiddleware`）下发。`HTTPException`/`ConfigError` 由内层 `ExceptionMiddleware` 处理，响应会回穿安全头中间件，头齐全；但**未捕获异常**会一路抛到最外层 `ServerErrorMiddleware`，其 500 响应在安全头中间件**之外**生成，`response.headers.update(SECURITY_HEADERS)` 不会执行，安全头缺失。
- 判定：代码缺陷（条件触发，取决于是否存在未捕获异常路径）。建议在 `ServerErrorMiddleware` 层或全局兜底处理器里也补安全头。

### 同步一致性

#### G5 ｜ 分发清单是硬编码枚举而非发现式，存在静默漏同步盲区

- 位置：`tools/sync_core.py:61-64、:91-97`（`SCHEMAS`/`ENGINE_EXTRA` 硬编码清单）+ `tools/parity_check.py:74-104`。
- 描述：一旦在 `assets/` 新增第三份 `*.schema.v1.json`、或在 `engine/` 新增被 `corner_*.py` 依赖的共享模块，`sync_core` 既不同步也不报"缺一份"，是静默盲区。`parity_check` 的 `BYTE_IDENTICAL_GROUPS` 是另一份手工维护的同名清单，与 `sync_core` 清单之间**没有单一真源**，两门禁清单本身会漂移。
- 判定：潜在漏同步路径，当前未触发。

#### G6 ｜ `identity_problems` 只检查身份常量"被定义"，不校验取值一致

- 位置：`tools/sync_core.py:195-205`。
- 描述：只检查 6 个身份常量"被定义"（正则 `^NAME =`），不检查其取值与 `data/<lang>/profile.json` 一致。若把某包 `identity.py` 的 `SKILL_NAME` 改成别的包名，`sync_core --check` 照样绿。取值一致性目前靠 `tests/test_engine.py:26-35` 与包内 `corner_audit.audit_identity` 兜底，不在同步闸门内。
- 判定：同步闸门对身份的校验偏弱，盲区真实存在但有测试补偿。

#### G7 ｜ 包内 `scripts/` 的"多余文件"检查两侧覆盖不对称

- 位置：`tools/sync_core.py:228-234`。
- 描述：包内 `scripts/` 的"多余文件"检查只 glob `corner_*.py`；手工塞进包的其它 `.py`（如 `helper.py`）不会被报。而 `assets` 侧 `data_problems`（`:142-158`）是全树集合差，能抓多余文件——两侧覆盖不对称。
- 判定：轻微盲区。

### 访问控制与历史

#### G8 ｜ `/api/prompt` 的 outline 段与 `/api/generate` 实际所用提示词不一致（契约轻微漂移）

- 位置：`server/app.py:333-356`（端点）vs `server/generate.py:190-206`（`_outline_prompt`）。
- 描述：`app.py:337-338` 承诺"三段提示词是生成管线的真源，`/api/generate` 内部用的就是它们"。但 `generate.py` 的 `_outline_prompt` 会在 `prompt_mod.outline()` 的 user 尾部**追加一段 meta 要求**（topic_label/title/grammar），即 `/api/generate` 真正发给模型的 outline 提示词 = 基础模板 + 追加段；而 `/api/prompt` 的 outline 阶段只返回基础模板。外部客户端按 `/api/prompt` 拼草稿会缺 meta 指令。
- 判定：不破坏功能与安全，但与"薄壳、不会单独漂移"的文档承诺存在偏差。建议 docstring 注明 outline 段另有 Web 端追加，或端点提供同款后处理版本。

### 闸门与 CI

#### G9 ｜ 行尾/表格检查验证的是工作树字节，不是已提交的 blob

- 位置：`tools/eolcheck.py:80-81`（walk 工作树、read_bytes，全程不碰 git）；对照 `tools/execbit.py:78`（读 `git ls-files -s` 索引模式）。
- 描述：`execbit` 查索引，提交内容与本地检查对象一致，两平台结论一致（已实测 Windows 上 11 个 shebang 文件全 100755、退出 0，承诺兑现）。`eolcheck` 查的是工作树：若提交的 blob 是 MIXED/裸 CR，而本地被某个 Windows 工具预先归一化过，**本地闸门绿、CI 干净检出才红**——即"行尾差异仍只能在 Linux(CI) 暴露"，与执行位待遇不同。精确表述应为"eolcheck 无索引级交叉校验，提交态行尾问题可被本地工作树掩盖"。
- 判定：盲区属实。

#### G10 ｜ `eolcheck` 对不可读文件静默跳过，且本地扫描集与 CI 不一致

- 位置：`tools/eolcheck.py:88-90`（`OSError` 只打印 unreadable 后 continue，不计入 bad，退出码仍 0）；`SKIP_DIRS`（`:32-45`）不含 `.workbuddy`。
- 证据：本机实测 `eolcheck.py .workbuddy` → 5 个文件全部 "unreadable (Permission denied)"，仍打印"全部纯净 ✓"退出 0。`.workbuddy` 被 `.gitignore` 忽略、CI 检出不存在，本地实际扫 147+5 个文件、CI 只扫 147 个。
- 判定：与 `execbit.py:126` "报不了的就是不能报绿"的原则相悖。

#### G11 ｜ 步骤表本身没有自锚定：`--strict` 拦不住"步骤被从表里删掉"

- 位置：`tools/verify_all.py:76-121`（`build_steps` 无任何步骤数/名称断言）；docstring `:17-20` 自认"`--strict` 只拦'跳过'，拦不到'没被加入'"。
- 描述：行尾/表格两步已无条件 append（`:111-120`），历史"CI 悄悄 24 步"问题已修；但没有任何机制保证未来重构不把某步从表里删掉，删一步闸门静默变短仍全绿。
- 判定：建议加一步自检（如 `--list` 输出步数/关键步骤名断言，或回归测试钉住 28 步清单）。

### 冒烟探测（主代理）

#### G12 ｜ BYOK 协议校验的 400 返回纯字符串错误体，与其它 LLM 错误的 `{code}` 结构不一致

- 位置：`server/app.py:427-428`。
- 描述：`base_url` 非 http(s) 时直接 `raise HTTPException(400, "base_url 要以 http:// 或 https:// 开头")`，`detail` 是**纯字符串**；而 SSRF 守卫（`check_base_url`）与其它 LLM 错误返回的是带 `code` 的结构化对象（如 `llm_bad_base_url`）。冒烟实测：`ftp://example.com` 被拦下返回 400，但错误体是纯字符串而非 `llm_bad_base_url`。**安全拦截本身完好**（400 正确），仅错误码结构不统一，前端按 `code` 分支时对协议错误无码可用。
- 判定：代码缺陷（轻微，错误结构不一致）。

---

## 5. 建议级发现（择要）

以下均为建议级，不阻断、不构成实质破约，可随文档与运维顺手处理。

### 生成管线

- `engine/prompt.py:104-108`：文档承诺"启动时断言占位符全部解析"，实现为**调用时**抛 `RuntimeError`，机制与文档描述不符（效果等价）。判定：文档漂移。
- `engine/prompt.py:60-62`："模板内不写死数字"仅部分兑现——风格性数字（"破冰题 1 道"、"6 词以内"、"2–3 句"）仍写死。判定：文档漂移。
- `server/llm.py:315-325`：去 `response_format` 重发的范围（400/404/415/422）比文档承诺的"仅 400"略宽（仍保留"点名字段"前提）。判定：文档漂移。
- `engine/draft.py:177` 对照 `engine/prompt.py:330-331`：提示词条数校验用配置 `hint_words_range`，schema 硬编码 3–5，当前三语言均 `[3,5]` 同步，但未来改范围时二者会静默分叉、无闸门拦截。判定：需验证（潜在脱节）。
- `engine/sample.py:46、:65`：选中的题库被 `load_bank` 读两遍。判定：轻微。

### 出站守卫

- `server/llm.py:367-373`：`_redact` 仅做精确子串替换，变形 Key（大小写/截断/URL 编码）仍可能进日志。判定：弱。
- `server/llm.py:133-170`：`check_base_url` 自身不校验 scheme，依赖调用方（`app.py:427`），纵深防御不足。判定：建议。
- `run.py:19-25`：`proxy_headers=True` + `forwarded_allow_ips="*"` 完全信任 `X-Forwarded-For`；本项目无基于来源 IP 的鉴权，不构成直接越权，但属可收紧的安全配置。判定：需验证。
- `server/llm.py:120-126`：`FANCHOR_LLM_ALLOW_PRIVATE=1` 一次打开**全部署**的 BYOK 内网通道，生产误开即成 SSRF 中继（链路本地仍被拒）。判定：建议在部署清单明示"仅开发环境开启"。
- `server/app.py:224-225`：生成并发闸是**进程内**信号量，多 worker 部署时 429 上限按 worker 数翻倍；当前单端口单进程部署无影响。判定：运维提示。
- `server/app.py:197`：`/api/docs` 暴露且被自家 CSP（`script-src 'self'`）挡死，Swagger UI 的外部 CDN 脚本加载不了，实际只有 curl 可用。判定：表面不一致。

### 同步一致性

- `tools/sync_core.py:34-36`：docstring 称"引擎里 `corner_pdf.py` 是 LF、其余是 CRLF"，实测 6 个分发引擎文件**全部 CRLF**（仅未分发的 `__init__.py` 是 LF），设计理由文字已过期。判定：文档漂移，无功能影响。
- `tools/sync_core.py:105-121`：`skill_name → data 目录` 是 dict 直填，无重名检测，若两个 `profile.json` 指向同一 `skill_name` 后者静默覆盖。当前 en/fr/es 唯一，未触发。判定：潜在布局缺陷。
- `data/draft.schema.v1.json` 这一跳：`engine/prompt.py:321` 内嵌同一份草稿 schema，副本关系只由 `tests/test_render.py:187-194` 语义比对守护，`sync_core` 完全不覆盖。判定：sync_core 覆盖范围之外的同步跳，当前有测试补偿。

### 访问控制与历史

- `server/app.py:563`：对已删存储端点发 **POST** 得到 405（由静态挂载拒绝方法）而非 404；承诺与测试只针对 GET。判定：守卫形态不统一，无实质破约。
- `server/__pycache__/`：残留 `auth.cpython-311.pyc`、`store.cpython-311.pyc` 等死 `.pyc`（对应 `auth.py`/`store.py` 已删），无"复活"风险但易误导读者。判定：建议清理。
- `web/history.js:84`：`listRuns` 排序用 `localeCompare`，混合时间格式时可能错位；当前数据源唯一，无实际危害。判定：建议。

### 数据质量

- `engine/corner_bank.py:344-346、:914`：文档称"模型把中文写进题库会被 **verify** 拦下"，实测中文注入后 `validate_bank_dict`（check/渲染闸门）能拦，但 `verify_md_text` 返回 0 条 drift、**不拦**。中文确实会被拦，但拦在 check/渲染而非 verify。判定：措辞与实现不符，建议改为"check/渲染闸门拦下"。
- `tools/fill_hints.py:6`：docstring 称"由 `corner_bank.add_hints` 复用计数同步逻辑写回"，但 `engine/corner_bank.py` 并无 `add_hints` 函数（计数同步函数是 `append_questions`），脚本实际直接写回。判定：文档串失实，功能无害。
- 16 份题库 `meta.source_doc` 指向 `docs/<lang>-<slug>.md`，但 `docs/` 只有 `design.md` 与 `standalone-plan.md`，源文档从未提交进 git；引擎只校验非空、不校验存在。判定：历史既有约定，非新缺陷。
- 6 份新种子题库 CEFR 为**按位置的合成分配**（`["B1"]*8+["B2"]*14+["C1"]*6+["C2"]*2`），非逐题难度实评；等级标注合理、递进清晰。判定：非缺陷，提示为合成分配。
- 提交 `7c19428` 信息"viaje.json 扩充"实为**提示词回填**，题数未变（es/viaje 30→30、fr/voyage 31→31、fr/projets-5ans 30→30）。判定：数据自洽，措辞略有出入。

### 闸门与 CI

- `tools/verify_all.py`/`tablecheck.py`/`eolcheck.py`：`--strict` 拦不住"空转绿"——步骤退出 0 但什么都没查（docs 无 md、全仓无文本文件、tests 为空时均退出 0）；当前均非空转，但结构上对"跑了但零覆盖"无感知。判定：建议级。
- `tools/verify_all.py:184`：`--fail-fast` 下摘要的"共 N 步"只统计已执行步数，失败即停时少报总步数。判定：诊断性问题。
- `.github/workflows/verify.yml:20、29`：CI action 用浮动主标签（`checkout@v7`、`setup-node@v7`），且本机工具版本（Scoop 任意版本）与 CI 钉版本无对照校验，"本机绿"的工具行为可能与 CI 不同。判定：建议级。

---

## 6. 已验证兑现的承诺（分路径）

以下承诺经**代码审读 + 运行时实测**双重验证，确认真实兑现。

### ① 生成管线

- 三段编排、每段最多问两次、坏输出连同错误回传一次、通道类错误不重试（`server/generate.py:35,103-131,40`）。
- 骨架先验在第一次之后、第二次之前：`parts` 必须对象数组、段数必须等于 `corner_parts`，均归 `llm_bad_outline` 进可重试集合（`generate.py:114-116,143-157`）。
- `response_format: json_object` + 老网关 400 点名字段时去字段重发一次（`server/llm.py:256-257,315-325`）。
- `DraftError`（422 `draft_invalid`，可回传模型）与 `RenderError`（我们的 bug）严格分离（`engine/render.py:421-433`；`server/app.py:368-380,467-475`）。
- 渲染出稿前双闸门（`validate_bank_dict` + `verify_md_text`），编号/计数/等级前缀/时间表全部由引擎推导，模型改不动（`engine/render.py:419-433`）。
- schema 与校验器现状一致：`prompt.draft_schema()` 与 `data/draft.schema.v2.json` 逐字段一致，cefr 枚举、hints 3–5 三处对齐（`engine/prompt.py:320-395`、`engine/corner_bank.py:57`、`engine/draft.py:36`）。
- `7c19428` 对 `sample.py` 的改动无回归：`_pick` 按"话题命中优先→同 kind 首份→files[0]"回退，题库 `topic_id` 与话题池口径一致、能命中（`engine/sample.py:42-56`）。

### ② 出站守卫与安全

- SSRF 判定看**解析后 IP**、不看字符串；链路本地 `169.254/16` 任何模式都拒绝；环回/私网仅 `FANCHOR_LLM_ALLOW_PRIVATE=1` 放行、公网放行（`server/llm.py:149-170`）。
- IPv6 / scope 后缀处理（`llm.py:158-159`）；重定向逐跳复检（BYOK 专属，`llm.py:173-183`）。
- Key `repr=False` 隐藏、不落盘/不进日志/不进响应，上游错误体不回显浏览器（`llm.py:93,295-312,367-373`；`server/app.py:131`）。
- 三项校验缺一或非 http(s) 当场 400；401/403 → `llm_auth`（`app.py:423-428`、`llm.py:301-309`）。
- 并发闸默认 3、拿不到槽立刻 429 `llm_busy` + `Retry-After: 20`、不排队，槽位在 `finally` 释放（`app.py:224-225,486-501`）。**冒烟实测**：第二请求 429 + `Retry-After: 20`，第一请求最终 200。
- 安全头齐全（CSP/`X-Frame-Options`/`nosniff`/`Referrer-Policy`），`web/` 无内联 `onclick=`、无内联脚本（`app.py:235-258`）。**冒烟实测**四头齐全。
- 两条通道优先级：BYOK 优先、环境变量兜底、都缺 503 `llm_unavailable`。**冒烟实测**无通道 503。

### ③ 同步一致性

- 三跳同步（引擎、schema、语言数据）**当前全部逐字节一致**（独立哈希比对 + `sync_core --check` + `parity_check` 三方印证）：engine 6 份 ↔ 三包 `scripts/` sha256 相同；根 assets 两份 schema ↔ `data/<lang>/assets` ↔ 三包 assets 全同；`data/<lang>/assets` ↔ `<包>/assets` 全树递归无缺失/多余/差异。
- `7c19428` 新题库在 `data/` 与各包两侧逐字节一致，没有只加一边。
- 语言身份只落在各包 `scripts/identity.py`，Web 端经 `data/<lang>/profile.json`，与承诺一致。
- `engine/` 的 `draft.py/prompt.py/render.py/sample.py` 不同步到包属**有意的分发范围**（包内 `corner_*.py` 不消费这些模块），非漏同步。

### ④ 访问控制、零存储与历史

- 无登录、接口不设门、无身份：全部路由无鉴权依赖，全仓库无 `Set-Cookie`。
- 老邀请码机制（`FANCHOR_TEAM_CODES`/`FANCHOR_SECRET`/`team-codes.json`）代码中零引用、文件不存在。
- `/api/history*` **真 404** 且测试真断言（`tests/test_api.py:29-33`）。**冒烟实测** `/api/history`、`/api/history/list`、`/api/history/runs` 全 404。
- 服务端零存储：请求路径无持久写盘，记忆落盘仅在 `persist_memory=True` 时（服务端显式传 `False`）；唯一磁盘 I/O 是 `/api/pdf` 的 OS 临时目录（自动清理）。
- IndexedDB 历史：库 `fanchor.history`、表 `runs`，列表只带元信息、正文按 id 单独取，换浏览器=换个人，存储不可用时提示"历史没存上"且答题/生成照常。
- `/api/draft/schema` 与 `/api/prompt` 是薄壳（直接返回 `engine/prompt.py` 的纯函数结果），前端确实不调用。

### ⑤ 闸门与 CI

- 28 步与分组与文档逐条对上；行尾/表格步骤**无条件入表**，历史"CI 悄悄 24 步"问题已消除。
- `execbit` 直接读 `git ls-files -s` 索引模式，`--fix` 只改索引不动 blob，Windows 实测通过、两平台结论一致。
- CI 真用 `--strict`，干净环境装**钉住版本**的 oxlint/oxfmt/ruff/ty/rumdl，缺工具→skip→`--strict` 响亮红。
- Python 3.11 三线对齐：`.python-version=3.11`、`requires-python>=3.11`、ruff `target-version=py311`、CI 3.11 四处一致；`py314` 教训已记录。
- 依赖单一来源：无 `requirements.txt`，`uv.lock` 存在，`packages=[]` 刻意不打包。

### 数据质量

- `data/{en,fr,es}` 下 **16 份题库全部通过真实引擎闸门**（`validate_bank` + 各语言实际配置）。
- 6 份新种子题库内容通顺、纯目标语言、无中文串味、等级递进合理、提示词到位（每题 4 条，在 `[3,5]` 内）。
- 全量脚本扫描均为纯拉丁字母，无 CJK/西里尔/阿拉伯等非目标字符；CJK 注入实测可被 check/渲染闸门拦截。
- `data/` 与三个技能包 `assets/` 的题文+提示词+cefr **逐题一致（0 处差异）**。

---

## 7. 运行时探测结果（主代理执行）

### 本地冒烟探测（FastAPI TestClient + 假上游，26/27 通过）

核心运行时承诺全部实测兑现：

- **三段式生成管线端到端跑通**：假上游跑完整"骨架→逐部分→生词"，`/api/generate` 返回 200、出稿，`info` 显示 `parts=[10,10,9]`、vocab=3，`stats` 题数=30、部分=3。
- **SSRF 守卫四类拦截全中**：环回 `127.0.0.1`、私网 `10.x`、链路本地 `169.254`、`127.0.0.1.nip.io`（解析到环回）全部 400 `llm_bad_base_url`。
- **并发闸**：并发=1 时第二请求 429 `llm_busy` + `Retry-After: 20`，第一请求最终 200（`finally` 释放槽位）。
- **历史端点**：`/api/history`、`/api/history/list`、`/api/history/runs` 全 404。
- **PDF 双通道**：坏稿 422 `pdf_invalid`，好稿 200 出 `application/pdf` 89727 字节。
- **intake/通道**：intake 未完成 409，无通道 503 `llm_unavailable`。
- **安全头**：CSP（含 `script-src 'self'`）、`X-Frame-Options: DENY`、`nosniff`、`Referrer-Policy: no-referrer` 齐全。
- **唯一"失败"项**：`ftp://` 协议校验返回纯字符串错误体（非 `llm_bad_base_url` 结构），安全拦截本身正确，属 G12 错误结构不一致。

### 线上只读探测（language-corner.app.workbuddy.host）

- `/healthz` → 200 "Pod alive"（存活）。
- `/api/profiles` 无分享码 → 403「链接不完整」（平台分享码门生效）；带分享码 → 200，返回 en/es/fr 三语言清单，字段与仓库声明一致。
- `/api/capabilities` → 200 `{"llm":false,"model":"","byok":true,"mock":true}`，与 README「云服务激活被拒、BYOK 可用」声明相符。
- 根页 200、标题相符；`/app.js` 200 源码直出，印证"前端无构建"。
- 注：线上探测仅作旁证，部署版本可能与仓库当前代码存在时间差，不替代代码审查。

---

## 8. 审查覆盖与局限

- **覆盖**：六路并行深审覆盖五条关键路径 + 数据质量维度；主代理亲自核验了全部阻断/严重发现（读码 + 实证）；闸门基线、本地冒烟、线上探测三层运行时验证。
- **局限**：
  - 审查以文档为规格、以代码与运行时为证据；未做真机多用户并发压测、未接真实模型 Key 跑端到端生成（用假上游替代）。
  - 首次派出的出站守卫审查代理返回乱码、不可用，已重派并完成，本报告采用重派后的干净结论。
  - 部分子代理受限于本机 shell 无 python，改用 grep/read 直接核对原始 JSON，结论不受影响。
  - 线上探测受平台分享码与网络限制，未做完整功能验证。

---

## 9. 处置建议（按优先级）

1. **阻断（必修）**：B1 `deps_check` 白名单污染——`_local_names()` 排除 `SKIP_DIRS` 或改用 `git ls-files`。这是唯一会直接让"本机绿、线上炸"失效模式漏网的缺陷。
2. **严重（应修）**：S1 总预算流式空窗（在 `_collect` 加整次调用级硬截止）、S2 SSRF DNS 重绑定（解析后按已校验 IP 直连 + 固定 Host 头）、S3 parity_check 行尾归一化（改用 `read_bytes` 哈希，与 `sync_core` 口径对齐）。
3. **一般（纳入下一轮）**：G1–G12 中涉及守卫强度与契约准确性的（G2、G3、G4、G8、G11）优先；其余随迭代处理。
4. **建议（顺手处理）**：文档措辞、纵深防御、运维提示类，可在改文档或提交信息时一并修正。

> 本报告遵循"只报告、不修复"约定，未对仓库代码做任何改动。
