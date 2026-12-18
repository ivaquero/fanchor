import * as db from "./history.js";

const $ = (sel, root = document) => root.querySelector(sel);

// localStorage 本身在隐私模式 / 沙箱 iframe 里会直接抛 SecurityError，配额满时 setItem 也会抛。
// 任何一处裸调用都可能让整个模块求值失败（ topping 的 state.lang 就是顶层读）。统一走这一层：
// 失败降级到内存，并只提示一次 —— 本次会话还能用，刷新后丢失，明确告知而不是静默。
const memStore = new Map();
let storageWarned = false;
function storageWarn() {
  if (storageWarned) return;
  storageWarned = true;
  toast("本机存储不可用，本次进度只保留在当前页面");
}
function safeGet(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    storageWarn();
    return memStore.get(key) ?? null;
  }
}
function safeSet(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {
    storageWarn();
    memStore.set(key, value);
  }
}
function safeRemove(key) {
  memStore.delete(key);
  try {
    localStorage.removeItem(key);
  } catch {
    storageWarn();
  }
}

// localStorage 里的 JSON 可能是旧版本残留或手工改坏的：一处坏数据不该让整个向导起不来。
// 三处用法都期望对象，所以非对象形状与解析失败一起回落到 fallback。
function readJson(key, fallback) {
  try {
    const raw = safeGet(key);
    if (!raw) return fallback;
    const value = JSON.parse(raw);
    return value && typeof value === "object" && !Array.isArray(value) ? value : fallback;
  } catch {
    return fallback;
  }
}

/* ---------------- 本机身份 ---------------- */

// 没有登录，也没有 uid：历史记录只存在这台浏览器里（IndexedDB），服务端不认识人。
// 换浏览器、清站点数据，就等于换了一个人 —— 这是「服务端无状态」的代价，写在界面上。
const DEVICE = "本机";

/* ---------------- 自带 Key（BYOK） ---------------- */

// 只存本机浏览器；生成时随请求发给服务端转发，不落盘。
//
// 预设只负责带出「接口地址 + 默认模型」，两项都能改。服务端只认 OpenAI 兼容的
// `/chat/completions`（流式 SSE，`response_format: json_object`，不认时自动退回普通模式），
// 下面这些厂商都提供该协议；`hint` 是选中时显示在表单里的一句说明。
const PRESETS = {
  deepseek: {
    label: "DeepSeek",
    base: "https://api.deepseek.com/v1",
    model: "deepseek-v4-flash",
    hint: "在 DeepSeek 开放平台创建 API Key；模型可改为 deepseek-v4-pro。",
  },
  qwen: {
    label: "通义千问 · 阿里云百炼",
    base: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    model: "qwen-plus",
    hint: "在阿里云百炼控制台创建 API Key；国际站把地址换成 https://dashscope-intl.aliyuncs.com/compatible-mode/v1。",
  },
  zhipu: {
    label: "智谱 GLM",
    base: "https://open.bigmodel.cn/api/paas/v4",
    model: "glm-4.5-flash",
    hint: "在智谱开放平台创建 API Key；glm-4.5-flash 免费，也可换成 glm-5.3 等。",
  },
  moonshot: {
    label: "Moonshot / Kimi",
    base: "https://api.moonshot.cn/v1",
    model: "kimi-k3",
    hint: "在 Kimi 开放平台创建 API Key；模型可换成 kimi-k2.6。",
  },
  siliconflow: {
    label: "硅基流动 SiliconFlow",
    base: "https://api.siliconflow.cn/v1",
    model: "deepseek-ai/DeepSeek-V3",
    hint: "模型名要带组织前缀（如 Qwen/Qwen3-…、deepseek-ai/DeepSeek-V3），以模型广场为准。",
  },
  volcengine: {
    label: "火山方舟 · 豆包",
    base: "https://ark.cn-beijing.volces.com/api/v3",
    model: "doubao-2.0-pro-256k",
    hint: "模型填方舟控制台的模型 ID 或推理接入点 ID（ep-…）。",
  },
  openrouter: {
    label: "OpenRouter",
    base: "https://openrouter.ai/api/v1",
    model: "",
    hint: "模型名形如 厂商/模型，以 OpenRouter 模型列表为准；一把 Key 可调多家模型。",
  },
  custom: {
    label: "自定义 / 自建",
    base: "",
    model: "",
    hint: "任何 OpenAI 兼容的 /chat/completions 端点都行；本机服务（Ollama 等）需部署者设置 FANCHOR_LLM_ALLOW_PRIVATE=1。",
  },
};

function llmCfg() {
  const saved = readJson("fanchor.llm", {});
  return {
    preset: saved.preset || "deepseek",
    base: saved.base || "",
    model: saved.model || "",
    key: saved.key || "",
  };
}

function hasKey() {
  const cfg = llmCfg();
  return Boolean(cfg.base && cfg.model && cfg.key);
}

const state = {
  profiles: [],
  lang: safeGet("fanchor.lang") || "",
  answers: {},
  memory: {},
  payload: [],
  progress: {},
  trail: [], // 已翻过的向导屏快照：上一步从栈顶原地恢复，不向服务端重放
  brief: "",
  error: "",
  draft: null,
  md: "",
  bank: null,
  stats: null,
  warnings: [],
  mock: false,
  source: "",
  llmReady: false,
  busy: false,
  savedMd: "",
  genToken: 0, // 生成代次：切语言/切换流程时递增，让在途结果失效（F1/F2）
  activeAbort: null, // 会话级取消入口：切页/切语言时调用，不依赖具体按钮是否还在 DOM
};

// 每次请求都带超时：没有它，上游一挂 fetch 就永不 settle，state.busy 只在 finally
// 复位，界面看着像死机。外部 signal（取消按钮）与内部超时合并成一个信号。
//
// 这是全站唯一的出网入口：PDF（二进制响应）与首屏的两个 GET 复用不了 api()，
// 但必须复用这套 signal + 超时 + 收尾，否则漏掉的分支一挂就永久停在「正在…」上。
async function request(path, init = {}, { signal, timeoutMs = 30000 } = {}) {
  const ctl = new AbortController();
  const relay = () => ctl.abort(signal.reason);
  if (signal) {
    if (signal.aborted) ctl.abort(signal.reason);
    else signal.addEventListener("abort", relay, { once: true });
  }
  const timer = setTimeout(
    () => ctl.abort(new DOMException("请求超时", "TimeoutError")),
    timeoutMs,
  );
  try {
    return await fetch(path, { ...init, signal: ctl.signal });
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", relay);
  }
}

async function api(path, body, opts = {}) {
  const res = await request(
    path,
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    },
    opts,
  );
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = data.detail;
    let message = `请求失败（${res.status}）`;
    if (typeof detail === "string") message = detail;
    else if (detail?.errors?.length) message = detail.errors.slice(0, 3).join("；");
    else if (detail?.message) message = detail.message;
    const err = new Error(message);
    err.status = res.status;
    err.code = typeof detail === "object" && detail ? detail.code || "" : "";
    err.detail = detail;
    err.retryAfter = Number(res.headers.get("Retry-After")) || 0;
    throw err;
  }
  return data;
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== undefined && value !== null) node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined) continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
}

async function copyText(text, okMessage) {
  try {
    await navigator.clipboard.writeText(text);
    toast(okMessage);
  } catch {
    toast("复制失败：浏览器不允许访问剪贴板，请手动选中文本复制");
  }
}

function toast(message) {
  let node = $(".toast");
  if (!node) {
    node = el("div", { class: "toast", role: "status", "aria-live": "polite" });
    document.body.append(node);
  }
  node.textContent = message;
  node.classList.add("show");
  clearTimeout(node._timer);
  node._timer = setTimeout(() => node.classList.remove("show"), 2200);
}

/* ---------------- 顶栏 ---------------- */

// 目标语言的自称由服务端 `/api/profiles` 的 `native` 给出（Français / Español /
// English）。原先这里写死「fr ? Français : Español」，加第三门语言时按钮会跟着错。
function langLabel(lang) {
  const profile = state.profiles.find((p) => p.lang === lang);
  return profile?.native || profile?.name || lang;
}

function renderLangs() {
  const box = $("#langs");
  box.replaceChildren();
  for (const profile of state.profiles) {
    box.append(
      el(
        "button",
        {
          type: "button",
          "aria-pressed": String(profile.lang === state.lang),
          onclick: () => chooseLang(profile.lang),
        },
        langLabel(profile.lang),
      ),
    );
  }
  $("#footLang").textContent = state.lang
    ? state.profiles.find((p) => p.lang === state.lang)?.name || ""
    : "";
  document.body.dataset.lang = state.lang;
}

/* ---------------- 顶栏与模型设置 ---------------- */

function renderWho() {
  const box = $("#who");
  if (!box) return;
  box.replaceChildren(
    el("button", { class: "who-btn", type: "button", onclick: () => showHistory() }, "历史"),
    el(
      "button",
      {
        class: `who-btn${hasKey() ? "" : " ghost"}`,
        type: "button",
        title: "模型通道：填自己的 Key，额度算自己的",
        onclick: () => renderSettings(),
      },
      hasKey() ? "模型 · 已配" : "模型",
    ),
    el("span", { class: "who-name", title: "历史记录只存在这台浏览器里" }, DEVICE),
  );
}

function renderSettings(notice = "") {
  leaveFlow();
  const saved = llmCfg();
  const savedMeta = PRESETS[saved.preset] || PRESETS.custom;
  const preset = el(
    "select",
    {},
    Object.entries(PRESETS).map(([value, meta]) =>
      el("option", { value, selected: value === saved.preset ? "selected" : null }, meta.label),
    ),
  );
  const hint = el("p", { class: "hint" }, savedMeta.hint || "");
  const base = el("input", {
    type: "url",
    value: saved.base || savedMeta.base || "",
    placeholder: savedMeta.base || "https://…/v1",
    autocomplete: "off",
    spellcheck: "false",
  });
  const model = el("input", {
    type: "text",
    value: saved.model || savedMeta.model || "",
    placeholder: savedMeta.model || "模型名",
    autocomplete: "off",
    spellcheck: "false",
  });
  const key = el("input", {
    type: "password",
    value: saved.key || "",
    placeholder: "sk-…",
    autocomplete: "off",
    spellcheck: "false",
  });
  preset.addEventListener("change", () => {
    const meta = PRESETS[preset.value] || PRESETS.custom;
    base.value = meta.base;
    model.value = meta.model;
    base.placeholder = meta.base || "https://…/v1";
    model.placeholder = meta.model || "模型名";
    hint.textContent = meta.hint || "";
  });

  const error = el("p", { class: "error", role: "alert", "aria-live": "assertive" }, "");
  const save = el("button", { class: "btn", type: "submit" }, "保存到本机");
  const clear = el(
    "button",
    {
      class: "btn ghost",
      type: "button",
      onclick: () => {
        safeRemove("fanchor.llm");
        renderWho();
        toast("已清除本机的 Key");
        renderSettings();
      },
    },
    "清除 Key",
  );
  const back = el(
    "button",
    {
      class: "btn ghost",
      type: "button",
      onclick: () => (state.brief ? renderBrief() : startFlow()),
    },
    "返回",
  );

  const form = el(
    "form",
    { class: "form-card" },
    el("p", { class: "eyebrow" }, "MODEL"),
    el("h1", {}, "用你自己的模型 Key"),
    el(
      "p",
      { class: "lede" },
      "调用从这台浏览器发起的额度算在你自己的账号上：谁用谁掏。Key 只存在本机浏览器，生成时随请求转发给服务商，服务端不落盘、不记录。",
    ),
    el("label", { class: "field" }, el("span", {}, "服务商"), preset),
    hint,
    el("label", { class: "field" }, el("span", {}, "接口地址"), base),
    el("label", { class: "field" }, el("span", {}, "模型"), model),
    el("label", { class: "field" }, el("span", {}, "API Key"), key),
    notice ? el("p", { class: "hint" }, notice) : null,
    error,
    el("div", { class: "actions" }, save, clear, back),
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!base.value.trim() || !model.value.trim() || !key.value.trim()) {
      error.textContent = "三项都要填：接口地址、模型、Key";
      return;
    }
    safeSet(
      "fanchor.llm",
      JSON.stringify({
        preset: preset.value,
        base: base.value.trim(),
        model: model.value.trim(),
        key: key.value.trim(),
      }),
    );
    renderWho();
    toast("已保存到这台设备");
    if (state.brief) renderBrief();
    else startFlow();
  });
  $("#app").replaceChildren(form);
  window.scrollTo({ top: 0, behavior: "smooth" });
}

/* ---------------- 入口 ---------------- */

// 首屏那枚「十席环」：十个点围成一圈，朱红那颗是「你」，墨黑那颗是主持人。
// 纯装饰（aria-hidden），不承载任何真实数据 —— 只说清「这是十人以内的圆桌」。
function seatRing() {
  const ring = el("div", { class: "seat-ring", "aria-hidden": "true" });
  for (let i = 0; i < 10; i += 1) ring.append(el("span"));
  return ring;
}

function renderPick() {
  const head = el(
    "div",
    { class: "sheet-head pick-head" },
    el("p", { class: "eyebrow" }, "FANCHOR"),
    el("h1", {}, "把一次外语角，准备成一页可朗读的脚本"),
    el(
      "p",
      { class: "lede" },
      "选场地、定语法点、挑话题，生成带等级标注的讨论题与主持词。先选一门语言。",
    ),
    seatRing(),
  );
  const cards = el("div", { class: "pick" });
  for (const profile of state.profiles) {
    cards.append(
      el(
        "button",
        { class: "pick-card", type: "button", onclick: () => chooseLang(profile.lang) },
        el("strong", {}, profile.name),
        el("span", {}, profile.name_en || ""),
        el("span", { class: "exam" }, profile.exam || "CEFR"),
      ),
    );
  }
  $("#app").replaceChildren(head, cards);
}

async function chooseLang(lang, force = false) {
  if (lang === state.lang && state.payload.length && !force) return;
  // 让在途生成的快照失效并中断请求：结果回来时代次已变，不串语言、不写错历史。
  leaveFlow();
  state.lang = lang;
  state.answers = {};
  state.memory = readJson(`fanchor.memory.${lang}`, {});
  state.trail = [];
  state.brief = "";
  state.error = "";
  safeSet("fanchor.lang", lang);
  renderLangs();
  await loadStep([], { initial: true });
}

/* ---------------- 向导 ---------------- */

// 答题是 `{语义键: [选项id]}`，数组要逐键复制：浅拷贝共享数组引用，回滚后面的状态
// 会把快照一起改掉。memory 是 JSON 形状的嵌套对象，整份克隆即可。
const cloneAnswers = (answers) =>
  Object.fromEntries(
    Object.entries(answers || {}).map(([k, v]) => [k, Array.isArray(v) ? [...v] : v]),
  );
const cloneJson = (value) => JSON.parse(JSON.stringify(value ?? {}));

async function loadStep(submits, { initial = false, screen = null } = {}) {
  const nextButton = document.querySelector('.actions .btn[data-step="next"]');
  const prevButton = document.querySelector('.actions .btn[data-step="prev"]');
  if (initial) {
    $("#app").replaceChildren(el("section", { class: "loading" }, "正在准备下一题…"));
  } else {
    if (nextButton) {
      nextButton.disabled = true;
      nextButton.textContent = "正在准备…";
    }
    if (prevButton) prevButton.disabled = true;
  }
  try {
    const data = await api("/api/answer", {
      lang: state.lang,
      answers: state.answers,
      memory: state.memory,
      submits,
    });
    state.answers = data.answers;
    state.memory = data.memory;
    state.progress = data.progress;
    state.payload = data.payload;
    if (screen) state.trail.push(screen);
    safeSet(`fanchor.memory.${state.lang}`, JSON.stringify(state.memory));
    if (data.done) {
      await showBrief();
    } else {
      renderWizard();
    }
  } catch (err) {
    state.error = err.message;
    if (nextButton) {
      nextButton.disabled = false;
      nextButton.textContent = "下一步";
    }
    if (prevButton) prevButton.disabled = !state.trail.length;
    renderWizardError(err.message);
  }
}

function progressChips() {
  const box = el("div", { class: "progress" });
  const p = state.progress || {};
  const push = (label, value, tone) => {
    if (!value || (Array.isArray(value) && !value.length)) return;
    const text = Array.isArray(value) ? value.join(" · ") : value;
    box.append(
      el("span", { class: "chip", "data-tone": tone || "" }, `${label} `, el("b", {}, text)),
    );
  };
  push("场地", p.scenario, "accent");
  push("水平", p.level);
  push("规模", p.scale);
  push("语法", p.grammar);
  push("话题", p.topics);
  return box;
}

function optionNode(item, opt, picked = []) {
  const input = el("input", {
    type: item.multiSelect ? "checkbox" : "radio",
    name: item.id,
    value: opt.value,
  });
  input.checked = picked.includes(opt.value);
  const label = el(
    "label",
    { class: `opt${item.multiSelect ? " multi" : ""}` },
    input,
    el("span", { class: "tick" }),
    el(
      "span",
      { class: "label" },
      opt.label,
      opt.recommended ? el("span", { class: "star" }, "推荐") : null,
    ),
    opt.description ? el("span", { class: "desc" }, opt.description) : null,
  );
  input.addEventListener("change", () => {
    if (item.multiSelect) {
      const card = label.closest(".q");
      const max = groupLimit(card);
      if (max && groupCount(card.dataset.key) > max) {
        input.checked = false;
        toast(`最多选 ${max} 个`);
      }
    } else {
      const custom = label.closest(".q").querySelector("[data-custom]");
      if (custom) custom.value = "";
    }
    state.error = "";
  });
  return label;
}

function groupCards(key) {
  return [...document.querySelectorAll(".q")].filter((c) => c.dataset.key === key);
}

function groupLimit(card) {
  // 限额是 payload 里的结构化字段，渲染时写进 dataset；文案只给人看，不反过来当数据源。
  return Number(card.dataset.max) || 0;
}

function groupCount(key) {
  let count = 0;
  for (const card of groupCards(key)) {
    count += card.querySelectorAll("input:checked").length;
    const custom = card.querySelector("[data-custom]");
    if (custom?.value.trim()) count += 1;
  }
  return count;
}

function customNode(item, value = "") {
  const input = el("input", {
    type: "text",
    "data-custom": "1",
    value,
    placeholder: item.multiSelect ? "也可以补充自定义项" : "也可以直接输入自定义项",
    "aria-label": "自定义",
  });
  input.addEventListener("input", () => {
    if (!input.value.trim()) return;
    const card = input.closest(".q");
    if (!item.multiSelect) {
      for (const box of card.querySelectorAll("input[type=radio]")) {
        box.checked = false;
      }
    } else {
      const max = groupLimit(card);
      if (max && groupCount(card.dataset.key) > max) {
        input.value = "";
        toast(`最多选 ${max} 个`);
        return;
      }
    }
    state.error = "";
  });
  return el("div", { class: "custom" }, input);
}

function renderWizard(prefill = null) {
  // 每一屏都要有一个 h1：向导原先直接从题组开始，整页没有标题（读屏器与目录都缺锚点）。
  const head = el(
    "div",
    { class: "sheet-head" },
    el("p", { class: "eyebrow" }, "SETUP"),
    el("h1", {}, "先把场地、水平与话题定下来"),
    el(
      "p",
      { class: "lede" },
      "每一屏只问一组：选完点「下一步」，要改前面的选择就点「上一步」。标着「推荐」的是这套等级的常用值。",
    ),
  );
  const nodes = [head, progressChips()];
  for (const item of state.payload) {
    const picked = Array.isArray(prefill?.[item.id]) ? prefill[item.id] : [];
    const card = el("section", {
      class: "q",
      dataset: {
        id: item.id,
        key: item.parent_key,
        max: item.maxChoices ? String(item.maxChoices) : "",
      },
    });
    const meta = [];
    meta.push(item.multiSelect ? "可多选" : "单选");
    if (item.maxChoices) meta.push(`最多 ${item.maxChoices} 个`);
    if (item.allowCustom) meta.push("可自填");
    card.append(
      el(
        "div",
        { class: "q-head" },
        el("span", { class: "q-tag" }, item.header),
        el("h2", { class: "q-title" }, item.question),
      ),
      el("p", { class: "q-hint" }, meta.join(" · ")),
    );
    const opts = el("div", { class: "opts" });
    for (const opt of item.options) opts.append(optionNode(item, opt, picked));
    card.append(opts);
    if (item.allowCustom) {
      // 自填文本不是任何选项的 value：恢复时落回输入框，别被当成无效选项丢掉。
      const known = new Set(item.options.map((o) => o.value));
      const customText = picked.find((v) => !known.has(v)) || "";
      card.append(customNode(item, customText));
    }
    nodes.push(card);
  }

  const error = el(
    "p",
    {
      class: "error",
      role: "alert",
      "aria-live": "assertive",
    },
    state.error || "",
  );
  const back = el(
    "button",
    {
      class: "btn ghost",
      type: "button",
      dataset: { step: "prev" },
      disabled: state.trail.length ? null : "disabled",
      onclick: () => goBack(),
    },
    "上一步",
  );
  const next = el(
    "button",
    {
      class: "btn",
      type: "button",
      dataset: { step: "next" },
      onclick: () => submitStep(),
    },
    "下一步",
  );
  nodes.push(el("div", { class: "actions nav" }, back, next, error));
  $("#app").replaceChildren(...nodes);
  window.scrollTo({ top: 0, behavior: "smooth" });
  // 换屏后 DOM 被整体替换，键盘焦点会掉到 body —— 读屏用户不知道内容已更新。
  // 把焦点交给新一屏的标题（tabindex=-1 让它可程序聚焦但不进 Tab 序列）。
  const title = $("#app h1");
  if (title) {
    title.tabIndex = -1;
    title.focus({ preventScroll: true });
  }
}

// 上一步：把上一屏的题目、进度与提交前的答案快照原样放回，再带着当时的勾选渲染。
// 后续各屏的答案随回滚一起丢掉，重新往下走时由服务端按新答案重新出题 ——
// 这样改了上游答案（如场地）不会留下与之矛盾的后续答案。
function goBack() {
  const screen = state.trail.pop();
  if (!screen) return;
  state.payload = screen.payload;
  state.progress = screen.progress;
  state.answers = cloneAnswers(screen.answers);
  state.memory = cloneJson(screen.memory);
  state.brief = "";
  state.error = "";
  safeSet(`fanchor.memory.${state.lang}`, JSON.stringify(state.memory));
  renderWizard(screen.selections);
}

function collect() {
  const cards = [];
  const groups = new Map();
  for (const card of document.querySelectorAll(".q")) {
    const values = [
      ...card.querySelectorAll("input[type=radio]:checked, input[type=checkbox]:checked"),
    ].map((input) => input.value);
    const custom = card.querySelector("[data-custom]");
    const text = custom?.value.trim();
    if (text) values.push(text);
    const title = card.querySelector(".q-title").textContent;
    const entry = {
      id: card.dataset.id,
      key: card.dataset.key,
      title,
      values: [...new Set(values)],
      max: Number(card.dataset.max) || null,
    };
    cards.push(entry);
    if (!groups.has(entry.key)) {
      groups.set(entry.key, { key: entry.key, title, values: [], max: null });
    }
    const group = groups.get(entry.key);
    group.values.push(...entry.values);
    group.max = group.max || entry.max;
  }
  return { cards, groups: [...groups.values()] };
}

async function submitStep() {
  const { cards, groups } = collect();
  const missing = groups.filter((g) => g.values.length === 0);
  if (missing.length) {
    state.error = `还没有选择：${missing.map((g) => g.title).join("、")}`;
    renderWizardError(state.error);
    return;
  }
  const over = groups.find((g) => g.max && g.values.length > g.max);
  if (over) {
    state.error = `「${over.title}」最多选 ${over.max} 个`;
    renderWizardError(state.error);
    return;
  }
  const submits = cards
    .filter((c) => c.values.length)
    .map((c) => ({ key: c.id, choices: c.values }));
  // 先拍下当前这屏：服务端一旦接受提交，答案与题目就推进到下一屏；
  // 「上一步」靠这份快照原地回滚，不请服务端重放旧题。
  const screen = {
    payload: state.payload,
    progress: state.progress,
    answers: cloneAnswers(state.answers),
    memory: cloneJson(state.memory),
    selections: Object.fromEntries(
      cards.filter((c) => c.values.length).map((c) => [c.id, c.values]),
    ),
  };
  await loadStep(submits, { screen });
}

function renderWizardError(message) {
  const node = document.querySelector(".actions .error");
  if (node) {
    node.textContent = message;
  } else if ($("#app .loading") || !document.querySelector(".q, .brief")) {
    // 首屏 / 切语言时 #app 里只有 .loading，没有 .actions .error 可写：
    // 若只 toast，占位会永远停在「正在准备」。换成带重试入口的错误页。
    // 这里查的是向导与简报的真实容器类名（仓库里没有 .wizard 这个类，
    // 向导屏的签名是 .q 卡片；曾经写成 .wizard 时这一项永远为假）。
    $("#app").replaceChildren(
      el(
        "section",
        { class: "error-page", role: "alert" },
        el("h2", {}, "加载失败"),
        el("p", {}, message),
      ),
      el(
        "div",
        { class: "actions" },
        el(
          "button",
          { class: "btn", type: "button", onclick: () => chooseLang(state.lang, true) },
          "重试",
        ),
      ),
    );
  }
  toast(message);
}

/* ---------------- 简报 ---------------- */

async function showBrief() {
  $("#app").replaceChildren(el("section", { class: "loading" }, "正在整理简报…"));
  try {
    const data = await api("/api/brief", {
      lang: state.lang,
      answers: state.answers,
      memory: state.memory,
    });
    state.brief = data.brief;
    state.progress = data.progress;
    renderBrief();
  } catch (err) {
    state.error = err.message;
    renderWizard();
  }
}

function renderBrief(notice = "") {
  const back = el(
    "button",
    {
      class: "btn ghost",
      type: "button",
      disabled: state.trail.length ? null : "disabled",
      onclick: () => goBack(),
    },
    "上一步",
  );
  const copy = el(
    "button",
    {
      class: "btn ghost",
      type: "button",
      onclick: () => copyText(state.brief, "简报已复制"),
    },
    "复制简报",
  );
  const ready = hasKey() || state.llmReady;
  const build = ready
    ? el(
        "button",
        { class: "btn", type: "button", onclick: () => generate(build) },
        hasKey() ? "生成脚本" : "生成脚本（站方额度）",
      )
    : el(
        "button",
        { class: "btn", type: "button", onclick: () => generate(null, { sample: true }) },
        "用样例走通",
      );
  const setup = el(
    "button",
    { class: "btn ghost", type: "button", onclick: () => renderSettings() },
    hasKey() ? "更换 Key" : "填自己的 Key",
  );
  const restart = el(
    "button",
    { class: "btn ghost", type: "button", onclick: () => chooseLang(state.lang, true) },
    "重新开始",
  );
  const head = el(
    "div",
    { class: "sheet-head" },
    el("p", { class: "eyebrow" }, "BRIEF"),
    el("h1", {}, "参数已收集，简报已就绪"),
    el(
      "p",
      { class: "lede" },
      hasKey()
        ? "这份简报就是生成主持脚本的输入：模型只出题目与提示词，编号、等级前缀、时间表与校验都在服务端完成。调用用的是你自己的 Key，额度算你的。"
        : state.llmReady
          ? "服务端配了一条站方通道，生成会走它（额度算部署者的）。想用你自己的额度，就在「模型」里填自己的 Key。"
          : "还没有可用的模型通道：填一个自己的 Key（DeepSeek / 通义千问 / Kimi / GLM 等），或者先用题库里的样例走通渲染与 PDF。",
    ),
  );
  // 注意：`replaceChildren` 会把 null 当成字符串插进去，页面上真会出现一行「null」。
  const nodes = [head, progressChips()];
  if (notice) nodes.push(el("ul", { class: "warns" }, el("li", {}, notice)));
  nodes.push(
    el("pre", { class: "brief" }, state.brief),
    el("div", { class: "actions" }, back, build, setup, copy, restart),
  );
  $("#app").replaceChildren(...nodes);
  window.scrollTo({ top: 0, behavior: "smooth" });
}

/* ---------------- 生成与结果 ---------------- */

// 三段式生成是 5 次连续调用，前端没有进度可拿，只能按阶段轮播文案。
const STAGES = ["正在拟骨架…", "正在逐部分出题…", "正在整理生词…"];

function startTicker(button) {
  let i = 0;
  return setInterval(() => {
    // 停在最后一句：绕回「正在拟骨架」看着像重新开始了一次。
    i = Math.min(i + 1, STAGES.length - 1);
    button.textContent = STAGES[i];
  }, 4500);
}

async function applyResult(draft, { mock, source, signal, snap, token } = {}) {
  const data = await api(
    "/api/render",
    { lang: snap.lang, answers: snap.answers, draft },
    { signal },
  );
  // 渲染请求在途期间用户可能切了语言：代次已变就把结果丢掉，别覆盖新语言的状态。
  if (token !== state.genToken) return;
  state.draft = draft;
  state.md = data.md;
  state.bank = data.bank;
  state.stats = data.stats;
  state.warnings = data.warnings || [];
  state.mock = Boolean(mock);
  state.source = source || "";
  renderResult();
  void saveRun(snap);
}

async function generate(button, { sample = false } = {}) {
  if (state.busy) return;
  state.busy = true;
  // 快照本次生成的语言与答题：结果回来时若用户已切语言，用快照渲染/存档，
  // 并按 genToken 丢弃过期结果。这样「生成中切语言」不会串语言、不会写错历史。
  // 答题要逐键复制：`{ ...state.answers }` 复制的是数组引用，之后在同一屏里勾选
  // 会把快照一起改掉，存档就跟着实时状态走了。契约上答案是 {键: [选项id]}，但标量
  // 一旦进来（自填项存成字符串），`[...v]` 会把它拆成字符数组 —— 所以按类型分派。
  const snap = {
    lang: state.lang,
    answers: Object.fromEntries(
      Object.entries(state.answers || {}).map(([k, v]) => [k, Array.isArray(v) ? [...v] : v]),
    ),
  };
  const token = state.genToken;
  // 一次生成最长要几分钟，而且没有服务端推送可等。没有取消按钮时，上游挂住就只能
  // 刷新页面 —— 连接不断、按钮不回来、看上去像死了。
  const ctl = new AbortController();
  const { signal } = ctl;
  state.activeAbort = () => ctl.abort(new DOMException("已切换流程", "AbortError"));
  const label = button?.textContent || "生成脚本";
  let ticker = null;
  let cancel = null;
  if (button) {
    button.disabled = true;
    button.textContent = sample ? "正在取样例…" : STAGES[0];
    ticker = sample ? null : startTicker(button);
    cancel = el(
      "button",
      { class: "btn ghost", type: "button", onclick: () => ctl.abort() },
      "取消",
    );
    button.after(cancel);
  }
  try {
    if (sample) {
      const data = await api("/api/mock", snap, { signal });
      await applyResult(data.draft, { mock: true, source: data.source, signal, snap, token });
      return;
    }
    const cfg = llmCfg();
    const payload = { ...snap };
    if (hasKey()) {
      payload.llm = { base_url: cfg.base, api_key: cfg.key, model: cfg.model };
    }
    // 真实生成按服务端 240s 预算放宽超时；其余 api 调用保持 30s 默认。
    const data = await api("/api/generate", payload, { signal, timeoutMs: 300000 });
    if (token !== state.genToken) return; // 切了语言：丢掉这次结果
    state.draft = data.draft;
    state.md = data.md;
    state.bank = data.bank;
    state.stats = data.stats;
    state.warnings = data.warnings || [];
    state.mock = false;
    state.source = data.info?.model || "";
    renderResult();
    void saveRun(snap);
  } catch (err) {
    if (err.name === "AbortError") {
      toast("已取消这次生成");
      return;
    }
    if (err.code === "llm_unavailable") {
      state.llmReady = false;
      renderBrief(err.message);
      return;
    }
    if (err.code === "llm_busy") {
      // 服务端 429 带 Retry-After（默认 20 秒）：给出具体秒数，别让人盲等。
      const wait = err.retryAfter ? `请约 ${err.retryAfter} 秒后再点一次` : "请稍后再点一次";
      toast(`现在生成的人有点多，${wait}`);
      return;
    }
    if (err.code === "llm_auth") {
      toast("模型服务拒绝了这把 Key：检查 Key、余额与模型名");
      renderSettings("上一次生成被模型服务拒绝（401/403）。Key、余额、模型名都有可能不对。");
      return;
    }
    if (err.code === "draft_invalid") {
      toast(`模型给的草稿有 ${err.detail?.errors?.length || 0} 处不合规，可以再生成一次`);
    } else {
      toast(err.message);
    }
  } finally {
    if (ticker) clearInterval(ticker);
    cancel?.remove();
    state.activeAbort = null;
    if (button?.isConnected) {
      button.disabled = false;
      button.textContent = label;
    }
    state.busy = false;
  }
}

function download(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = el("a", { href: url, download: filename });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

function mdName() {
  const slug = state.bank?.meta?.slug || state.lang;
  return `${slug}.md`;
}

function saveMarkdown() {
  download(new Blob([state.md], { type: "text/markdown;charset=utf-8" }), mdName());
}

async function savePdf(button) {
  if (button) {
    button.disabled = true;
    button.textContent = "正在排版…";
  }
  try {
    // PDF 是二进制响应，套不进 api()（它会 res.json()），但走同一个 request()：
    // 之前这里直接 fetch，服务端一挂按钮就永远停在「正在排版…」。typst 冷启动
    // 慢，给 2 分钟；再久就当失败，让按钮恢复、把错误说给人听。
    const res = await request(
      "/api/pdf",
      {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ lang: state.lang, md: state.md, filename: mdName() }),
      },
      { timeoutMs: 120000 },
    );
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      // 建议由服务端给：编不出来该改稿子（422），装不上 typst 才该去打印（503）。
      // 原来这里对所有失败都说「可先用浏览器打印」，等于把人往错方向指。
      const detail = data.detail || {};
      const hint = detail.hint ? `；${detail.hint}` : "";
      throw new Error(`${detail.message || `PDF 生成失败（${res.status}）`}${hint}`);
    }
    download(await res.blob(), mdName().replace(/\.md$/, ".pdf"));
  } catch (err) {
    toast(err.message);
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "下载 PDF";
    }
  }
}

/** 结果页共用的统计胶囊：`value` 为空时给一个破折号，别渲染出 `undefined`。 */
function chip(label, value, tone) {
  const node = el("span", { class: "chip" }, `${label} `, el("b", {}, String(value ?? "—")));
  if (tone) node.dataset.tone = tone;
  return node;
}

/** 结果页共用的动作区：前三个按钮（PDF / Markdown / 复制）永远一样。 */
function scriptActions(extra = []) {
  return el(
    "div",
    { class: "actions" },
    el(
      "button",
      { class: "btn", type: "button", onclick: (e) => savePdf(e.currentTarget) },
      "下载 PDF",
    ),
    el(
      "button",
      { class: "btn ghost", type: "button", onclick: () => saveMarkdown() },
      "下载 Markdown",
    ),
    el(
      "button",
      {
        class: "btn ghost",
        type: "button",
        onclick: () => copyText(state.md, "脚本已复制"),
      },
      "复制全文",
    ),
    ...extra,
  );
}

/** 结果页共用的页头。 */
function sheetHead(eyebrow, title, lede, badge) {
  return el(
    "div",
    { class: "sheet-head" },
    el("p", { class: "eyebrow" }, eyebrow),
    el("h1", {}, title),
    el("p", { class: "lede" }, lede),
    badge,
  );
}

function renderResult() {
  const stats = state.stats || {};
  const meta = state.bank?.meta || {};
  const lede = state.mock
    ? `这是联调样例（取自题库 ${state.source || "内置题库"}），用来验证渲染与排版；配置模型通道后，同一套规则会按你选的话题出题。`
    : `已按你的简报生成${state.source ? `（${state.source}）` : ""}；题目编号、等级前缀、时间表与版式全部由服务端推导。`;
  const chips = el(
    "div",
    { class: "progress" },
    chip("题数", stats.questions, "accent"),
    chip("部分", stats.parts),
    chip("时长", `${stats.minutes ?? "—"} 分钟`),
    Object.entries(stats.levels || {}).map(([lv, n]) => chip(lv, n)),
  );
  const nodes = [
    sheetHead(
      "SCRIPT",
      meta.title || "主持脚本",
      lede,
      state.mock ? el("span", { class: "badge" }, "样例内容 · 未接模型") : null,
    ),
    chips,
  ];
  if (state.warnings.length) {
    nodes.push(
      el(
        "ul",
        { class: "warns" },
        state.warnings.map((w) => el("li", {}, w)),
      ),
    );
  }
  nodes.push(
    el("pre", { class: "brief script" }, state.md),
    scriptActions([
      state.brief
        ? el(
            "button",
            { class: "btn ghost", type: "button", onclick: () => renderBrief() },
            "上一步",
          )
        : null,
      el(
        "button",
        { class: "btn ghost", type: "button", onclick: () => chooseLang(state.lang, true) },
        "重新开始",
      ),
    ]),
  );
  $("#app").replaceChildren(...nodes);
  window.scrollTo({ top: 0, behavior: "smooth" });
}

/* ---------------- 历史记录 ---------------- */

function fmtTime(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso || "";
  return date.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

// 只写本机：服务端已经没有任何存储，发布、重启、换沙箱都碰不到这份数据。
async function saveRun(snap) {
  if (!state.md) return;
  if (state.md === state.savedMd) {
    // 同一流程里内容没变，不存第二条 —— 但必须说一声，否则界面既没「已存到本机」
    // 也没别的反馈，人只会以为按钮坏了。
    toast("这一版已经存过，不再重复存档");
    return;
  }
  // 存档语言与答题都固定用生成时的快照，不用此刻的 state —— 生成途中切语言的
  // 用户，历史里那条记录仍应是他当时那一轮的语言与答案，否则「从这一版重跑」会把
  // A 语言的稿子配着 B 语言的答案恢复出来。
  const lang = snap?.lang || state.lang;
  try {
    const data = await db.saveRun({
      lang,
      md: state.md,
      stats: state.stats || {},
      answers: snap?.answers || state.answers || {},
      title: state.bank?.meta?.title || "",
      slug: state.bank?.meta?.slug || "",
      mock: state.mock,
    });
    state.savedMd = state.md;
    toast(`已存到本机 · ${data.id}`);
  } catch (err) {
    toast(`历史没存上：${err.message}`);
  }
}

async function showHistory() {
  leaveFlow();
  $("#app").replaceChildren(el("section", { class: "loading" }, "正在读取历史…"));
  try {
    renderHistory(await db.listRuns(80));
  } catch (err) {
    $("#app").replaceChildren(
      el("p", { class: "error", role: "alert" }, err.message),
      el(
        "div",
        { class: "actions" },
        el("button", { class: "btn ghost", type: "button", onclick: () => startFlow() }, "返回"),
      ),
    );
  }
}

function renderHistory(runs) {
  const rows = runs.map((run) =>
    el(
      "button",
      { class: "run", type: "button", onclick: () => openRun(run.id) },
      el("strong", {}, run.title || "主持脚本"),
      el(
        "span",
        { class: "run-meta" },
        `${fmtTime(run.created_at)} · ${langLabel(run.lang)} · ${
          run.questions
        } 题 / ${run.minutes} 分钟`,
        run.mock ? el("em", { class: "run-tag" }, "样例") : null,
      ),
    ),
  );
  $("#app").replaceChildren(
    el(
      "div",
      { class: "sheet-head" },
      el("p", { class: "eyebrow" }, "HISTORY"),
      el("h1", {}, "本机生成记录"),
      el(
        "p",
        { class: "lede" },
        runs.length
          ? `共 ${runs.length} 条，只存在这台浏览器里（IndexedDB），服务端不保存副本。打开哪一条都能重新下载 Markdown 与 PDF。`
          : "这台浏览器还没有记录：生成一份脚本后会自动存进来。换浏览器或清站点数据等于换了个身份，旧记录不会跟过来。",
      ),
    ),
    el("div", { class: "runs" }, rows.length ? rows : el("p", { class: "empty" }, "暂无记录")),
    el(
      "div",
      { class: "actions" },
      el("button", { class: "btn ghost", type: "button", onclick: () => startFlow() }, "回到向导"),
    ),
  );
  window.scrollTo({ top: 0, behavior: "smooth" });
}

async function openRun(id) {
  leaveFlow();
  $("#app").replaceChildren(el("section", { class: "loading" }, "正在打开…"));
  let run;
  try {
    run = await db.getRun(id);
  } catch (err) {
    toast(err.message);
    await showHistory();
    return;
  }
  if (!run) {
    toast("这条记录已经不在这台浏览器里了");
    await showHistory();
    return;
  }
  state.md = run.md || "";
  state.stats = run.stats || {};
  state.lang = run.lang;
  state.bank = { meta: { slug: run.slug, title: run.title } };
  state.savedMd = state.md;
  renderLangs();
  const stats = run.stats || {};
  const chips = el(
    "div",
    { class: "progress" },
    chip("题数", stats.questions ?? run.questions, "accent"),
    chip("时长", `${stats.minutes ?? run.minutes ?? "—"} 分钟`),
    el("span", { class: "chip" }, `${fmtTime(run.created_at)} · ${DEVICE}`),
    run.mock ? el("span", { class: "chip" }, "样例") : null,
  );
  $("#app").replaceChildren(
    sheetHead("SAVED RUN", run.title || "主持脚本", "这是历史记录里的原文，与当时生成的完全一致。"),
    chips,
    el("pre", { class: "brief script" }, state.md),
    scriptActions([
      el(
        "button",
        { class: "btn ghost danger", type: "button", onclick: () => removeRun(run) },
        "删除",
      ),
      el(
        "button",
        { class: "btn ghost", type: "button", onclick: () => showHistory() },
        "返回历史",
      ),
    ]),
  );
  window.scrollTo({ top: 0, behavior: "smooth" });
}

async function removeRun(run) {
  if (!confirm(`删除「${run.title}」这条记录？删除后不可恢复。`)) return;
  try {
    await db.deleteRun(run.id);
    toast("已删除");
    await showHistory();
  } catch (err) {
    toast(err.message);
  }
}

/* ---------------- 启动 ---------------- */

// 离开当前流程（历史 / 设置 / 重新选语言）时，取消在途生成：
// 否则请求没完，按钮已从 DOM 移除，state.busy 卡死，后续生成再点不动。
function leaveFlow() {
  state.genToken += 1;
  // 换流程就是一次新的存档意图：savedMd 不清的话，重走「用样例走通」拿到的还是
  // 同一份确定性内容（/api/mock 每次都一样），会被去重静默跳过——既没记录也没提示。
  state.savedMd = "";
  state.activeAbort?.();
}

async function startFlow() {
  leaveFlow();
  try {
    if (!state.profiles.length) {
      // 同样必须带超时：这两个是首屏唯二的请求，裸 fetch 一挂界面就永远停在
      // 「正在读取语言配置…」，而且下面的 catch 只在抛错时才触发。
      // 能力探测是可选的，超时按「没有模型」处理，不该拖住首屏。
      const [res, cap] = await Promise.all([
        request("/api/profiles", { method: "GET" }),
        request("/api/capabilities", { method: "GET" }, { timeoutMs: 10000 }).catch(() => null),
      ]);
      if (!res.ok) throw new Error(`语言清单读取失败（${res.status}）`);
      state.profiles = await res.json();
      if (cap?.ok) {
        const info = await cap.json();
        state.llmReady = Boolean(info.llm);
      }
    }
    renderLangs();
    if (state.lang && state.profiles.some((p) => p.lang === state.lang)) {
      state.memory = readJson(`fanchor.memory.${state.lang}`, {});
      await loadStep([]);
    } else {
      renderPick();
    }
  } catch (err) {
    $("#app").replaceChildren(
      el(
        "section",
        { class: "error-page", role: "alert" },
        el("h2", {}, "启动失败"),
        el("p", {}, err.message),
      ),
      el(
        "div",
        { class: "actions" },
        el("button", { class: "btn", type: "button", onclick: () => startFlow() }, "重试"),
      ),
    );
  }
}

async function boot() {
  renderWho();
  await startFlow();
}

boot();
