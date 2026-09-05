/* ==========================================================================
 * GIF 工具箱 · WebUI (pages/toolbox/app.js)
 *
 * 只依赖 AstrBot 注入的 window.AstrBotPluginPage bridge：
 *   ready() / getContext() / onContext() / t() /
 *   apiGet() / apiPost() / upload() / download()
 * iframe 是 sandbox 的（无 localStorage / 无父级 DOM），
 * 所以界面偏好统一存到后端 /state。
 *
 * bridge 独占 <html data-theme>，本页主题走 <html data-toolbox-theme>。
 * ========================================================================== */

const bridge = window.AstrBotPluginPage;

const VIEWS = [
  { key: "studio", icon: "studio", label: "工作台", tip: "投喂素材 · 串处理步骤 · 出片" },
  { key: "library", icon: "library", label: "素材库", tip: "本次会话的素材与产物" },
  { key: "timeline", icon: "timeline", label: "帧轴", tip: "逐帧取舍与重定时" },
  { key: "split", icon: "scissors", label: "拆图", tip: "动图拆逐帧 · 长图切网格" },
  { key: "compose", icon: "batch", label: "合成", tip: "多张并一张 · 九宫格拼图" },
  { key: "cards", icon: "cards", label: "速查卡", tip: "六套主题速查图" },
  { key: "commands", icon: "commands", label: "指令表", tip: "全部聊天指令与别名" },
  { key: "about", icon: "about", label: "关于", tip: "运行限额 · 会话 · 安全" },
];

/** 这些视图内容天然长，交给 .view 自己纵向滚动；其余视图撑满一屏、分区各自滚动。 */
const SCROLL_VIEWS = new Set(["library", "cards", "about"]);

/** 共用 wbShell 外壳（顶栏 + 素材源细栏 + 主区）的三个工作视图。 */
const WORK_VIEWS = new Set(["studio", "split", "compose"]);

const VIEW_KEYS = VIEWS.map((v) => v.key);
const DEFAULT_VIEW = "studio";

/** 界面偏好写入 KV 的防抖时长（毫秒）。 */
const PREF_SAVE_DELAY = 420;

const state = {
  ready: false,
  meta: null,
  opsByKey: new Map(),
  themes: [],
  theme: "midnight",
  dense: false,
  view: DEFAULT_VIEW,
  assets: [],
  selected: null,
  steps: [],
  stepSeq: 0,
  outputFormat: "",
  result: null,
  opQuery: "",
  frames: null,
  frameKeep: new Map(),
  frameDur: new Map(),
  splitOp: "decompose",
  splitParams: {},
  splitResult: null,
  composeOp: "multi_gif",
  composeParams: {},
  composePicks: [],
  composeResult: null,
  cards: new Map(),
  cardBusy: new Set(),
  cmdQuery: "",
  savingState: false,
  /* 工作台外壳：素材源栏是否展开、操作库浮层 / 流水线抽屉是否打开、成品是否对比原图 */
  railOpen: true,
  opsJustOpened: false,
  pipeJustGrew: false,
  opsOpen: false,
  pipeOpen: false,
  stageCompare: false,
  /* 拆图 / 合成两个视图共用的参数浮层：值是 "split" / "compose" / null */
  paramPop: null,
};

/* ---- tiny helpers ------------------------------------------------------- */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (value) => String(value === null || value === undefined ? "" : value).replace(/[&<>"']/g, (c) => ESCAPES[c]);

const icon = (name, extra = "") =>
  `<svg class="icon${extra ? " " + extra : ""}" aria-hidden="true"><use href="#i-${name}"></use></svg>`;

function fmtBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
  return (n / 1024 / 1024).toFixed(2) + " MB";
}

function fmtMs(ms) {
  const n = Number(ms) || 0;
  return n >= 1000 ? (n / 1000).toFixed(2) + " s" : Math.round(n) + " ms";
}

function fmtDuration(seconds) {
  const total = Math.round(Number(seconds) || 0);
  if (total < 60) return total + " 秒";
  if (total < 3600) return Math.round(total / 60) + " 分钟";
  return (total / 3600).toFixed(1) + " 小时";
}

const nextId = () => "s" + ++state.stepSeq;

/* ---- toast ------------------------------------------------------------- */

const TOAST_ICON = { ok: "check", err: "close", warn: "info", info: "info" };

function toast(message, kind = "info", ttl = 4200) {
  const host = $("#toasts");
  if (!host) return;
  const node = document.createElement("div");
  node.className = "toast " + kind;
  node.innerHTML = icon(TOAST_ICON[kind] || "info") + "<span>" + esc(message) + "</span>";
  host.appendChild(node);
  const kill = () => {
    node.classList.add("is-leaving");
    setTimeout(() => node.remove(), 240);
  };
  setTimeout(kill, ttl);
  node.addEventListener("click", kill);
}

const errText = (error) => {
  const raw = (error && (error.message || error.msg)) || String(error || "");
  return raw.replace(/^Error:\s*/, "") || "操作失败";
};

/* ---- bridge calls ------------------------------------------------------ */

async function apiGet(endpoint, params) {
  return bridge.apiGet(endpoint, params);
}

async function apiPost(endpoint, body) {
  return bridge.apiPost(endpoint, body);
}

/** Run an async action with a spinner on the triggering button. */
async function withBusy(node, action) {
  if (node) {
    node.classList.add("is-busy");
    node.disabled = true;
  }
  try {
    return await action();
  } finally {
    if (node) {
      node.classList.remove("is-busy");
      node.disabled = false;
    }
  }
}

/* ---- session / assets -------------------------------------------------- */

function absorb(payload) {
  if (!payload) return null;
  if (payload.session) state.sessionStats = payload.session;
  const results = [];
  if (payload.result) results.push(payload.result);
  if (Array.isArray(payload.results)) results.push(...payload.results);
  for (const item of results) {
    if (!item || !item.token) continue;
    state.assets = state.assets.filter((a) => a.token !== item.token);
    state.assets.unshift(item);
  }
  if (results.length) state.selected = results[0].token;
  paintStatus();
  return results[0] || null;
}

/**
 * 用后端 /library 的快照整体覆盖本地素材库。
 * 后端会话有 1 小时 TTL，但页面刷新会清空前端 state —— 启动时同步一次，
 * 刷了页面也能接着上一次的活干，同时顺手清掉引用了已过期素材的选中项。
 */
function syncLibrary(payload) {
  if (!payload) return;
  if (payload.session) state.sessionStats = payload.session;
  if (!Array.isArray(payload.assets)) return;

  state.assets = payload.assets.slice();
  const live = new Set(state.assets.map((a) => a.token));
  if (!live.has(state.selected)) state.selected = state.assets.length ? state.assets[0].token : null;
  state.composePicks = state.composePicks.filter((t) => live.has(t));
  if (state.frames && state.frames.token && !live.has(state.frames.token)) {
    state.frames = null;
    state.frameKeep = new Map();
    state.frameDur = new Map();
  }
  paintStatus();
}

const assetOf = (token) => state.assets.find((a) => a.token === token) || null;
const currentAsset = () => assetOf(state.selected);

/**
 * 底部状态栏：左侧是会话占用（素材数 / 内存 / TTL / 流水线步数），
 * 右侧是当前视图说明 + 后端类型 + 版本号。取代旧侧边栏里的仪表。
 */
function paintStatus() {
  const left = $("#status-left");
  const right = $("#status-right");
  if (!left || !right) return;

  const stats = state.sessionStats || (state.meta && state.meta.session) || null;
  const bits = [];
  if (stats) {
    const pct = stats.max_bytes ? (stats.bytes / stats.max_bytes) * 100 : 0;
    const tone = pct >= 80 ? "hot" : stats.bytes ? "ok" : "";
    bits.push(`素材 <b>${stats.entries}</b>/${stats.max_entries}`);
    bits.push(`占用 <span class="${tone}">${esc(fmtBytes(stats.bytes))}</span>/${esc(fmtBytes(stats.max_bytes))}`);
    bits.push(`驻留 ${esc(fmtDuration(stats.ttl_seconds))}`);
  } else {
    bits.push("会话尚未就绪");
  }
  if (state.steps.length) bits.push(`流水线 <b>${state.steps.length}</b> 步`);
  if (state.composePicks.length) bits.push(`待合成 <b>${state.composePicks.length}</b> 张`);
  left.innerHTML = bits.join(" · ");

  const info = VIEWS.find((v) => v.key === state.view);
  const meta = state.meta;
  const tail = [];
  if (info) tail.push(esc(info.tip));
  if (meta) {
    tail.push(esc((meta.webui && meta.webui.backend) || "quart"));
    const version = String(meta.version || "");
    tail.push(esc(version ? (version.charAt(0) === "v" ? version : "v" + version) : "v—"));
  }
  right.innerHTML = tail.filter(Boolean).join(" · ");
}

/* ---- theme ------------------------------------------------------------- */

/** 紧凑模式：整体缩一档行高与字号，屏幕小的时候能多塞两行。 */
function applyDense() {
  document.documentElement.setAttribute("data-dense", state.dense ? "1" : "0");
  const button = $("#btn-dense");
  if (button) {
    button.classList.toggle("is-on", state.dense);
    button.title = state.dense ? "紧凑模式：开（点击恢复）" : "紧凑模式：关（点击开启）";
    button.setAttribute("aria-pressed", state.dense ? "true" : "false");
  }
}

function applyTheme(key, { persist = false } = {}) {
  const known = state.themes.some((t) => t.key === key);
  state.theme = known ? key : state.theme;
  document.documentElement.setAttribute("data-toolbox-theme", state.theme);
  paintThemeMenu();
  if (persist) saveState();
}

function paintThemeMenu() {
  const menu = $("#theme-menu");
  if (!menu) return;
  menu.innerHTML = state.themes
    .map((theme) => {
      const swatches = (theme.swatches || []).map((c) => `<i style="background:${esc(c)}"></i>`).join("");
      const active = theme.key === state.theme ? " is-active" : "";
      return `<button type="button" class="theme-option${active}" data-act="theme" data-theme="${esc(theme.key)}" role="menuitem">
        <span class="swatches">${swatches}</span>
        <span class="theme-option-name"><b>${esc(theme.name)}</b><span>${esc(theme.tagline)}</span></span>
        ${icon("check", "tick")}
      </button>`;
    })
    .join("");

  const current = state.themes.find((t) => t.key === state.theme);
  const label = $("#theme-label");
  if (label) label.textContent = current ? current.name : state.theme;
  const swatch = $("#theme-swatch");
  if (swatch) {
    swatch.innerHTML = ((current && current.swatches) || [])
      .slice(0, 3)
      .map((c) => `<i style="background:${esc(c)}"></i>`)
      .join("");
  }
}

let stateTimer = null;
let stateSaved = "";

function prefSignature() {
  return JSON.stringify({ theme: state.theme, view: state.view, dense: state.dense, rail: state.railOpen });
}

/** 记下后端已经持有的偏好，避免开场立刻重复写一次 KV。 */
function seedSavedPrefs(payload) {
  stateSaved = payload
    ? JSON.stringify({
        theme: payload.theme,
        view: payload.view,
        dense: !!payload.dense,
        rail: payload.rail === undefined ? true : !!payload.rail,
      })
    : prefSignature();
}

/**
 * 偏好写入会落到插件 KV，属于磁盘操作。这里做去重 + 防抖：
 * 连续切换视图只在停下来之后写一次，内容没变则完全不写。
 */
function saveState() {
  if (prefSignature() === stateSaved) return;
  if (stateTimer) clearTimeout(stateTimer);
  stateTimer = window.setTimeout(async () => {
    stateTimer = null;
    const pending = prefSignature();
    if (pending === stateSaved) return;
    if (state.savingState) {
      saveState();
      return;
    }
    state.savingState = true;
    try {
      await apiPost("state", {
        state: { theme: state.theme, view: state.view, dense: state.dense, rail: state.railOpen },
      });
      stateSaved = pending;
    } catch {
      /* 偏好保存失败无需打断用户 */
    } finally {
      state.savingState = false;
    }
  }, PREF_SAVE_DELAY);
}

/* ---- router ------------------------------------------------------------ */

/** 顶部标签栏。徽标里的数字是「这个视图现在有多少东西」，一眼看出重点。 */
function paintTabs() {
  const bar = $("#tabbar");
  if (!bar) return;
  const counts = {
    library: state.assets.length,
    timeline: state.frames ? state.frames.returned : 0,
    split: state.splitResult ? state.splitResult.count : 0,
    compose: state.composePicks.length,
    cards: state.cards.size,
    commands: state.meta ? state.meta.catalog.command_count : 0,
  };
  bar.innerHTML = VIEWS.map((view) => {
    const count = counts[view.key] || 0;
    const active = view.key === state.view;
    return `<a class="tab${active ? " is-active" : ""}" href="#/${view.key}" title="${esc(view.tip)}"${active ? ' aria-current="page"' : ""}>
      ${icon(view.icon)}<span class="tab-label">${esc(view.label)}</span>${count ? `<span class="tab-count">${count}</span>` : ""}
    </a>`;
  }).join("");
}

function viewFromHash() {
  const raw = (location.hash || "").replace(/^#\/?/, "").split("?")[0];
  return VIEW_KEYS.includes(raw) ? raw : DEFAULT_VIEW;
}

function go(view) {
  if (location.hash !== "#/" + view) {
    location.hash = "#/" + view;
    return;
  }
  onRoute();
}

function onRoute() {
  const view = viewFromHash();
  const changed = view !== state.view;
  state.view = view;
  const scrolls = SCROLL_VIEWS.has(view);
  paintTabs();
  for (const section of $$(".view")) {
    const active = section.dataset.view === view;
    section.hidden = !active;
    section.classList.toggle("is-scroll", active && scrolls);
    section.classList.toggle("is-fill", active && !scrolls);
  }
  render(view);
  paintStatus();
  if (changed) {
    const active = $(`.view[data-view="${view}"]`);
    if (active) active.scrollTop = 0;
    saveState();
  }
}

const RENDERERS = {};

function render(view = state.view) {
  const root = $(`.view[data-view="${view}"]`);
  if (!root) return;
  const fn = RENDERERS[view];
  root.innerHTML = fn ? fn() : "";
  const after = RENDERERS[view + ":after"];
  if (after) after(root);
}

/* ---- shared fragments -------------------------------------------------- */

/**
 * 空态图形。以前这里是 <img src="./assets/logo.svg">：多主题下配色对不上，
 * 而且要为一张纯装饰图再发一次 HTTP 请求 —— 静态资源一旦取不到就变成裂图占位方块（#41）。
 * 改成内联 sprite 后随主题走 currentColor，且永远不会加载失败。
 */
function emptyState(title, hint, action = "", glyph = "frame") {
  return `<div class="empty">
    <span class="empty-glyph">${icon(glyph, "xxl")}</span>
    <strong>${esc(title)}</strong>
    <span>${esc(hint)}</span>
    ${action}
  </div>`;
}

function assetBadges(asset) {
  const bits = [asset.format];
  if (asset.width && asset.height) bits.push(asset.width + "×" + asset.height);
  if (asset.animated) bits.push(asset.frames + " 帧");
  bits.push(fmtBytes(asset.size));
  return bits.join(" · ");
}

/**
 * 预览降级提示。后端在动图实在压不进 PREVIEW_MAX_BYTES 时会退回静态首帧，
 * 并把 preview_static 置真 —— 不说清楚的话用户只会觉得"GIF 不会动"。
 */
function previewNote(asset) {
  if (!asset || !asset.preview_static) return "";
  return `<p class="note">${icon("info")}<span>这张动图偏大，预览已降级为静帧；点「下载原文件」可拿到完整动效。</span></p>`;
}

const ORIGIN_LABEL = {
  upload: "上传", url: "链接", process: "流水线", frames: "帧编辑",
  decompose: "拆帧", grid: "切图", multi_gif: "多图合成", collage: "拼图",
};

function thumbHtml(asset, { selected = false, order = null, act = "pick" } = {}) {
  const preview = asset.preview
    ? `<img src="${esc(asset.preview)}" alt="${esc(asset.name || asset.token)}" loading="lazy" />`
    : icon("library", "xl");
  const badge = order === null ? "" : `<span class="thumb-order">${order}</span>`;
  const origin = ORIGIN_LABEL[asset.origin] || asset.origin || "";
  return `<button type="button" class="thumb${selected ? " is-selected" : ""}" data-act="${act}" data-token="${esc(asset.token)}" title="${esc(asset.name || asset.token)}">
    <span class="thumb-frame checker">${preview}${badge}<span class="thumb-tag">${esc(asset.format)}${asset.animated ? " · " + asset.frames + "f" : ""}</span></span>
    <span class="thumb-meta">
      <b>${esc(asset.name || asset.token)}</b>
      <span>${esc((asset.width || "?") + "×" + (asset.height || "?"))} · ${esc(fmtBytes(asset.size))}${origin ? " · " + esc(origin) : ""}</span>
    </span>
  </button>`;
}

/* ==========================================================================
 * Parameter controls
 * ========================================================================== */

function defaultParams(op) {
  const values = {};
  for (const param of op.params || []) values[param.key] = param.default;
  return values;
}

function bindAttrs(scope, key, stepId) {
  return `data-bind="${scope}" data-key="${esc(key)}"${stepId ? ` data-step="${esc(stepId)}"` : ""}`;
}

/** 自定义字体的哨兵值：选中它就把输入框放出来，手填路径或直链。 */
const CUSTOM_FONT = "__custom__";

/** /meta 里的 fonts 段。字体扫描失败时也要能退回「自动挑选」。 */
function fontLibrary() {
  const lib = state.meta && state.meta.fonts;
  return lib && typeof lib === "object" ? lib : { entries: [], groups: [] };
}

/** 按来源分组的 option 串。current 命中清单就选中它，否则落到「自定义」。 */
function fontOptions(current) {
  const lib = fontLibrary();
  const entries = lib.entries || [];
  const groups = lib.groups || [];
  const known = entries.some((item) => String(item.value) === current);
  const out = [`<option value=""${current ? "" : " selected"}>自动挑选（跟随插件配置）</option>`];
  for (const group of groups) {
    const items = entries.filter((item) => String(item.source || "") === group.key);
    if (!items.length) continue;
    out.push(`<optgroup label="${esc(group.label)}">`);
    for (const item of items) {
      const value = String(item.value);
      const tail = item.cjk ? "" : " · 无中文";
      out.push(`<option value="${esc(value)}" title="${esc(value)}"${value === current ? " selected" : ""}>${esc(item.label)}${tail}</option>`);
    }
    out.push("</optgroup>");
  }
  const picked = current && !known ? " selected" : "";
  out.push(`<option value="${CUSTOM_FONT}"${picked}>自定义：本地路径 / 字体直链…</option>`);
  return out.join("");
}

/** 关于页用的来源统计小胶囊。 */
function fontGroupChips() {
  const lib = fontLibrary();
  const entries = lib.entries || [];
  const chips = (lib.groups || []).map((group) => {
    const n = entries.filter((item) => String(item.source || "") === group.key).length;
    return `<span class="chip">${esc(group.label)} ${n}</span>`;
  });
  return chips.length ? chips.join("") : `<span class="chip">未扫描到字体</span>`;
}

function fontCjkCount() {
  return (fontLibrary().entries || []).filter((item) => item.cjk).length;
}

function paramControl(param, value, scope, stepId) {
  const bind = bindAttrs(scope, param.key, stepId);
  const val = value === undefined || value === null ? param.default : value;

  if (param.kind === "bool") {
    return `<label class="switch">
      <input type="checkbox" ${bind} ${val ? "checked" : ""} />
      <span class="switch-track"></span>
      <span class="switch-text">${esc(param.label)}</span>
    </label>`;
  }

  if (param.kind === "choice") {
    const options = (param.choices || [])
      .map((c) => `<option value="${esc(c.value)}"${String(c.value) === String(val) ? " selected" : ""}>${esc(c.label)}</option>`)
      .join("");
    return `<div class="select-wrap"><select ${bind}>${options}</select></div>`;
  }

  if (param.kind === "textarea") {
    return `<textarea ${bind} placeholder="${esc(param.placeholder || "")}">${esc(val || "")}</textarea>`;
  }

  if (param.kind === "color") {
    const hex8 = String(val || "#ffffffff");
    const rgb = hex8.slice(0, 7);
    return `<div class="color-field">
      <input type="color" value="${esc(rgb)}" data-color-for="${esc(param.key)}"${stepId ? ` data-step="${esc(stepId)}"` : ""} data-scope="${scope}" />
      <input type="text" class="mono" ${bind} value="${esc(hex8)}" placeholder="#RRGGBBAA" spellcheck="false" />
    </div>`;
  }

  if (param.kind === "font") {
    const current = String(val === undefined || val === null ? "" : val);
    const known = (fontLibrary().entries || []).some((item) => String(item.value) === current);
    const custom = Boolean(current) && !known;
    const pick = `data-font-pick="${esc(param.key)}"${stepId ? ` data-step="${esc(stepId)}"` : ""} data-scope="${scope}"`;
    return `<div class="font-field">
      <div class="select-wrap"><select ${pick}>${fontOptions(current)}</select></div>
      <input type="text" class="mono font-custom" ${bind} value="${esc(current)}" placeholder="字体路径 / 字体名 / https 直链" spellcheck="false"${custom ? "" : " hidden"} />
    </div>`;
  }

  if (param.kind === "text") {
    return `<input type="text" ${bind} value="${esc(val === undefined ? "" : val)}" placeholder="${esc(param.placeholder || "")}" spellcheck="false" />`;
  }

  const step = param.step || (param.kind === "int" ? 1 : 0.1);
  const numeric = `<input type="number" ${bind} value="${esc(val)}" step="${step}"${param.min === undefined ? "" : ` min="${param.min}"`}${param.max === undefined ? "" : ` max="${param.max}"`} />`;
  if (param.min === undefined || param.max === undefined) return numeric;
  return `<div class="slider">
    <input type="range" data-range-for="${esc(param.key)}"${stepId ? ` data-step="${esc(stepId)}"` : ""} data-scope="${scope}" min="${param.min}" max="${param.max}" step="${step}" value="${esc(val)}" />
    ${numeric}
  </div>`;
}

function paramField(param, value, scope, stepId) {
  const control = paramControl(param, value, scope, stepId);
  const labelled = param.kind === "bool";
  return `<div class="field">
    ${labelled ? "" : `<span class="field-label">${esc(param.label)}</span>`}
    ${control}
    ${param.hint ? `<span class="field-hint">${esc(param.hint)}</span>` : ""}
  </div>`;
}

function paramsHtml(op, values, scope, stepId) {
  return (op.params || []).map((p) => paramField(p, values[p.key], scope, stepId)).join("");
}

function writeParam(target) {
  const scope = target.dataset.bind;
  const key = target.dataset.key;
  let value;
  if (target.type === "checkbox") value = target.checked;
  else if (target.type === "number") value = target.value === "" ? null : Number(target.value);
  else value = target.value;

  if (scope === "step") {
    const step = state.steps.find((s) => s.id === target.dataset.step);
    if (step) step.params[key] = value;
  } else if (scope === "split") {
    state.splitParams[key] = value;
  } else if (scope === "compose") {
    state.composeParams[key] = value;
  }
}

/* ==========================================================================
 * Studio
 * ========================================================================== */

const CATEGORY_LABEL = {
  tempo: "节奏", edit: "剪辑", transform: "变换",
  filter: "滤镜", text: "文字", compose: "合成",
};

function pipelineOps() {
  return (state.meta.ops || []).filter((op) => op.kind === "single" || op.kind === "text");
}

/** 分类胶囊。单独拆出来，重绘筛选时只换这一块。 */
function opChipsHtml() {
  const cat = state.opCat || "all";
  const cats = ["all", ...Object.keys(CATEGORY_LABEL)];
  return cats
    .map((key) => `<button type="button" class="chip${cat === key ? " is-active" : ""}" data-act="op-cat" data-cat="${key}">${esc(key === "all" ? "全部" : CATEGORY_LABEL[key])}</button>`)
    .join("");
}

/** 当前分类 + 关键词命中的操作按钮。 */
function opListHtml() {
  const query = state.opQuery.trim().toLowerCase();
  const cat = state.opCat || "all";
  const matches = pipelineOps().filter((op) => {
    if (cat !== "all" && op.category !== cat) return false;
    if (!query) return true;
    return (op.label + " " + op.key + " " + op.summary).toLowerCase().includes(query);
  });

  if (!matches.length) {
    return `<div class="empty" style="grid-column:1/-1"><strong>没有匹配的操作</strong><span>换个关键词试试，或切到别的分类。</span></div>`;
  }
  return matches
    .map((op) => `<button type="button" class="op-btn" data-act="add-step" data-op="${esc(op.key)}" title="${esc(op.summary)}">
          <b>${esc(op.label)}${op.kind === "text" ? " ⌨" : ""}</b>
          <small>${esc(op.summary)}</small>
        </button>`)
    .join("");
}

function opPickerHtml() {
  return `<div class="op-region" id="op-region">
      <input type="search" id="op-search" value="${esc(state.opQuery)}" placeholder="搜到即用：加速 / 描边 / 字符画…" spellcheck="false" />
      <div class="chips tight" id="op-cats">${opChipsHtml()}</div>
      <div class="op-picker">${opListHtml()}</div>
    </div>`;
}

function stepHtml(step, index) {
  const op = state.opsByKey.get(step.op);
  if (!op) return "";
  const asset = currentAsset();
  const warn = op.animated_only && asset && !asset.animated;
  return `<div class="step" data-step="${esc(step.id)}">
    <div class="step-head">
      <span class="step-index">${index + 1}</span>
      <span class="step-title">
        <b>${esc(op.label)}${warn ? " ⚠" : ""}</b>
        <small>${esc(op.summary)}${warn ? " · 当前素材不是动图" : ""}</small>
      </span>
      <span class="step-tools">
        <button type="button" class="icon-btn" data-act="step-up" data-step="${esc(step.id)}" title="上移">${icon("arrow-up")}</button>
        <button type="button" class="icon-btn" data-act="step-down" data-step="${esc(step.id)}" title="下移">${icon("arrow-down")}</button>
        <button type="button" class="icon-btn" data-act="step-drop" data-step="${esc(step.id)}" title="移除">${icon("close")}</button>
      </span>
    </div>
    <div class="step-params">${paramsHtml(op, step.params, "step", step.id)}</div>
  </div>`;
}

/* ==========================================================================
 * Studio · 顶栏 + 素材源栏 + 成品舞台 + 操作库浮层 + 流水线抽屉
 *
 * v3.1.3 起工作台不再是"三列平分"。操作库与流水线都收进顶栏触发的浮层／抽屉，
 * 常驻区只剩一条可折叠的素材源细栏和一块占满剩余空间的成品舞台 ——
 * 这一页的主角是出片，其余都是随手取用的工具。
 * ========================================================================== */

/** 舞台当前处于哪一档，决定右上角的状态标签与画布留白策略。 */
/** 重渲工作台时暂存操作库滚动位置，避免连点加工序后列表跳回顶部。 */
let pendingOpScroll = null;

const STAGE_STATE = {
  empty: "待投喂",
  input: "待处理",
  result: "已出片",
  text: "文本产物",
};

function outputFormatOptions() {
  const formats = state.meta.formats;
  const fallback = "跟随默认 (" + state.meta.defaults.animation_output_format + ")";
  return ["", ...formats.animation, ...formats.static]
    .map((f) => `<option value="${esc(f)}"${f === state.outputFormat ? " selected" : ""}>${f ? esc(f) : esc(fallback)}</option>`)
    .join("");
}

/* ---- 顶栏 ---------------------------------------------------------------- */

/** 顶栏上的当前输入胶囊，工作台与拆图共用。 */
function inputChipHtml(asset) {
  if (!asset) return `<span class="bar-chip is-idle"><i class="bar-dot"></i><em>输入</em><b>还没挑素材</b></span>`;
  return `<span class="bar-chip" title="${esc((asset.name || asset.token) + " · " + assetBadges(asset))}">
      <i class="bar-dot is-live"></i><em>输入</em><b>${esc(asset.name || asset.token)}</b>
      <small>${esc(asset.format)}${asset.animated ? " · " + asset.frames + "f" : ""}</small>
    </span>`;
}

function studioBarHtml(asset) {
  const limits = state.meta.limits;
  const steps = state.steps.length;

  return `<div class="studio-bar">
    <div class="pop-anchor">
      <button type="button" class="btn accent${state.opsOpen ? " is-on" : ""}" data-act="toggle-ops"
        aria-expanded="${state.opsOpen ? "true" : "false"}" aria-haspopup="dialog"
        title="打开操作库，挑一道工序排进流水线">${icon("wand")}加工序${icon("caret", "sm")}</button>
      ${state.opsOpen ? opPopHtml() : ""}
    </div>
    <button type="button" class="btn${state.pipeOpen ? " is-on" : ""}" data-act="toggle-pipe"
      aria-expanded="${state.pipeOpen ? "true" : "false"}" title="展开 / 收起流水线抽屉">
      ${icon("layers")}流水线<span class="btn-count${steps ? " is-live" : ""}">${steps}<i>/${limits.max_chain}</i></span>
    </button>
    ${steps ? `<button type="button" class="icon-btn danger" data-act="clear-steps" title="清空流水线">${icon("trash")}</button>` : ""}
    <span class="bar-div"></span>
    ${inputChipHtml(asset)}
    <span class="spacer"></span>
    <span class="foot-label">出片</span>
    <div class="select-wrap compact"><select id="output-format" title="输出格式">${outputFormatOptions()}</select></div>
    <button type="button" class="btn primary" data-act="run"${steps && asset ? "" : " disabled"}
      title="开始处理（Ctrl / ⌘ + Enter）">${icon("play")}开始处理</button>
  </div>`;
}

/** 操作库浮层：锚在「加工序」按钮下方，搜索优先，点一下即排队，可连点多道。 */
function opPopHtml() {
  return `<div class="op-pop" id="op-pop" role="dialog" aria-label="操作库">
    <div class="op-pop-head">
      <span class="eyebrow">Operations</span>
      <strong>操作库</strong>
      <span class="badge accent">${pipelineOps().length} 道</span>
      <span class="spacer"></span>
      <span class="pop-hint">点一下即排进流水线，可连点</span>
      <button type="button" class="icon-btn" data-act="close-overlays" title="关闭（Esc）">${icon("close")}</button>
    </div>
    ${opPickerHtml()}
  </div>`;
}

/* ---- 素材源细栏 --------------------------------------------------------- */

/**
 * 素材源细栏。工作台 / 拆图 / 合成三个视图共用一套外壳，只有选取语义不同：
 *   mode "single" —— 点一张就设成当前输入（工作台、拆图）；
 *   mode "multi"  —— 点一张加入 / 移出合成队列，缩略图上带序号（合成）。
 * 收起后只剩 46px 竖排把手，成品区永远是视觉重心。
 */
function sourceRailHtml(asset, { mode = "single" } = {}) {
  const limits = state.meta.limits;
  const count = state.assets.length;
  const multi = mode === "multi";
  const picked = state.composePicks.length;

  if (!state.railOpen) {
    return `<aside class="rail is-closed">
      <button type="button" class="rail-peek" data-act="toggle-rail" title="展开素材源栏">
        ${icon("chev-right")}
        <span class="rail-vert">素材源</span>
        <span class="badge${count ? " accent" : ""}">${multi ? picked + "/" + count : count}</span>
      </button>
    </aside>`;
  }

  const pool = count
    ? `<div class="pool">${state.assets
        .map((a) => (multi
          ? thumbHtml(a, { selected: state.composePicks.includes(a.token), order: composeOrderOf(a.token), act: "compose-add" })
          : thumbHtml(a, { selected: a.token === state.selected })))
        .join("")}</div>`
    : emptyState("还没有素材", "拖一张图进来，或粘一条公网直链。", "", "upload");

  let pick;
  if (multi) {
    pick = `<div class="rail-pick">
        <b>点缩略图加入队列</b>
        <span class="mono">已选 ${picked} / ${limits.max_compose_items} · 再点一次移出</span>
        <div class="rail-pick-acts">
          <button type="button" class="btn ghost sm" data-act="compose-all"${count ? "" : " disabled"}>${icon("plus")}全选</button>
          <button type="button" class="btn ghost sm" data-act="compose-clear"${picked ? "" : " disabled"}>${icon("close")}清空</button>
        </div>
      </div>`;
  } else if (asset) {
    pick = `<div class="rail-pick">
        <b title="${esc(asset.name || asset.token)}">${esc(asset.name || asset.token)}</b>
        <span class="mono">${esc(assetBadges(asset))}</span>
        ${previewNote(asset)}
        <div class="rail-pick-acts">
          <button type="button" class="btn ghost sm" data-act="zoom-asset" data-token="${esc(asset.token)}">${icon("expand")}看原图</button>
          ${asset.animated && asset.format !== "MP4"
            ? `<button type="button" class="btn ghost sm" data-act="open-timeline" data-token="${esc(asset.token)}">${icon("timeline")}逐帧</button>`
            : `<button type="button" class="btn ghost sm" data-act="download" data-token="${esc(asset.token)}">${icon("download")}下载</button>`}
        </div>
      </div>`;
  } else {
    pick = `<p class="field-hint">点一张缩略图，把它设成当前输入。</p>`;
  }

  return `<aside class="rail">
    <section class="panel fill">
      <div class="panel-head">
        <div><span class="eyebrow">${multi ? "Sources" : "Input"}</span><h2>素材源</h2></div>
        <div class="head-actions">
          <span class="badge${count ? " accent" : ""}">${multi ? picked + " / " + limits.max_compose_items : count}</span>
          <a class="icon-btn" href="#/library" title="到素材库看大图与全部动作">${icon("library")}</a>
          <button type="button" class="icon-btn" data-act="toggle-rail" title="收起素材源栏">${icon("chev-left")}</button>
        </div>
      </div>
      <div class="panel-body dense">
        <label class="dropzone slim" id="dropzone">
          ${icon("upload", "lg")}
          <span class="dz-text">
            <strong>拖进来，或点这里挑文件</strong>
            <small>GIF · APNG · WebP · PNG · JPEG · MP4 · 单个 ≤ ${fmtBytes(limits.max_input_bytes)}</small>
          </span>
          <input type="file" id="file-input" accept="image/*,video/mp4" multiple />
        </label>
        <div class="urlbar">
          <input type="url" id="url-input" placeholder="粘贴公网直链 https://…" spellcheck="false" />
          <button type="button" class="btn" data-act="fetch-url">${icon("link")}抓取</button>
        </div>
        ${pool}
        ${pick}
      </div>
    </section>
  </aside>`;
}

/** 合成队列里的排位，没入队返回 null（缩略图就不画序号角标）。 */
function composeOrderOf(token) {
  const index = state.composePicks.indexOf(token);
  return index < 0 ? null : index + 1;
}

/**
 * 三个工作视图共用的外壳：一条顶栏 + 主体（素材源细栏 · 主区 · 抽屉 · 遮罩）。
 * 只有这里知道 shell 上要挂哪些状态类，各视图只管往里塞片段。
 */
function wbShell({ bar, rail = "", main = "", drawer = "", scrim = false, extra = "" }) {
  const shell = ["studio"];
  if (!state.railOpen) shell.push("rail-closed");
  if (state.opsOpen) shell.push("ops-open");
  if (state.pipeOpen) shell.push("pipe-open");
  return `<div class="${shell.join(" ")}">
    ${bar}
    <div class="studio-body">
      ${rail}
      ${main}
      ${drawer}
      ${scrim ? `<div class="studio-scrim" data-act="close-overlays"></div>` : ""}
    </div>
    ${extra}
  </div>`;
}

/* ---- 成品舞台 ----------------------------------------------------------- */

/** 舞台上的一块画面：棋盘垫底 + 图像自适应 + 底部一行规格说明。 */
function stageMediaHtml(item, label) {
  const src = item && item.preview;
  const zoom = src ? ` data-act="zoom-asset" data-token="${esc(item.token)}" title="点开看原尺寸"` : "";
  return `<figure class="stage-media">
    <span class="stage-media-box checker"${zoom}>
      ${src ? `<img src="${esc(src)}" alt="${esc(label || item.name || "预览")}" />` : icon("frame", "xxl")}
    </span>
    <figcaption>${label ? `<b>${esc(label)}</b>` : ""}<span class="mono">${esc(assetBadges(item))}</span></figcaption>
  </figure>`;
}

function stageHtml(asset) {
  const result = state.result;
  const isText = !!(result && result.kind === "text");
  const out = result && !isText ? (result.result || null) : null;
  const canCompare = !!(out && asset && out.token !== asset.token && out.preview && asset.preview);
  const compare = canCompare && state.stageCompare;

  let mode = "empty";
  let body;
  let float = "";

  if (isText) {
    mode = "text";
    body = `<pre class="output">${esc(result.text || "")}</pre>`;
    float = `<button type="button" class="btn sm" data-act="copy-text">${icon("copy")}复制文本</button>`;
  } else if (out) {
    mode = "result";
    body = compare
      ? `<div class="stage-pair">${stageMediaHtml(asset, "原图")}${stageMediaHtml(out, "成品")}</div>`
      : stageMediaHtml(out, "");
    float = `<button type="button" class="btn primary sm" data-act="download" data-token="${esc(out.token)}">${icon("download")}下载</button>
      <button type="button" class="btn sm" data-act="zoom-asset" data-token="${esc(out.token)}">${icon("expand")}看原尺寸</button>
      <button type="button" class="btn sm" data-act="pick" data-token="${esc(out.token)}">${icon("refresh")}接着加工</button>`;
  } else if (asset) {
    mode = "input";
    body = stageMediaHtml(asset, "当前输入");
    float = `<span class="stage-cue">${icon("wand")}顶栏「加工序」排几道工序，再点「开始处理」</span>`;
  } else {
    body = emptyState(
      "舞台还空着",
      "先投喂一张素材：拖进窗口、点素材源里的方框选文件，或粘一条公网直链。",
      state.railOpen ? "" : `<button type="button" class="btn accent sm" data-act="toggle-rail">${icon("chev-right")}展开素材源</button>`,
      "frame",
    );
  }

  const applied = result ? (result.applied || []).map((label) => `<span class="chip mono">${esc(label)}</span>`).join("") : "";
  const notes = result
    ? (result.notes || []).map((note) => `<div class="note">${icon("info")}<span>${esc(note)}</span></div>`).join("")
    : "";
  const cost = result && result.elapsed_ms !== undefined && result.elapsed_ms !== null
    ? `<span class="badge ok">${esc(fmtMs(result.elapsed_ms))}</span>`
    : "";

  return `<section class="stage panel fill">
    <div class="panel-head stage-head">
      <div><span class="eyebrow">Output</span><h2>成品</h2></div>
      <span class="stage-state" data-mode="${mode}">${esc(STAGE_STATE[mode])}</span>
      <div class="head-actions">
        ${cost}
        ${canCompare
          ? `<button type="button" class="btn ghost sm${compare ? " is-on" : ""}" data-act="stage-compare">${icon("copy")}${compare ? "只看成品" : "对比原图"}</button>`
          : ""}
        ${result ? `<button type="button" class="icon-btn" data-act="clear-result" title="清掉这次的成品，回到输入预览">${icon("close")}</button>` : ""}
      </div>
    </div>
    <div class="stage-canvas" data-mode="${mode}">
      ${body}
      ${float ? `<div class="stage-float">${float}</div>` : ""}
    </div>
    ${applied || notes ? `<div class="stage-foot">${applied ? `<div class="chips tight">${applied}</div>` : ""}${notes}</div>` : ""}
  </section>`;
}

/* ---- 流水线抽屉 --------------------------------------------------------- */

function pipeDrawerHtml() {
  const limits = state.meta.limits;
  const steps = state.steps.length;
  const list = steps
    ? state.steps.map((step, index) => stepHtml(step, index)).join("")
    : emptyState(
        "流水线是空的",
        "从顶栏「加工序」挑一道排进来，自上而下依次执行，最多 " + limits.max_chain + " 步。",
        `<button type="button" class="btn accent sm" data-act="toggle-ops">${icon("wand")}打开操作库</button>`,
        "layers",
      );

  return `<aside class="pipe-drawer" role="dialog" aria-label="流水线">
    <div class="drawer-head">
      <div><span class="eyebrow">Pipeline</span><h2>流水线</h2></div>
      <div class="head-actions">
        <span class="badge${steps ? " accent" : ""}">${steps} / ${limits.max_chain}</span>
        ${steps ? `<button type="button" class="btn ghost sm" data-act="clear-steps">清空</button>` : ""}
        <button type="button" class="icon-btn" data-act="toggle-pipe" title="收起（Esc）">${icon("close")}</button>
      </div>
    </div>
    <div class="drawer-body"><div class="pipeline">${list}</div></div>
  </aside>`;
}

/* ---- 装配 --------------------------------------------------------------- */

RENDERERS.studio = () => {
  const asset = currentAsset();
  return wbShell({
    bar: studioBarHtml(asset),
    rail: sourceRailHtml(asset),
    main: stageHtml(asset),
    drawer: state.pipeOpen ? pipeDrawerHtml() : "",
    scrim: state.opsOpen,
  });
};

/** 关掉工作视图上所有浮层。返回是否真的关掉了什么，方便 Esc 逐层退出。 */
function closeStudioOverlays() {
  const had = state.opsOpen || state.pipeOpen || !!state.paramPop;
  state.opsOpen = false;
  state.pipeOpen = false;
  state.paramPop = null;
  if (had && WORK_VIEWS.has(state.view)) render(state.view);
  return had;
}

/**
 * 只刷新操作库的分类高亮与结果列表，绝不动 #op-search 这个节点本身。
 * 早先这里是整块 replaceWith：每敲一个字符搜索框就被换成新节点，
 * 中文输入法的拼音候选还没上屏就被打断，结果只能输英文（现在改成局部重绘）。
 */
function repaintOpFilters() {
  const region = $("#op-region");
  if (!region) return;
  const chips = region.querySelector("#op-cats");
  if (chips) chips.innerHTML = opChipsHtml();
  const picker = region.querySelector(".op-picker");
  if (!picker) return;
  picker.innerHTML = opListHtml();
  picker.scrollTop = 0;
}

function wireOpSearch() {
  const search = $("#op-search");
  if (!search || search.dataset.wired) return;
  search.dataset.wired = "1";
  // 输入法组词途中也照常筛选：这里只换列表，输入框自己不会被重建。
  search.addEventListener("input", () => {
    state.opQuery = search.value;
    repaintOpFilters();
  });
}

RENDERERS["studio:after"] = () => {
  wireOpSearch();
  const output = $("#output-format");
  if (output) output.addEventListener("change", () => { state.outputFormat = output.value; });
  // 素材源栏收起时 #dropzone 不存在，wireDropzone 内部已容错。
  wireDropzone();

  const picker = $(".op-picker");
  if (picker && pendingOpScroll !== null) picker.scrollTop = pendingOpScroll;
  pendingOpScroll = null;

  if (state.opsJustOpened) {
    state.opsJustOpened = false;
    const search = $("#op-search");
    if (search) search.focus();
  }
  if (state.pipeJustGrew) {
    state.pipeJustGrew = false;
    const steps = $$(".pipe-drawer .step");
    const last = steps[steps.length - 1];
    if (last) last.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
};

/* ==========================================================================
 * Library
 * ========================================================================== */

function libraryCard(asset) {
  const preview = asset.preview
    ? `<img src="${esc(asset.preview)}" alt="${esc(asset.name || asset.token)}" loading="lazy" />`
    : icon("library", "xl");
  const origin = ORIGIN_LABEL[asset.origin] || asset.origin || "";
  // 卡片最窄只有 ~178px：四个按钮挤一行必然被裁，所以动作行改成等宽两列栅格，
  // 「逐帧编辑」独占一整行，破坏性的「移除」退到缩略图左上角角标。
  const timeline = asset.animated && asset.format !== "MP4"
    ? `<button type="button" class="btn sm wide" data-act="open-timeline" data-token="${esc(asset.token)}" title="在帧轴里逐帧删帧、改时长">${icon("timeline")}逐帧编辑</button>`
    : "";
  return `<div class="thumb${asset.token === state.selected ? " is-selected" : ""}">
    <button type="button" class="thumb-remove" data-act="release-one" data-token="${esc(asset.token)}" title="从会话里释放这份素材" aria-label="移除素材">${icon("close", "sm")}</button>
    <span class="thumb-frame checker" data-act="pick" data-token="${esc(asset.token)}" title="设为当前输入">
      ${preview}
      <span class="thumb-tag">${esc(asset.format)}${asset.animated ? " · " + asset.frames + "f" : ""}</span>
    </span>
    <span class="thumb-meta">
      <b>${esc(asset.name || asset.token)}</b>
      <span>${esc((asset.width || "?") + "×" + (asset.height || "?"))} · ${esc(fmtBytes(asset.size))}${origin ? " · " + esc(origin) : ""}</span>
    </span>
    <span class="asset-actions">
      <button type="button" class="btn sm" data-act="zoom-asset" data-token="${esc(asset.token)}" title="放大查看，动图会继续播放">${icon("expand")}看图</button>
      <button type="button" class="btn sm" data-act="download" data-token="${esc(asset.token)}" title="下载原始文件">${icon("download")}下载</button>
      ${timeline}
    </span>
  </div>`;
}

RENDERERS.library = () => {
  const stats = state.sessionStats || state.meta.session;
  const head = `<div class="viewbar">
      <span class="eyebrow">Session</span>
      <strong>会话素材</strong>
      <small>只活在内存里，超时或重启 AstrBot 就会释放。</small>
      <span class="spacer"></span>
      <span class="badge accent">${stats.entries} / ${stats.max_entries} 项</span>
      <span class="badge">${fmtBytes(stats.bytes)} / ${fmtBytes(stats.max_bytes)}</span>
      <span class="badge">TTL ${esc(fmtDuration(stats.ttl_seconds))}</span>
      <button type="button" class="icon-btn" data-act="reload-library" title="刷新">${icon("refresh")}</button>
      <button type="button" class="icon-btn danger" data-act="release-all" title="释放全部">${icon("trash")}</button>
    </div>`;

  const body = state.assets.length
    ? `<div class="asset-grid">${state.assets.map(libraryCard).join("")}</div>`
    : `<div class="panel"><div class="panel-body">${emptyState("素材库是空的", "回到工作台上传或抓取素材。", `<a class="btn primary sm" href="#/studio">${icon("studio")}去工作台</a>`)}</div></div>`;

  return head + body;
};

/* ==========================================================================
 * Frame timeline
 * ========================================================================== */

function timelineTargets() {
  return state.assets.filter((a) => a.animated && a.format !== "MP4");
}

RENDERERS.timeline = () => {
  const targets = timelineTargets();
  if (!targets.length) {
    return `<section class="panel fill"><div class="panel-body">${emptyState(
      "没有可拆帧的动图",
      "帧轴只对多帧动图生效（GIF / APNG / 动态 WebP）。先上传一张动图，或先把视频转成动图。",
      `<a class="btn primary sm" href="#/studio">${icon("studio")}回工作台</a>`
    )}</div></section>`;
  }

  const picker = `<section class="panel fill">
      <div class="panel-head">
        <div><span class="eyebrow">Target</span><h2>选动图</h2></div>
        <div class="head-actions">
          <span class="badge${targets.length ? " accent" : ""}">${targets.length} 张</span>
          <button type="button" class="btn sm" data-act="load-frames">${icon("refresh")}读取帧</button>
        </div>
      </div>
      <div class="panel-body dense">
        <div class="pool">${targets.map((a) => thumbHtml(a, { selected: a.token === state.selected, act: "pick-frames" })).join("")}</div>
      </div>
    </section>`;

  const data = state.frames;
  if (!data) {
    return `<div class="deck deck-timeline">${picker}<section class="panel fill">
        <div class="panel-head">
          <div><span class="eyebrow">Timeline</span><h2>逐帧取舍与重定时</h2></div>
          <div class="head-actions"><span class="badge">待读取</span></div>
        </div>
        <div class="panel-body">${emptyState("还没读取帧", "左边点一张动图，再点「读取帧」，最多展示前 " + state.meta.limits.frame_preview_limit + " 帧。")}</div>
      </section></div>`;
  }

  const kept = data.frames.filter((f) => state.frameKeep.get(f.index) !== false).length;
  const cells = data.frames
    .map((frame) => {
      const keep = state.frameKeep.get(frame.index) !== false;
      const duration = state.frameDur.has(frame.index) ? state.frameDur.get(frame.index) : frame.duration;
      return `<div class="frame${keep ? "" : " is-dropped"}" data-frame="${frame.index}">
        <div class="frame-img checker">
          <img src="${esc(frame.thumbnail)}" alt="第 ${frame.index} 帧" loading="lazy" draggable="false" />
          <span class="frame-no">${frame.index}</span>
        </div>
        <div class="frame-foot">
          <label class="switch" title="保留该帧">
            <input type="checkbox" data-frame-keep="${frame.index}" ${keep ? "checked" : ""} />
            <span class="switch-track"></span>
          </label>
          <input type="number" data-frame-dur="${frame.index}" value="${duration}" min="10" max="10000" step="10" title="该帧时长 (ms)" />
        </div>
      </div>`;
    })
    .join("");

  return `<div class="deck deck-timeline">${picker}<section class="panel fill">
      <div class="panel-head">
        <div><span class="eyebrow">Timeline</span><h2>逐帧取舍与重定时</h2></div>
        <div class="head-actions">
          <span class="badge accent">${data.total} 帧${data.truncated ? " · 只列前 " + data.returned : ""}</span>
          <button type="button" class="btn ghost sm" data-act="frames-all">全选</button>
          <button type="button" class="btn ghost sm" data-act="frames-invert">反选</button>
          <button type="button" class="btn ghost sm" data-act="frames-odd">隔帧</button>
        </div>
      </div>
      <div class="panel-body">
        <div class="toolrow">
          <span class="foot-label">统一时长</span>
          <input type="number" id="bulk-duration" class="mini" value="80" min="10" max="10000" step="10" />
          <span class="unit">ms</span>
          <button type="button" class="btn sm" data-act="frames-bulk">应用到保留帧</button>
          <span class="spacer"></span>
          <span class="badge">保留 <b id="kept-count">${kept}</b> / ${data.returned}</span>
        </div>
        <div class="frames">${cells}</div>
      </div>
      <div class="panel-foot">
        <span class="badge accent">保留 <b id="kept-count-foot">${kept}</b> / ${data.returned}</span>
        <span class="spacer"></span>
        <button type="button" class="btn ghost" data-act="frames-reset">还原</button>
        <button type="button" class="btn primary" data-act="frames-apply">${icon("check")}生成新动图</button>
      </div>
    </section></div>`;
};

/* ==========================================================================
 * Split & compose
 * ========================================================================== */

const splitOps = () => (state.meta.ops || []).filter((op) => op.kind === "split");
const composeOps = () => (state.meta.ops || []).filter((op) => op.kind === "compose");

function segmented(act, options, current) {
  return `<div class="segmented">${options
    .map((o) => `<button type="button" data-act="${act}" data-value="${esc(o.key)}" class="${o.key === current ? "is-active" : ""}">${esc(o.label)}</button>`)
    .join("")}</div>`;
}

/**
 * 拆图 / 合成共用的参数浮层。以前这两组参数常驻面板里，把成品挤成一条缝；
 * 现在收进顶栏浮层，主区完整让给结果。
 */
function paramPopHtml(scope, op, values) {
  const count = op.params ? op.params.length : 0;
  return `<div class="param-pop" role="dialog" aria-label="${esc(op.label)}参数">
    <div class="op-pop-head">
      <span class="eyebrow">Params</span>
      <strong>${esc(op.label)}</strong>
      <span class="badge accent">${count} 项</span>
      <span class="spacer"></span>
      <button type="button" class="icon-btn" data-act="close-overlays" title="关闭（Esc）">${icon("close")}</button>
    </div>
    <p class="field-hint">${esc(op.summary)}</p>
    <div class="param-pop-body"><div class="param-grid">${paramsHtml(op, values, scope)}</div></div>
  </div>`;
}

/** 顶栏上的「参数」按钮 + 浮层，两个视图只差 scope。 */
function paramTriggerHtml(scope, op, values) {
  const open = state.paramPop === scope;
  return `<div class="pop-anchor">
    <button type="button" class="btn accent${open ? " is-on" : ""}" data-act="toggle-param" data-value="${scope}"
      aria-expanded="${open ? "true" : "false"}" aria-haspopup="dialog" title="调这一步的参数">
      ${icon("wand")}参数${icon("caret", "sm")}
    </button>
    ${open ? paramPopHtml(scope, op, values) : ""}
  </div>`;
}

/* ==========================================================================
 * 拆图：一张进，多张出。主区只放拆出来的片。
 * ========================================================================== */

RENDERERS.split = () => {
  const asset = currentAsset();
  const op = state.opsByKey.get(state.splitOp) || splitOps()[0];
  const done = state.splitResult;

  const bar = `<div class="studio-bar">
    <span class="bar-tag">切法</span>
    ${segmented("split-op", splitOps().map((o) => ({ key: o.key, label: o.label })), op.key)}
    ${paramTriggerHtml("split", op, state.splitParams)}
    <span class="bar-div"></span>
    ${inputChipHtml(asset)}
    <span class="spacer"></span>
    <button type="button" class="btn primary" data-act="run-split"${asset ? "" : " disabled"}
      title="开始拆（Ctrl / ⌘ + Enter）">${icon("scissors")}开始拆</button>
  </div>`;

  let mode = "empty";
  let body;
  if (done && done.results.length) {
    mode = "result";
    body = `<div class="shard-grid">${done.results
      .map((a, i) => thumbHtml(a, { order: i + 1, selected: a.token === state.selected }))
      .join("")}</div>`;
  } else if (asset) {
    mode = "input";
    body = emptyState(
      "还没拆",
      "「" + op.label + "」" + op.summary + "。点右上角「开始拆」，碎片会铺在这里，并同时进素材库。",
      `<button type="button" class="btn accent sm" data-act="run-split">${icon("scissors")}开始拆${esc(asset.name || asset.token)}</button>`,
      "scissors",
    );
  } else {
    body = emptyState(
      "先挑一张要拆的素材",
      "动图可以拆成逐帧，长图 / 精灵图可以按网格切开。",
      state.railOpen ? "" : `<button type="button" class="btn accent sm" data-act="toggle-rail">${icon("chev-right")}展开素材源</button>`,
      "scissors",
    );
  }

  const main = `<section class="stage panel fill">
    <div class="panel-head stage-head">
      <div><span class="eyebrow">One → Many</span><h2>碎片</h2></div>
      <span class="stage-state" data-mode="${mode}">${done ? done.count + " 张" : STAGE_STATE[mode]}</span>
      <div class="head-actions">
        ${done && done.truncated ? `<span class="badge warn">已截断到上限</span>` : ""}
        ${done && done.results.length
          ? `<button type="button" class="btn ghost sm" data-act="split-to-compose">${icon("batch")}全部送去合成</button>
             <button type="button" class="icon-btn" data-act="clear-split" title="清掉这批碎片（素材库里仍保留）">${icon("close")}</button>`
          : ""}
      </div>
    </div>
    <div class="stage-canvas" data-mode="${done && done.results.length ? "grid" : mode}">${body}</div>
  </section>`;

  return wbShell({ bar, rail: sourceRailHtml(asset), main, scrim: !!state.paramPop });
};

/* ==========================================================================
 * 合成：多张进，一张出。主区放成品，底部一条可排序的顺序带。
 * ========================================================================== */

RENDERERS.compose = () => {
  const asset = currentAsset();
  const op = state.opsByKey.get(state.composeOp) || composeOps()[0];
  const limits = state.meta.limits;
  const picks = state.composePicks;
  const out = state.composeResult;

  const bar = `<div class="studio-bar">
    <span class="bar-tag">合法</span>
    ${segmented("compose-op", composeOps().map((o) => ({ key: o.key, label: o.label })), op.key)}
    ${paramTriggerHtml("compose", op, state.composeParams)}
    <span class="bar-div"></span>
    <span class="bar-chip${picks.length ? "" : " is-idle"}">
      <i class="bar-dot${picks.length >= 2 ? " is-live" : ""}"></i><em>队列</em>
      <b>${picks.length ? picks.length + " 张已排好" : "还没选素材"}</b>
      <small>上限 ${limits.max_compose_items}</small>
    </span>
    <span class="spacer"></span>
    <button type="button" class="btn primary" data-act="run-compose"${picks.length >= 2 ? "" : " disabled"}
      title="开始合成（Ctrl / ⌘ + Enter）">${icon("batch")}开始合成</button>
  </div>`;

  let mode = "empty";
  let body;
  let float = "";
  if (out && out.result) {
    mode = "result";
    body = stageMediaHtml(out.result, "");
    float = `<button type="button" class="btn primary sm" data-act="download" data-token="${esc(out.result.token)}">${icon("download")}下载</button>
      <button type="button" class="btn sm" data-act="zoom-asset" data-token="${esc(out.result.token)}">${icon("expand")}看原尺寸</button>
      <button type="button" class="btn sm" data-act="compose-continue" data-token="${esc(out.result.token)}">${icon("refresh")}送去工作台</button>`;
  } else if (picks.length >= 2) {
    mode = "input";
    body = emptyState(
      "队列已就绪",
      "「" + op.label + "」" + op.summary + "。顺序按底部那条带子来，点右上角「开始合成」。",
      `<button type="button" class="btn accent sm" data-act="run-compose">${icon("batch")}把这 ${picks.length} 张并成一张</button>`,
      "batch",
    );
  } else {
    body = emptyState(
      picks.length ? "还差一张" : "队列是空的",
      "在左边素材源里点缩略图加入队列，至少两张才能合成；再点一次可以移出。",
      state.railOpen ? "" : `<button type="button" class="btn accent sm" data-act="toggle-rail">${icon("chev-right")}展开素材源</button>`,
      "batch",
    );
  }

  const cost = out && out.elapsed_ms !== undefined && out.elapsed_ms !== null
    ? `<span class="badge ok">${esc(fmtMs(out.elapsed_ms))}</span>`
    : "";
  const notes = out ? (out.notes || []).map((note) => `<div class="note">${icon("info")}<span>${esc(note)}</span></div>`).join("") : "";

  const main = `<section class="stage panel fill">
    <div class="panel-head stage-head">
      <div><span class="eyebrow">Many → One</span><h2>成品</h2></div>
      <span class="stage-state" data-mode="${mode}">${STAGE_STATE[mode]}</span>
      <div class="head-actions">
        ${cost}
        ${out ? `<button type="button" class="icon-btn" data-act="clear-compose" title="清掉这次的成品">${icon("close")}</button>` : ""}
      </div>
    </div>
    <div class="stage-canvas" data-mode="${mode}">
      ${body}
      ${float ? `<div class="stage-float">${float}</div>` : ""}
    </div>
    ${notes ? `<div class="stage-foot">${notes}</div>` : ""}
    ${orderStripHtml()}
  </section>`;

  return wbShell({ bar, rail: sourceRailHtml(asset, { mode: "multi" }), main, scrim: !!state.paramPop });
};

/** 底部顺序带：合成的唯一"编排面"，横向滚动，一眼看全并能就地调序。 */
function orderStripHtml() {
  const picks = state.composePicks;
  if (!picks.length) {
    return `<div class="order-strip is-empty">
      <span class="order-label">顺序</span>
      <span class="order-hint">左边点一张就排到这里，从左到右就是合成顺序</span>
    </div>`;
  }
  const slots = picks
    .map((token, index) => {
      const item = assetOf(token);
      if (!item) return "";
      const shot = item.preview
        ? `<img src="${esc(item.preview)}" alt="" loading="lazy" />`
        : icon("frame", "lg");
      return `<div class="order-slot" title="${esc(item.name || token)}">
        <span class="order-shot checker" data-act="zoom-asset" data-token="${esc(token)}">${shot}<i class="order-no">${index + 1}</i></span>
        <div class="order-acts">
          <button type="button" class="icon-btn xs" data-act="compose-move" data-token="${esc(token)}" data-value="-1"${index ? "" : " disabled"} title="往前挪">${icon("chev-left")}</button>
          <button type="button" class="icon-btn xs danger" data-act="compose-drop" data-token="${esc(token)}" title="移出队列">${icon("close")}</button>
          <button type="button" class="icon-btn xs" data-act="compose-move" data-token="${esc(token)}" data-value="1"${index === picks.length - 1 ? "" : " disabled"} title="往后挪">${icon("chev-right")}</button>
        </div>
      </div>`;
    })
    .join("");
  return `<div class="order-strip">
    <span class="order-label">顺序<b>${picks.length}</b></span>
    <div class="order-track">${slots}</div>
    <button type="button" class="btn ghost sm" data-act="compose-reverse" title="整条倒序">${icon("refresh")}倒序</button>
    <button type="button" class="btn ghost sm" data-act="compose-clear">${icon("trash")}清空</button>
  </div>`;
}

RENDERERS["split:after"] = () => { wireDropzone(); };
RENDERERS["compose:after"] = () => { wireDropzone(); };

/* ==========================================================================
 * Cards gallery
 * ========================================================================== */

RENDERERS.cards = () => {
  const tiles = state.themes
    .map((theme) => {
      const preview = state.cards.get(theme.key);
      const shot = preview
        ? `<img src="${esc(preview)}" alt="${esc(theme.name)} 速查卡" loading="lazy" draggable="false" />`
        : `<div class="skeleton block" style="width:100%;height:100%"></div>`;
      const active = theme.key === state.theme;
      return `<article class="card-tile${active ? " is-active" : ""}">
        <div class="card-tile-shot" data-act="zoom-card" data-theme="${esc(theme.key)}" title="点开看大图">
          ${shot}
          <span class="card-tile-zoom">${icon("expand")}看大图</span>
        </div>
        <div class="card-tile-foot">
          <span class="swatches">${(theme.swatches || []).map((c) => `<i style="background:${esc(c)}"></i>`).join("")}</span>
          <span class="meta"><b>${esc(theme.name)}</b><small>${esc(theme.tagline)}</small></span>
          <button type="button" class="icon-btn${active ? " is-on" : ""}" data-act="apply-theme" data-theme="${esc(theme.key)}" title="把界面也换成这套主题">${icon("palette")}</button>
          <button type="button" class="icon-btn" data-act="card-download" data-theme="${esc(theme.key)}" title="下载 PNG">${icon("download")}</button>
        </div>
      </article>`;
    })
    .join("");

  return `<div class="viewbar">
      <span class="eyebrow">Reference</span>
      <strong>指令速查卡</strong>
      <small>聊天里发「工具箱」，机器人就回当前主题的速查卡。</small>
      <span class="spacer"></span>
      <span class="badge accent">聊天默认 ${esc(state.meta.defaults.card_theme)}</span>
      <span class="badge">${state.themes.length} 套主题</span>
    </div>
    <div class="card-gallery">${tiles}</div>`;
};

RENDERERS["cards:after"] = () => { void loadMissingCards(); };

async function loadMissingCards() {
  for (const theme of state.themes) {
    if (state.cards.has(theme.key) || state.cardBusy.has(theme.key)) continue;
    state.cardBusy.add(theme.key);
    try {
      const payload = await apiGet("card", { theme: theme.key });
      state.cards.set(theme.key, payload.preview);
      if (state.view === "cards") render("cards");
    } catch (error) {
      toast(theme.name + " 速查卡渲染失败：" + errText(error), "err");
    } finally {
      state.cardBusy.delete(theme.key);
    }
  }
}

/**
 * 共用灯箱。速查卡和素材预览都走这里，避免两套 DOM / 两套快捷键。
 *
 * 注意：AstrBot 的 bridge 只有 apiGet / apiPost / upload / download，
 * iframe 拿不到可直接 <img src> 的后端 URL，所以灯箱里能放的永远是
 * 后端下发的 data URL（也就是 asset.preview）。动图预览是否会动，
 * 完全取决于 webapi._build_preview 有没有保住多帧 —— 见 PREVIEW_MAX_BYTES。
 */
function openLightbox({ iconName, title, subtitle, src, alt, hint, onDownload }) {
  if (!src) return;
  const box = document.createElement("div");
  box.className = "lightbox";
  box.dataset.mode = "fit";
  box.innerHTML = `<div class="lightbox-bar">
      <span class="lightbox-title">${icon(iconName)}<b>${esc(title)}</b><small>${esc(subtitle || "")}</small></span>
      <span class="spacer"></span>
      <span class="lightbox-hint">${esc(hint || "滚轮滚动 · 双击切换缩放 · Esc 关闭")}</span>
      <button type="button" class="icon-btn" data-zoom="toggle" title="适应窗口 / 原始尺寸">${icon("expand")}</button>
      ${onDownload ? `<button type="button" class="icon-btn" data-zoom="download" title="下载原文件">${icon("download")}</button>` : ""}
      <button type="button" class="icon-btn" data-zoom="close" title="关闭 (Esc)">${icon("close")}</button>
    </div>
    <div class="lightbox-stage checker" data-zoom="backdrop">
      <img class="fit" src="${esc(src)}" alt="${esc(alt || title)}" draggable="false" />
    </div>`;

  const img = box.querySelector("img");
  const toggle = box.querySelector('[data-zoom="toggle"]');
  const setMode = (actual) => {
    img.classList.toggle("actual", actual);
    img.classList.toggle("fit", !actual);
    box.dataset.mode = actual ? "actual" : "fit";
    if (toggle) {
      toggle.innerHTML = icon(actual ? "fit" : "expand");
      toggle.title = actual ? "适应窗口" : "原始尺寸";
    }
  };

  box.addEventListener("click", (event) => {
    const hit = event.target.closest("[data-zoom]");
    const kind = hit ? hit.dataset.zoom : null;
    if (kind === "close") { box.remove(); return; }
    if (kind === "toggle") { setMode(!img.classList.contains("actual")); return; }
    if (kind === "download") { if (onDownload) void onDownload(); return; }
    if (kind === "backdrop" && event.target === hit) box.remove();
  });
  img.addEventListener("dblclick", () => setMode(!img.classList.contains("actual")));
  document.body.appendChild(box);
}

function zoomCard(themeKey) {
  const theme = state.themes.find((t) => t.key === themeKey);
  openLightbox({
    iconName: "cards",
    title: theme ? theme.name : themeKey,
    subtitle: "指令速查卡",
    src: state.cards.get(themeKey),
    alt: (theme ? theme.name : themeKey) + " 速查卡",
    onDownload: () => downloadCard(themeKey),
  });
}

/** 放大看素材/产物。动图在这里会正常播放，静帧降级时会明确说清楚。 */
function zoomAsset(token) {
  const asset = assetByToken(token) || (state.result && state.result.result) || null;
  if (!asset || !asset.preview) {
    toast("这个素材没有可预览的图像", "warn");
    return;
  }
  const bits = [asset.format];
  if (asset.width && asset.height) bits.push(asset.width + "×" + asset.height);
  if (asset.animated) bits.push(asset.frames + " 帧");
  bits.push(fmtBytes(asset.size));
  openLightbox({
    iconName: "library",
    title: asset.name || asset.token,
    subtitle: bits.join(" · "),
    src: asset.preview,
    alt: asset.name || asset.token,
    hint: asset.preview_static
      ? "预览已降级为静帧，下载原文件才能看到动效"
      : (asset.animated ? "预览为压缩动图 · 下载可得原画质 · Esc 关闭" : "双击切换缩放 · Esc 关闭"),
    onDownload: () => downloadAsset(asset.token),
  });
}

/* ==========================================================================
 * Command reference
 * ========================================================================== */

/** 指令表的表体。与视图外壳拆开，好让搜索时只换 <tbody>。 */
function commandRowsHtml() {
  const query = state.cmdQuery.trim().toLowerCase();
  const catalog = state.meta.catalog;
  let rows = "";
  let shown = 0;

  for (const category of catalog.categories) {
    const matches = category.commands.filter((cmd) => {
      if (!query) return true;
      const haystack = [cmd.name, cmd.usage, cmd.summary, cmd.detail, (cmd.aliases || []).join(" ")].join(" ").toLowerCase();
      return haystack.includes(query);
    });
    if (!matches.length) continue;
    shown += matches.length;
    rows += `<tr class="cat-head"><td colspan="3"><span class="cat-icon">${esc(category.icon)}</span>${esc(category.title)}<span class="cat-blurb">${esc(category.blurb)}</span></td></tr>`;
    for (const cmd of matches) {
      const aliases = (cmd.aliases || []).map((a) => `<span class="chip plain mono">${esc(a)}</span>`).join("");
      rows += `<tr>
        <td class="c-name">${esc(cmd.name)}</td>
        <td><div class="c-usage">${esc(cmd.usage)}</div><div>${esc(cmd.summary)}</div>${cmd.detail ? `<div class="c-detail">${esc(cmd.detail)}</div>` : ""}</td>
        <td><div class="c-alias">${aliases || `<span class="c-detail">—</span>`}</div></td>
      </tr>`;
    }
  }

  if (!rows) rows = `<tr><td colspan="3">${emptyState("没有匹配的指令", "试试「加速」「拼图」「字符画」这类关键词。")}</td></tr>`;
  return { rows, shown, query };
}

RENDERERS.commands = () => {
  const catalog = state.meta.catalog;
  const { rows, shown, query } = commandRowsHtml();

  return `<div class="viewbar">
      <span class="eyebrow">Commands</span>
      <strong>聊天指令</strong>
      <small>共 ${catalog.command_count} 条，分 ${catalog.category_count} 类；发指令时带不带前缀都认。</small>
      <span class="spacer"></span>
      <span class="badge${query ? " accent" : ""}" id="cmd-hits">命中 ${shown}</span>
      <input type="text" id="cmd-search" class="bar-search" value="${esc(state.cmdQuery)}" placeholder="搜索指令、别名或说明…" spellcheck="false" />
    </div>
    <section class="panel fill">
      <div class="table-wrap">
        <table class="cmd">
          <thead><tr><th style="width:130px">指令</th><th>用法与说明</th><th style="width:230px">别名</th></tr></thead>
          <tbody id="cmd-rows">${rows}</tbody>
        </table>
      </div>
    </section>`;
};

/** 搜索时只替换表体与命中数，#cmd-search 节点原地保留。 */
function repaintCommandRows() {
  const body = $("#cmd-rows");
  if (!body) return;
  const { rows, shown, query } = commandRowsHtml();
  body.innerHTML = rows;
  const hits = $("#cmd-hits");
  if (!hits) return;
  hits.textContent = "命中 " + shown;
  hits.classList.toggle("accent", !!query);
}

RENDERERS["commands:after"] = () => {
  const box = $("#cmd-search");
  if (!box || box.dataset.wired) return;
  box.dataset.wired = "1";
  // 以前这里是 render("commands")：整页重绘会把搜索框换成新节点，
  // 中文输入法组词被打断，只能敲英文。现在改成局部重绘，组词全程不受影响。
  box.addEventListener("input", () => {
    state.cmdQuery = box.value;
    repaintCommandRows();
  });
};

/* ==========================================================================
 * About
 * ========================================================================== */

RENDERERS.about = () => {
  const meta = state.meta;
  const stats = state.sessionStats || meta.session;
  const limits = meta.limits;
  const engine = meta.engine || { available: false, version: "", executable: "", timeout_seconds: 0, max_concurrency: 0 };
  const render = meta.render || { max_concurrency: 1, timeout_seconds: 0, worker_deadline_seconds: 0, pixel_budget_mpx: 0 };
  // 32 MPx·帧 ≈ 640×640×80。给一个具体的等价尺寸比裸数字好懂得多。
  const budgetSide = Math.round(Math.sqrt((render.pixel_budget_mpx * 1e6) / Math.max(1, limits.max_frames / 2)) / 8) * 8;
  const repo = "https://github.com/Whereis-Alice/astrbot_plugin_gif_toolbox";

  return `<div class="viewbar">
      <span class="eyebrow">${esc(meta.plugin)}</span>
      <strong>GIF 工具箱 · Motion Studio</strong>
      <small>聊天里一句话就能加速、抠白、配字、拼图；这里可以把多步操作串成流水线，边看边调。</small>
      <span class="spacer"></span>
      <span class="badge accent">v${esc(meta.version)}</span>
      <span class="badge">${meta.catalog.command_count} 条指令</span>
      <span class="badge">${(meta.ops || []).length} 个操作 · ${pipelineOps().length} 可串联</span>
      <span class="badge">${state.themes.length} 套主题</span>
      <a class="btn ghost sm" href="${repo}" target="_blank" rel="noreferrer noopener">${icon("link")}GitHub</a>
    </div>

    <div class="deck auto">
      <div class="panel"><div class="panel-head"><div><span class="eyebrow">Limits</span><h2>运行限额</h2></div></div>
        <div class="panel-body"><dl class="kv">
          <dt>单素材上限</dt><dd>${fmtBytes(limits.max_input_bytes)}</dd>
          <dt>成品上限</dt><dd>${fmtBytes(limits.max_output_bytes)}</dd>
          <dt>最长边</dt><dd>${limits.max_side} px</dd>
          <dt>最多帧数</dt><dd>${limits.max_frames}</dd>
          <dt>多图上限</dt><dd>${limits.max_multi_images}</dd>
          <dt>流水线步数</dt><dd>${limits.max_chain}</dd>
          <dt>合成素材数</dt><dd>${limits.max_compose_items}</dd>
          <dt>帧预览上限</dt><dd>${limits.frame_preview_limit}</dd>
        </dl></div>
      </div>

      <div class="panel"><div class="panel-head"><div><span class="eyebrow">Session</span><h2>会话状态</h2></div>
          <div class="head-actions"><button type="button" class="icon-btn" data-act="reload-library" title="刷新">${icon("refresh")}</button></div>
        </div>
        <div class="panel-body"><dl class="kv">
          <dt>素材数量</dt><dd>${stats.entries} / ${stats.max_entries}</dd>
          <dt>占用内存</dt><dd>${fmtBytes(stats.bytes)} / ${fmtBytes(stats.max_bytes)}</dd>
          <dt>保留时长</dt><dd>${esc(fmtDuration(stats.ttl_seconds))}</dd>
          <dt>默认动图格式</dt><dd>${esc(meta.defaults.animation_output_format)}</dd>
          <dt>速查卡主题</dt><dd>${esc(meta.defaults.card_theme)}</dd>
          <dt>Web 后端</dt><dd>${esc((meta.webui && meta.webui.backend) || "unknown")}</dd>
        </dl></div>
      </div>

      <div class="panel"><div class="panel-head"><div><span class="eyebrow">Engine</span><h2>加速引擎</h2></div>
          <div class="head-actions"><span class="badge ${engine.available ? "accent" : ""}">${engine.available ? "已就绪" : "未启用"}</span></div>
        </div>
        <div class="panel-body"><dl class="kv">
          <dt>ffmpeg</dt><dd>${engine.available ? esc(engine.executable || "ffmpeg") : "不可用"}</dd>
          <dt>版本</dt><dd class="mono">${esc(engine.version || "—")}</dd>
          <dt>单次超时</dt><dd>${esc(fmtDuration(engine.timeout_seconds))}</dd>
          <dt>并发上限</dt><dd>${engine.max_concurrency} 个子进程</dd>
        </dl>
        <div class="note">${icon("info")}<span>调色板、动图转视频、视频剪辑会交给 ffmpeg 子进程处理：峰值内存留在子进程里，机器人本体几乎不涨。没有 ffmpeg 时这些操作会自动回落到内存路径或直接提示。</span></div>
        </div>
      </div>

      <div class="panel"><div class="panel-head"><div><span class="eyebrow">Memory</span><h2>内存护栏</h2></div>
          <div class="head-actions"><span class="badge accent">${render.max_concurrency} 并发</span></div>
        </div>
        <div class="panel-body"><dl class="kv">
          <dt>像素预算</dt><dd>${render.pixel_budget_mpx} MPx·帧</dd>
          <dt>约等于</dt><dd>${budgetSide}×${budgetSide} × ${Math.round(limits.max_frames / 2)} 帧</dd>
          <dt>渲染并发</dt><dd>${render.max_concurrency} 个任务（其余排队）</dd>
          <dt>处理超时</dt><dd>${esc(fmtDuration(render.timeout_seconds))}</dd>
          <dt>自中止阈值</dt><dd>${esc(fmtDuration(render.worker_deadline_seconds))}</dd>
        </dl>
        <div class="note">${icon("info")}<span>真正决定内存峰值的是 宽 × 高 × 帧数，不是任何单项上限。超出预算时会先抽帧、再等比降边长，并在结果里说明。超时由 worker 自己检查后中止，不会出现「已提示超时、后台还在算」。</span></div>
        </div>
      </div>

      <div class="panel"><div class="panel-head"><div><span class="eyebrow">Security</span><h2>安全须知</h2></div></div>
        <div class="panel-body dense">
          <div class="note">${icon("info")}<span>本页的接口通过 <code>register_web_api</code> 注册，鉴权完全依赖 AstrBot Dashboard 的登录态，插件本身不做额外校验。请不要把 Dashboard 直接暴露在公网。</span></div>
          <div class="note">${icon("info")}<span>素材只存在内存里，超过 ${esc(fmtDuration(stats.ttl_seconds))} 或重启 AstrBot 就会释放，不写磁盘。</span></div>
          <div class="note">${icon("info")}<span>链接抓取会拒绝内网、回环与链路本地地址；如需放开请在插件配置里开启「允许内网地址」。</span></div>
        </div>
      </div>

      <div class="panel"><div class="panel-head"><div><span class="eyebrow">Ramps</span><h2>字符画字符集</h2></div></div>
        <div class="panel-body dense">
          <div class="chips">${(meta.ramps || []).map((r) => `<span class="chip mono">${esc(r)}</span>`).join("")}</div>
          <p class="field-hint">字符画同时支持自定义字符集：把从暗到亮的字符连成一串直接传进去即可。</p>
        </div>
      </div>

      <div class="panel"><div class="panel-head"><div><span class="eyebrow">Fonts</span><h2>字体清单</h2></div>
          <div class="head-actions"><button type="button" class="icon-btn" data-act="rescan-fonts" title="重新扫描字体">${icon("refresh")}</button></div>
        </div>
        <div class="panel-body dense">
          <div class="chips">${fontGroupChips()}</div>
          <dl class="kv">
            <dt>可选字体</dt><dd>${(fontLibrary().entries || []).length} 款（含中文 ${fontCjkCount()} 款）</dd>
            <dt>插件内置</dt><dd class="mono">${esc(fontLibrary().bundled_dir || "—")}</dd>
            <dt>下载缓存</dt><dd class="mono">${esc(fontLibrary().cache_dir || "—")}</dd>
          </dl>
          <div class="note">${icon("info")}<span>配字与水印可以单独指定字体：下拉里选系统字体，或选「自定义」填本地路径、字体名，甚至一条 https 直链 —— 直链只下载一次，之后走本地缓存。往内置目录丢了新字体后点右上角重新扫描即可。</span></div>
        </div>
      </div>
    </div>`;
};

/* ==========================================================================
 * Uploads, drag & drop
 * ========================================================================== */

let dropWired = false;

const dragHasFiles = (event) => {
  const dt = event.dataTransfer;
  if (!dt) return false;
  if (dt.types && typeof dt.types.includes === "function") return dt.types.includes("Files");
  // 拿不到 types 时按「不是文件」处理：页面内拖图片不该触发上传遮罩。
  return false;
};

function wireDropzone() {
  const input = $("#file-input");
  if (input && !input.dataset.wired) {
    input.dataset.wired = "1";
    input.addEventListener("change", () => {
      const files = Array.from(input.files || []);
      input.value = "";
      void uploadFiles(files);
    });
  }
  if (dropWired) return;
  dropWired = true;

  const veil = $("#dropveil");
  let depth = 0;
  const show = () => { if (veil) veil.hidden = false; };
  const hide = () => { depth = 0; if (veil) veil.hidden = true; };

  window.addEventListener("dragenter", (event) => {
    if (!dragHasFiles(event)) return;
    event.preventDefault();
    depth += 1;
    show();
  });
  window.addEventListener("dragover", (event) => {
    if (!dragHasFiles(event)) return;
    event.preventDefault();
    show();
  });
  window.addEventListener("dragleave", (event) => {
    if (!dragHasFiles(event)) return;
    depth -= 1;
    if (depth <= 0) hide();
  });
  window.addEventListener("drop", (event) => {
    if (!event.dataTransfer) return;
    event.preventDefault();
    hide();
    void uploadFiles(Array.from(event.dataTransfer.files || []));
  });
}

async function uploadFiles(files) {
  if (!files || !files.length) return;
  const limit = state.meta.limits.max_input_bytes;
  let ok = 0;
  for (const file of files) {
    if (limit && file.size > limit) {
      toast(file.name + " 超出单素材上限 " + fmtBytes(limit), "err");
      continue;
    }
    try {
      absorb(await bridge.upload("upload", file));
      ok += 1;
    } catch (error) {
      toast(file.name + " 上传失败：" + errText(error), "err");
    }
  }
  if (!ok) return;
  toast("已收下 " + ok + " 个素材", "ok");
  paintTabs();
  render();
}

async function fetchUrl(button) {
  const box = $("#url-input");
  const url = box ? box.value.trim() : "";
  if (!url) {
    toast("先贴一个图片或动图直链", "warn");
    return;
  }
  await withBusy(button, async () => {
    try {
      absorb(await apiPost("url", { url }));
      if (box) box.value = "";
      toast("抓取成功", "ok");
      paintTabs();
      render();
    } catch (error) {
      toast("抓取失败：" + errText(error), "err");
    }
  });
}

/* ==========================================================================
 * Pipeline
 * ========================================================================== */

function addStep(opKey) {
  const op = state.opsByKey.get(opKey);
  if (!op) return;
  const max = state.meta.limits.max_chain;
  if (state.steps.length >= max) {
    toast("流水线最多 " + max + " 步，先去掉几步再加", "warn");
    return;
  }
  state.steps.push({ id: nextId(), op: opKey, params: defaultParams(op) });
  // 连点加工序是常态：操作库保持打开，只把滚动位置带过去；抽屉自动弹出让人看见队列。
  const picker = $(".op-picker");
  pendingOpScroll = picker ? picker.scrollTop : null;
  state.pipeOpen = true;
  state.pipeJustGrew = true;
  render("studio");
}

function moveStep(stepId, delta) {
  const index = state.steps.findIndex((s) => s.id === stepId);
  const next = index + delta;
  if (index < 0 || next < 0 || next >= state.steps.length) return;
  const [step] = state.steps.splice(index, 1);
  state.steps.splice(next, 0, step);
  render("studio");
}

async function runPipeline(button) {
  if (!state.selected) {
    toast("先在素材源里点一张图当输入", "warn");
    return;
  }
  if (!state.steps.length) {
    toast("流水线还是空的，先挑一个操作", "warn");
    return;
  }
  await withBusy(button, async () => {
    try {
      const body = {
        token: state.selected,
        steps: state.steps.map((s) => ({ op: s.op, params: s.params })),
      };
      if (state.outputFormat) body.output_format = state.outputFormat;
      const payload = await apiPost("process", body);
      state.result = payload;
      if (payload.kind === "media") {
        absorb(payload);
      } else if (payload.session) {
        state.sessionStats = payload.session;
        paintStatus();
      }
      toast(payload.kind === "text" ? "已生成文本结果" : "处理完成", "ok");
      paintTabs();
      // 出片了就把浮层全收起来，让成品独占舞台。
      state.opsOpen = false;
      state.pipeOpen = false;
      state.stageCompare = false;
      render("studio");
    } catch (error) {
      toast("处理失败：" + errText(error), "err", 6500);
    }
  });
}

/* ==========================================================================
 * Frame timeline actions
 * ========================================================================== */

const frameKept = (frame) => state.frameKeep.get(frame.index) !== false;

function paintKeptCount() {
  if (!state.frames) return;
  const kept = state.frames.frames.filter(frameKept).length;
  const head = $("#kept-count");
  const foot = $("#kept-count-foot");
  if (head) head.textContent = String(kept);
  if (foot) foot.textContent = String(kept);
  const apply = $('[data-act="frames-apply"]');
  if (apply) apply.disabled = kept === 0;
}

async function loadFrames(button) {
  const asset = currentAsset();
  if (!asset || !asset.animated || asset.format === "MP4") {
    toast("帧时间轴只吃多帧动图（GIF / APNG / 动态 WebP）", "warn");
    return;
  }
  await withBusy(button, async () => {
    try {
      const payload = await apiGet("frames", {
        token: asset.token,
        limit: state.meta.limits.frame_preview_limit,
      });
      state.frames = payload;
      state.frameKeep = new Map();
      state.frameDur = new Map();
      render("timeline");
      toast("读到 " + payload.returned + " 帧", "ok");
    } catch (error) {
      toast("读取帧失败：" + errText(error), "err");
    }
  });
}

function bulkFrameDuration() {
  if (!state.frames) return;
  const box = $("#bulk-duration");
  const value = box ? Number(box.value) : NaN;
  if (!Number.isFinite(value) || value < 10) {
    toast("统一时长请填 10ms 以上", "warn");
    return;
  }
  for (const frame of state.frames.frames) {
    if (frameKept(frame)) state.frameDur.set(frame.index, Math.round(value));
  }
  render("timeline");
}

async function applyFrames(button) {
  const data = state.frames;
  if (!data) return;
  const kept = data.frames.filter(frameKept);
  if (!kept.length) {
    toast("至少留一帧下来", "warn");
    return;
  }
  const body = { token: data.token, keep: kept.map((f) => f.index) };
  if (kept.some((f) => state.frameDur.has(f.index))) {
    body.durations = kept.map((f) =>
      state.frameDur.has(f.index) ? state.frameDur.get(f.index) : f.duration
    );
  }
  await withBusy(button, async () => {
    try {
      const payload = await apiPost("frames/edit", body);
      absorb(payload);
      state.result = {
        kind: "media",
        applied: ["帧编辑 · 保留 " + kept.length + " / " + data.returned + " 帧"],
        notes: payload.notes || [],
        result: payload.result,
      };
      state.frames = null;
      state.frameKeep = new Map();
      state.frameDur = new Map();
      toast("新动图已生成", "ok");
      paintTabs();
      go("studio");
    } catch (error) {
      toast("帧编辑失败：" + errText(error), "err", 6500);
    }
  });
}

/* ==========================================================================
 * Split & compose actions
 * ========================================================================== */

function selectSplitOp(key) {
  const op = state.opsByKey.get(key);
  if (!op) return;
  state.splitOp = key;
  state.splitParams = defaultParams(op);
  state.splitResult = null;
  render("split");
}

function selectComposeOp(key) {
  const op = state.opsByKey.get(key);
  if (!op) return;
  state.composeOp = key;
  state.composeParams = defaultParams(op);
  state.composeResult = null;
  render("compose");
}

function toggleComposePick(token) {
  const index = state.composePicks.indexOf(token);
  if (index >= 0) {
    state.composePicks.splice(index, 1);
  } else {
    const max = state.meta.limits.max_compose_items;
    if (state.composePicks.length >= max) {
      toast("一次最多合成 " + max + " 张", "warn");
      return;
    }
    state.composePicks.push(token);
  }
  render(state.view === "split" ? "split" : "compose");
}

/** 把素材库里还没排进队列的都补进来，够不够上限由 pushCompose 兜。 */
function addAllToCompose() {
  const max = state.meta.limits.max_compose_items;
  let added = 0;
  for (const item of state.assets) {
    if (state.composePicks.length >= max) break;
    if (state.composePicks.includes(item.token)) continue;
    state.composePicks.push(item.token);
    added += 1;
  }
  if (!added) {
    toast(state.composePicks.length >= max ? "队列已满（上限 " + max + " 张）" : "素材都已经在队列里了", "warn");
    return;
  }
  toast("加了 " + added + " 张进队列", "ok", 2200);
  paintTabs();
  render(state.view === "split" ? "split" : "compose");
}

/** 顺序带上就地挪一格。delta 只认 ±1。 */
function moveComposePick(token, delta) {
  const from = state.composePicks.indexOf(token);
  if (from < 0 || !delta) return;
  const to = from + (delta > 0 ? 1 : -1);
  if (to < 0 || to >= state.composePicks.length) return;
  const [item] = state.composePicks.splice(from, 1);
  state.composePicks.splice(to, 0, item);
  render("compose");
}

/** 拆完直接接着合：碎片按拆出的顺序灌进队列，然后跳到合成视图。 */
function splitToCompose() {
  const done = state.splitResult;
  if (!done || !done.results.length) return;
  const max = state.meta.limits.max_compose_items;
  state.composePicks = done.results.slice(0, max).map((a) => a.token);
  state.composeResult = null;
  if (done.results.length > max) toast("只取了前 " + max + " 张（合成上限）", "warn");
  paintTabs();
  go("compose");
}

async function runSplit(button) {
  if (!state.selected) {
    toast("先选一个要拆的素材", "warn");
    return;
  }
  await withBusy(button, async () => {
    const keepToken = state.selected;
    try {
      const payload = await apiPost("split", {
        token: keepToken,
        op: state.splitOp,
        params: state.splitParams,
      });
      absorb(payload);
      state.selected = keepToken;
      state.splitResult = payload;
      toast("拆出 " + payload.count + " 张" + (payload.truncated ? "（已截断到上限）" : ""), "ok");
      paintTabs();
      render("split");
    } catch (error) {
      toast("拆分失败：" + errText(error), "err", 6500);
    }
  });
}

async function runCompose(button) {
  if (state.composePicks.length < 2) {
    toast("合成至少要两张素材", "warn");
    return;
  }
  await withBusy(button, async () => {
    try {
      const op = state.opsByKey.get(state.composeOp);
      const payload = await apiPost("compose", {
        tokens: state.composePicks.slice(),
        op: state.composeOp,
        params: state.composeParams,
      });
      absorb(payload);
      state.composeResult = {
        label: (op ? op.label : state.composeOp) + " · " + state.composePicks.length + " 张",
        notes: payload.notes || [],
        result: payload.result,
        elapsed_ms: payload.elapsed_ms,
      };
      toast("合成完成", "ok");
      paintTabs();
      render("compose");
    } catch (error) {
      toast("合成失败：" + errText(error), "err", 6500);
    }
  });
}

/* ==========================================================================
 * Session housekeeping
 * ========================================================================== */

function forgetToken(token) {
  state.assets = state.assets.filter((a) => a.token !== token);
  state.composePicks = state.composePicks.filter((t) => t !== token);
  if (state.selected === token) state.selected = state.assets.length ? state.assets[0].token : null;
  if (state.frames && state.frames.token === token) {
    state.frames = null;
    state.frameKeep = new Map();
    state.frameDur = new Map();
  }
  if (state.splitResult) {
    state.splitResult.results = state.splitResult.results.filter((a) => a.token !== token);
  }
  if (state.result && state.result.result && state.result.result.token === token) state.result = null;
  if (state.composeResult && state.composeResult.result && state.composeResult.result.token === token) {
    state.composeResult = null;
  }
}

async function releaseAll(button) {
  await withBusy(button, async () => {
    try {
      const payload = await apiPost("release", { all: true });
      state.assets = [];
      state.selected = null;
      state.composePicks = [];
      state.frames = null;
      state.frameKeep = new Map();
      state.frameDur = new Map();
      state.splitResult = null;
      state.result = null;
      if (payload.session) state.sessionStats = payload.session;
      paintStatus();
      paintTabs();
      render();
      toast("已释放 " + (payload.removed || 0) + " 个素材", "ok");
    } catch (error) {
      toast("释放失败：" + errText(error), "err");
    }
  });
}

async function releaseOne(token, button) {
  await withBusy(button, async () => {
    try {
      const payload = await apiPost("release", { token });
      forgetToken(token);
      if (payload.session) state.sessionStats = payload.session;
      paintStatus();
      paintTabs();
      render();
    } catch (error) {
      toast("释放失败：" + errText(error), "err");
    }
  });
}

async function reloadLibrary(button) {
  await withBusy(button, async () => {
    try {
      syncLibrary(await apiGet("library"));
      paintTabs();
      render();
      toast("已同步 " + state.assets.length + " 项素材", "ok", 2400);
    } catch (error) {
      toast("刷新失败：" + errText(error), "err");
    }
  });
}

async function reloadMeta(button) {
  await withBusy(button, async () => {
    try {
      hydrateMeta(await apiGet("meta"));
      state.cards = new Map();
      paintThemeMenu();
      paintTabs();
      paintStatus();
      render();
      toast("能力清单已重新载入", "ok", 2400);
    } catch (error) {
      toast("载入失败：" + errText(error), "err");
    }
  });
}

async function rescanFonts(button) {
  await withBusy(button, async () => {
    try {
      const payload = await apiGet("fonts", { refresh: 1 });
      if (state.meta) state.meta.fonts = payload;
      render();
      toast("已扫描到 " + ((payload.entries || []).length) + " 款字体", "ok", 2400);
    } catch (error) {
      toast("扫描失败：" + errText(error), "err");
    }
  });
}

/* ==========================================================================
 * Download & clipboard
 * ========================================================================== */

function assetByToken(token) {
  const known = assetOf(token);
  if (known) return known;
  const out = state.result && state.result.result;
  if (out && out.token === token) return out;
  return null;
}

async function downloadAsset(token) {
  const asset = assetByToken(token);
  const name = (asset && (asset.filename || asset.name)) || "gif-toolbox";
  try {
    await bridge.download("download", { token }, name);
  } catch (error) {
    toast("下载失败：" + errText(error), "err");
  }
}

async function downloadCard(themeKey) {
  try {
    await bridge.download("card/download", { theme: themeKey }, "gif_toolbox_" + themeKey + ".png");
  } catch (error) {
    toast("下载失败：" + errText(error), "err");
  }
}

function fallbackCopy(text) {
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "readonly");
  area.style.position = "fixed";
  area.style.top = "-1000px";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  area.remove();
  toast(ok ? "已复制到剪贴板" : "复制失败，请手动选中文本", ok ? "ok" : "warn");
}

async function copyResultText() {
  const text = (state.result && state.result.text) || "";
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    toast("已复制到剪贴板", "ok", 2400);
  } catch {
    fallbackCopy(text);
  }
}

/* ==========================================================================
 * Theme menu
 * ========================================================================== */

function closeThemeMenu() {
  const menu = $("#theme-menu");
  const button = $("#btn-theme");
  if (menu) menu.hidden = true;
  if (button) button.setAttribute("aria-expanded", "false");
}

function toggleThemeMenu() {
  const menu = $("#theme-menu");
  const button = $("#btn-theme");
  if (!menu) return;
  const open = menu.hidden;
  menu.hidden = !open;
  if (button) button.setAttribute("aria-expanded", open ? "true" : "false");
}

/* ==========================================================================
 * Event delegation
 * ========================================================================== */

function syncSlider(range) {
  const box = range.parentElement && range.parentElement.querySelector("input[type=number][data-bind]");
  if (!box) return;
  box.value = range.value;
  writeParam(box);
}

function syncColorPicker(picker) {
  const box = picker.parentElement && picker.parentElement.querySelector("input[data-bind]");
  if (!box) return;
  const current = String(box.value || "#ffffffff");
  const alpha = current.length >= 9 ? current.slice(7, 9) : "ff";
  box.value = picker.value + alpha;
  writeParam(box);
}

function syncColorText(box) {
  const picker = box.parentElement && box.parentElement.querySelector("input[type=color]");
  if (!picker) return;
  const value = String(box.value || "");
  if (/^#[0-9a-fA-F]{6,8}$/.test(value)) picker.value = value.slice(0, 7);
}

/** 字体下拉只写进旁边那个真正绑参数的输入框，绝不重绘：重绘会打断中文输入。 */
function pickFont(select) {
  const field = select.closest(".font-field");
  const input = field && field.querySelector("input[data-bind]");
  if (!input) return;
  if (select.value === CUSTOM_FONT) {
    input.hidden = false;
    input.focus();
    input.select();
    return;
  }
  input.value = select.value;
  input.hidden = true;
  writeParam(input);
}

function onFieldEvent(event) {
  const target = event.target;
  if (!target || !target.dataset) return;

  if (target.dataset.rangeFor !== undefined) {
    syncSlider(target);
    return;
  }
  if (target.dataset.colorFor !== undefined) {
    syncColorPicker(target);
    return;
  }
  if (target.dataset.frameKeep !== undefined) {
    const index = Number(target.dataset.frameKeep);
    state.frameKeep.set(index, target.checked);
    const cell = target.closest(".frame");
    if (cell) cell.classList.toggle("is-dropped", !target.checked);
    paintKeptCount();
    return;
  }
  if (target.dataset.frameDur !== undefined) {
    const index = Number(target.dataset.frameDur);
    const value = Number(target.value);
    if (Number.isFinite(value) && value >= 10) state.frameDur.set(index, Math.round(value));
    return;
  }
  if (target.dataset.fontPick !== undefined) {
    pickFont(target);
    return;
  }
  if (target.dataset.bind !== undefined) {
    writeParam(target);
    const slider = target.parentElement && target.parentElement.querySelector("input[type=range]");
    if (slider && target.type === "number") slider.value = target.value;
    if (target.type === "text" && target.parentElement && target.parentElement.classList.contains("color-field")) {
      syncColorText(target);
    }
  }
}

function onViewClick(event) {
  const trigger = event.target.closest("[data-act]");
  if (!trigger) return;
  const act = trigger.dataset.act;
  const token = trigger.dataset.token;
  const themeKey = trigger.dataset.theme;
  const value = trigger.dataset.value;

  switch (act) {
    case "pick":
      if (token && token !== state.selected) {
        state.selected = token;
        render();
      }
      break;
    case "pick-frames":
      if (token) {
        state.selected = token;
        state.frames = null;
        state.frameKeep = new Map();
        state.frameDur = new Map();
        render("timeline");
      }
      break;
    case "open-timeline":
      if (token) {
        state.selected = token;
        state.frames = null;
        go("timeline");
        void loadFrames(null);
      }
      break;
    case "compose-add":
    case "compose-drop":
      if (token) toggleComposePick(token);
      break;
    case "compose-clear":
      state.composePicks = [];
      render("compose");
      break;
    case "compose-all":
      addAllToCompose();
      break;
    case "compose-move":
      if (token) moveComposePick(token, Number(value) || 0);
      break;
    case "compose-reverse":
      if (state.composePicks.length > 1) {
        state.composePicks.reverse();
        render("compose");
      }
      break;
    case "compose-continue":
      if (token) {
        state.selected = token;
        go("studio");
      }
      break;
    case "clear-compose":
      state.composeResult = null;
      render("compose");
      break;
    case "clear-split":
      state.splitResult = null;
      paintTabs();
      render("split");
      break;
    case "split-to-compose":
      splitToCompose();
      break;
    case "toggle-param":
      state.paramPop = state.paramPop === value ? null : value || null;
      state.opsOpen = false;
      state.pipeOpen = false;
      render(state.view);
      break;
    case "toggle-ops":
      state.opsOpen = !state.opsOpen;
      if (state.opsOpen) state.opsJustOpened = true;
      render("studio");
      break;
    case "toggle-pipe":
      state.pipeOpen = !state.pipeOpen;
      render("studio");
      break;
    case "toggle-rail":
      state.railOpen = !state.railOpen;
      render(WORK_VIEWS.has(state.view) ? state.view : "studio");
      saveState();
      break;
    case "close-overlays":
      closeStudioOverlays();
      break;
    case "stage-compare":
      state.stageCompare = !state.stageCompare;
      render("studio");
      break;
    case "clear-result":
      state.result = null;
      state.stageCompare = false;
      render("studio");
      break;
    case "op-cat":
      state.opCat = trigger.dataset.cat || "all";
      repaintOpFilters();
      break;
    case "add-step":
      if (trigger.dataset.op) addStep(trigger.dataset.op);
      break;
    case "step-up":
      moveStep(trigger.dataset.step, -1);
      break;
    case "step-down":
      moveStep(trigger.dataset.step, 1);
      break;
    case "step-drop":
      state.steps = state.steps.filter((s) => s.id !== trigger.dataset.step);
      render("studio");
      break;
    case "clear-steps":
      state.steps = [];
      render("studio");
      break;
    case "run":
      void runPipeline(trigger);
      break;
    case "copy-text":
      void copyResultText();
      break;
    case "download":
      if (token) void downloadAsset(token);
      break;
    case "fetch-url":
      void fetchUrl(trigger);
      break;
    case "release-all":
      void releaseAll(trigger);
      break;
    case "release-one":
      if (token) void releaseOne(token, trigger);
      break;
    case "reload-library":
      void reloadLibrary(trigger);
      break;
    case "rescan-fonts":
      void rescanFonts(trigger);
      break;
    case "load-frames":
      void loadFrames(trigger);
      break;
    case "frames-all":
      state.frameKeep = new Map();
      render("timeline");
      break;
    case "frames-invert":
      if (state.frames) {
        for (const frame of state.frames.frames) {
          state.frameKeep.set(frame.index, !frameKept(frame));
        }
        render("timeline");
      }
      break;
    case "frames-odd":
      if (state.frames) {
        for (const frame of state.frames.frames) {
          state.frameKeep.set(frame.index, frame.index % 2 === 1);
        }
        render("timeline");
      }
      break;
    case "frames-bulk":
      bulkFrameDuration();
      break;
    case "frames-reset":
      state.frameKeep = new Map();
      state.frameDur = new Map();
      render("timeline");
      break;
    case "frames-apply":
      void applyFrames(trigger);
      break;
    case "split-op":
      if (value) selectSplitOp(value);
      break;
    case "compose-op":
      if (value) selectComposeOp(value);
      break;
    case "run-split":
      void runSplit(trigger);
      break;
    case "run-compose":
      void runCompose(trigger);
      break;
    case "zoom-card":
      if (themeKey) zoomCard(themeKey);
      break;
    case "zoom-asset":
      if (token) zoomAsset(token);
      break;
    case "apply-theme":
      if (themeKey) {
        applyTheme(themeKey, { persist: true });
        const theme = state.themes.find((t) => t.key === themeKey);
        toast("界面已切到「" + (theme ? theme.name : themeKey) + "」", "ok", 2400);
      }
      break;
    case "card-download":
      if (themeKey) void downloadCard(themeKey);
      break;
    default:
      break;
  }
}

function wireEvents() {
  const views = $("#views");
  views.addEventListener("click", onViewClick);
  views.addEventListener("input", onFieldEvent);
  views.addEventListener("change", onFieldEvent);

  const menu = $("#theme-menu");
  if (menu) {
    menu.addEventListener("click", (event) => {
      const option = event.target.closest("[data-act=theme]");
      if (!option) return;
      applyTheme(option.dataset.theme, { persist: true });
      closeThemeMenu();
    });
  }

  const themeButton = $("#btn-theme");
  if (themeButton) {
    themeButton.addEventListener("click", (event) => {
      event.stopPropagation();
      toggleThemeMenu();
    });
  }

  document.addEventListener("click", (event) => {
    if (!event.target.closest(".theme-picker")) closeThemeMenu();
  });

  const refresh = $("#btn-refresh");
  if (refresh) refresh.addEventListener("click", () => void reloadMeta(refresh));

  const purge = $("#btn-purge");
  if (purge) purge.addEventListener("click", () => void releaseAll(purge));

  const dense = $("#btn-dense");
  if (dense) {
    dense.addEventListener("click", () => {
      state.dense = !state.dense;
      applyDense();
      saveState();
    });
  }

  document.addEventListener("keydown", (event) => {
    // 输入法组词途中的 Esc 属于"取消候选"，不该顺手把浮层也关掉。
    if (event.isComposing) return;
    if (event.key === "Escape") {
      closeThemeMenu();
      const box = $(".lightbox");
      if (box) {
        box.remove();
        return;
      }
      closeStudioOverlays();
      return;
    }
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && WORK_VIEWS.has(state.view)) {
      const wanted = state.view === "split" ? "run-split" : state.view === "compose" ? "run-compose" : "run";
      const run = $(`[data-act="${wanted}"]`);
      if (!run || run.disabled) return;
      event.preventDefault();
      if (wanted === "run-split") void runSplit(run);
      else if (wanted === "run-compose") void runCompose(run);
      else void runPipeline(run);
    }
  });
}

/* ==========================================================================
 * Boot
 * ========================================================================== */

function hydrateMeta(meta) {
  state.meta = meta;
  state.opsByKey = new Map((meta.ops || []).map((op) => [op.key, op]));
  state.themes = meta.themes || [];
  state.sessionStats = meta.session || state.sessionStats || null;
  if (!state.opCat) state.opCat = "all";

  const split = state.opsByKey.get(state.splitOp) || splitOps()[0];
  if (split) {
    if (split.key !== state.splitOp || !Object.keys(state.splitParams).length) {
      state.splitOp = split.key;
      state.splitParams = defaultParams(split);
    }
  }
  const compose = state.opsByKey.get(state.composeOp) || composeOps()[0];
  if (compose) {
    if (compose.key !== state.composeOp || !Object.keys(state.composeParams).length) {
      state.composeOp = compose.key;
      state.composeParams = defaultParams(compose);
    }
  }
}

function bootFailed(message) {
  const box = $("#boot");
  if (!box) return;
  box.innerHTML = "";
  const mark = document.createElement("img");
  mark.src = "./assets/logo.svg";
  mark.width = 72;
  mark.height = 72;
  mark.alt = "";
  const title = document.createElement("strong");
  title.textContent = "没能连上 AstrBot";
  const hint = document.createElement("p");
  hint.textContent = message;
  box.append(mark, title, hint);
}

async function loadPrefs() {
  try {
    const payload = await apiGet("state");
    return payload && payload.state ? payload.state : null;
  } catch {
    return null;
  }
}

async function boot() {
  try {
    if (!bridge) throw new Error("请在 AstrBot Dashboard 的插件页面里打开本页。");
    await bridge.ready();
    hydrateMeta(await apiGet("meta"));

    const prefs = await loadPrefs();
    if (prefs && typeof prefs.theme === "string" && typeof prefs.view === "string") {
      seedSavedPrefs(prefs);
    }
    // 这两个偏好以前只进了"已保存"签名却从没赋回 state：紧凑模式一刷新就没了，
    // 更糟的是签名不一致会立刻把 false 写回 KV，把用户的选择擦掉（#43）。
    if (prefs && prefs.dense !== undefined) state.dense = !!prefs.dense;
    if (prefs && prefs.rail !== undefined) state.railOpen = !!prefs.rail;
    const defaults = state.meta.defaults || {};
    const wanted = (prefs && prefs.theme) || defaults.webui_theme || state.theme;
    if (state.themes.some((t) => t.key === wanted)) state.theme = wanted;
    else if (state.themes.length) state.theme = state.themes[0].key;
    applyTheme(state.theme);

    if (!location.hash && prefs && VIEW_KEYS.includes(prefs.view)) {
      location.hash = "#/" + prefs.view;
    }

    applyDense();
    // 先把后端还活着的素材接回来，再进入路由渲染，避免首屏出现空素材库。
    try { syncLibrary(await apiGet("library")); } catch { /* 素材库不可用不该拦住启动 */ }

    state.ready = true;
    wireEvents();
    window.addEventListener("hashchange", onRoute);
    onRoute();
    paintStatus();

    $("#shell").classList.add("is-ready");
    const bootBox = $("#boot");
    if (bootBox) bootBox.classList.add("is-gone");

    if (typeof bridge.onContext === "function") {
      bridge.onContext(() => {
        if (state.ready) render();
      });
    }
  } catch (error) {
    bootFailed(errText(error));
    toast("初始化失败：" + errText(error), "err", 9000);
  }
}

void boot();
