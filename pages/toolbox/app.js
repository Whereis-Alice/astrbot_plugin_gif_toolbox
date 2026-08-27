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
  { key: "studio", icon: "studio", group: "制作", label: "工作台",
    title: "工作台", subtitle: "投喂素材 · 串起处理步骤 · 一键出片。" },
  { key: "library", icon: "library", group: "制作", label: "素材库",
    title: "素材库", subtitle: "这次会话里的所有素材与产物，随时预览、下载、释放。" },
  { key: "timeline", icon: "timeline", group: "制作", label: "帧时间轴",
    title: "帧时间轴", subtitle: "逐帧取舍与重定时，做出精准的节奏。" },
  { key: "batch", icon: "batch", group: "制作", label: "拆分 · 合成",
    title: "拆分与合成", subtitle: "一张拆成多张，多张并成一张。" },
  { key: "cards", icon: "cards", group: "参考", label: "速查卡",
    title: "速查卡", subtitle: "六套主题的指令速查图，可直接下载分享。" },
  { key: "commands", icon: "commands", group: "参考", label: "指令速查",
    title: "指令速查", subtitle: "聊天里能用的全部指令、别名与参数说明。" },
  { key: "about", icon: "about", group: "参考", label: "关于",
    title: "关于工具箱", subtitle: "运行限额、会话统计与安全须知。" },
];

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
  cards: new Map(),
  cardBusy: new Set(),
  cmdQuery: "",
  savingState: false,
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
  paintMeter();
  return results[0] || null;
}

const assetOf = (token) => state.assets.find((a) => a.token === token) || null;
const currentAsset = () => assetOf(state.selected);

function paintMeter() {
  const stats = state.sessionStats;
  const box = $("#rail-meter");
  if (!box) return;
  if (!stats) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  $("#rail-meter-value").textContent = stats.entries + " / " + stats.max_entries;
  const pct = stats.max_bytes ? Math.min(100, (stats.bytes / stats.max_bytes) * 100) : 0;
  $("#rail-meter-bar").style.width = pct.toFixed(1) + "%";
}

/* ---- theme ------------------------------------------------------------- */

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
}

let stateTimer = null;
let stateSaved = "";

function prefSignature() {
  return JSON.stringify({ theme: state.theme, view: state.view });
}

/** 记下后端已经持有的偏好，避免开场立刻重复写一次 KV。 */
function seedSavedPrefs(payload) {
  stateSaved = payload ? JSON.stringify({ theme: payload.theme, view: payload.view }) : prefSignature();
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
      await apiPost("state", { state: { theme: state.theme, view: state.view } });
      stateSaved = pending;
    } catch {
      /* 偏好保存失败无需打断用户 */
    } finally {
      state.savingState = false;
    }
  }, PREF_SAVE_DELAY);
}

/* ---- router ------------------------------------------------------------ */

function paintNav() {
  const nav = $("#nav");
  if (!nav) return;
  const counts = {
    library: state.assets.length || "",
    commands: state.meta ? state.meta.catalog.command_count : "",
  };
  let html = "";
  let group = null;
  for (const view of VIEWS) {
    if (view.group !== group) {
      group = view.group;
      html += `<span class="nav-group">${esc(group)}</span>`;
    }
    const count = counts[view.key];
    html += `<a class="nav-item${view.key === state.view ? " is-active" : ""}" href="#/${view.key}">
      ${icon(view.icon)}<span>${esc(view.label)}</span>
      ${count ? `<span class="nav-count">${esc(count)}</span>` : ""}
    </a>`;
  }
  nav.innerHTML = html;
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
  const info = VIEWS.find((v) => v.key === view);
  $("#view-title").textContent = info.title;
  $("#view-subtitle").textContent = info.subtitle;
  paintNav();
  for (const section of $$(".view")) {
    section.hidden = section.dataset.view !== view;
  }
  render(view);
  if (changed) {
    window.scrollTo({ top: 0, behavior: "smooth" });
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

function emptyState(title, hint, action = "") {
  return `<div class="empty">
    <img src="./assets/logo.svg" alt="" />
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

function opPickerHtml() {
  const query = state.opQuery.trim().toLowerCase();
  const cat = state.opCat || "all";
  const cats = ["all", ...Object.keys(CATEGORY_LABEL)];
  const chips = cats
    .map((key) => `<button type="button" class="chip${cat === key ? " is-active" : ""}" data-act="op-cat" data-cat="${key}">${esc(key === "all" ? "全部" : CATEGORY_LABEL[key])}</button>`)
    .join("");

  const matches = pipelineOps().filter((op) => {
    if (cat !== "all" && op.category !== cat) return false;
    if (!query) return true;
    return (op.label + " " + op.key + " " + op.summary).toLowerCase().includes(query);
  });

  const buttons = matches.length
    ? matches
        .map((op) => `<button type="button" class="op-btn" data-act="add-step" data-op="${esc(op.key)}" title="${esc(op.summary)}">
          <b>${esc(op.label)}${op.kind === "text" ? " ⌨" : ""}</b>
          <small>${esc(op.summary)}</small>
        </button>`)
        .join("")
    : `<div class="empty" style="grid-column:1/-1"><strong>没有匹配的操作</strong><span>换个关键词试试，或切到别的分类。</span></div>`;

  return `<div class="field">
      <input type="text" id="op-search" value="${esc(state.opQuery)}" placeholder="搜索操作：加速 / 描边 / 字符画…" spellcheck="false" />
    </div>
    <div class="chips">${chips}</div>
    <div class="op-picker">${buttons}</div>`;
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

function resultPanelHtml() {
  const result = state.result;
  if (!result) {
    return `<div class="panel"><div class="panel-head">
        <div><span class="eyebrow">Output</span><h2>成品</h2></div>
      </div>
      <div class="panel-body">${emptyState("还没有产物", "选一个素材、加几个步骤，然后点「开始处理」。")}</div>
    </div>`;
  }

  const applied = (result.applied || []).map((label) => `<span class="chip mono">${esc(label)}</span>`).join("");
  const notes = (result.notes || [])
    .map((note) => `<div class="note">${icon("info")}<span>${esc(note)}</span></div>`)
    .join("");

  let body;
  let actions = "";
  if (result.kind === "text") {
    body = `<pre class="output">${esc(result.text || "")}</pre>`;
    actions = `<button type="button" class="btn sm" data-act="copy-text">${icon("copy")}复制文本</button>`;
  } else {
    const asset = result.result || {};
    body = `<div class="preview checker">
        ${asset.preview ? `<img src="${esc(asset.preview)}" alt="处理结果" />` : icon("library", "xl")}
        <span class="preview-hint">${esc(assetBadges(asset))}</span>
      </div>`;
    actions = `<button type="button" class="btn primary sm" data-act="download" data-token="${esc(asset.token)}">${icon("download")}下载</button>
      <button type="button" class="btn sm" data-act="pick" data-token="${esc(asset.token)}">${icon("refresh")}作为新输入</button>`;
  }

  return `<div class="panel"><div class="panel-head">
      <div><span class="eyebrow">Output</span><h2>成品</h2></div>
      <div class="head-actions">${actions}</div>
    </div>
    <div class="panel-body">
      ${applied ? `<div class="chips">${applied}</div>` : ""}
      ${body}
      ${notes ? `<div class="notes">${notes}</div>` : ""}
    </div>
  </div>`;
}

RENDERERS.studio = () => {
  const asset = currentAsset();
  const limits = state.meta.limits;
  const formats = state.meta.formats;
  const formatOptions = ["", ...formats.animation, ...formats.static]
    .map((f) => `<option value="${esc(f)}"${f === state.outputFormat ? " selected" : ""}>${f ? esc(f) : "跟随默认 (" + esc(state.meta.defaults.animation_output_format) + ")"}</option>`)
    .join("");

  const strip = state.assets.length
    ? `<div class="strip">${state.assets.map((a) => thumbHtml(a, { selected: a.token === state.selected })).join("")}</div>`
    : emptyState("素材库是空的", "拖一张图进来，或粘贴一个直链。");

  const selectedInfo = asset
    ? `<dl class="kv">
        <dt>名称</dt><dd>${esc(asset.name || asset.token)}</dd>
        <dt>规格</dt><dd>${esc(assetBadges(asset))}</dd>
        <dt>标识</dt><dd>${esc(asset.token)}</dd>
      </dl>`
    : `<p class="field-hint">先在上面点一个素材作为输入。</p>`;

  return `<div class="hero">
      <span class="eyebrow">AstrBot Plugin · Motion Studio</span>
      <h2>把静图和动图揉成你想要的样子</h2>
      <p>${state.meta.catalog.command_count} 条聊天指令、${pipelineOps().length} 个可串联的处理操作，全部在这里可视化调参。单个素材上限 ${fmtBytes(limits.max_input_bytes)}，成品上限 ${fmtBytes(limits.max_output_bytes)}。</p>
      <div class="chips" style="margin-top:14px">
        <span class="chip">最长边 ${limits.max_side}px</span>
        <span class="chip">最多 ${limits.max_frames} 帧</span>
        <span class="chip">流水线 ${limits.max_chain} 步</span>
        <span class="chip">合成 ${limits.max_compose_items} 张</span>
      </div>
    </div>

    <div class="grid-2">
      <div class="stack">
        <div class="panel"><div class="panel-head">
            <div><span class="eyebrow">Input</span><h2>投喂素材</h2></div>
          </div>
          <div class="panel-body">
            <label class="dropzone" id="dropzone">
              ${icon("upload", "lg")}
              <strong>拖进来，或点击选择文件</strong>
              <span>GIF · APNG · WebP · PNG · JPEG · MP4</span>
              <input type="file" id="file-input" accept="image/*,video/mp4" multiple />
            </label>
            <div class="field">
              <span class="field-label">从链接抓取</span>
              <div class="urlbar">
                <input type="url" id="url-input" placeholder="https://example.com/cat.gif" spellcheck="false" />
                <button type="button" class="btn" data-act="fetch-url">${icon("link")}抓取</button>
              </div>
              <span class="field-hint">仅允许公网直链，内网与回环地址会被拒绝。</span>
            </div>
          </div>
        </div>

        <div class="panel"><div class="panel-head">
            <div><span class="eyebrow">Assets</span><h2>当前素材</h2></div>
            <div class="head-actions">
              <a class="btn ghost sm" href="#/library">全部</a>
              <button type="button" class="btn ghost sm danger" data-act="release-all">${icon("trash")}清空</button>
            </div>
          </div>
          <div class="panel-body dense">${strip}${selectedInfo}</div>
        </div>
      </div>

      <div class="stack">
        <div class="panel"><div class="panel-head">
            <div><span class="eyebrow">Pipeline</span><h2>处理流水线</h2><p>按顺序执行，最多 ${limits.max_chain} 步。</p></div>
            <div class="head-actions">
              <span class="badge${state.steps.length ? " accent" : ""}">${state.steps.length} / ${limits.max_chain}</span>
              ${state.steps.length ? `<button type="button" class="btn ghost sm" data-act="clear-steps">清空</button>` : ""}
            </div>
          </div>
          <div class="panel-body">
            ${opPickerHtml()}
            <div class="pipeline">
              ${state.steps.length
                ? state.steps.map((step, index) => stepHtml(step, index)).join("")
                : `<div class="note">${icon("info")}<span>还没有步骤。上面点一个操作就会加到流水线里。</span></div>`}
            </div>
          </div>
          <div class="panel-foot">
            <div class="field" style="max-width:220px">
              <span class="field-label">输出格式</span>
              <div class="select-wrap"><select id="output-format">${formatOptions}</select></div>
            </div>
            <span class="spacer"></span>
            <button type="button" class="btn primary" data-act="run" ${state.steps.length && asset ? "" : "disabled"}>${icon("play")}开始处理</button>
          </div>
        </div>

        ${resultPanelHtml()}
      </div>
    </div>`;
};

RENDERERS["studio:after"] = () => {
  const search = $("#op-search");
  if (search) {
    search.addEventListener("input", () => {
      state.opQuery = search.value;
      const picker = $(".op-picker");
      const wrap = document.createElement("div");
      wrap.innerHTML = opPickerHtml();
      if (picker) picker.replaceWith(wrap.querySelector(".op-picker"));
      const chips = $(".panel .chips");
      if (chips) chips.innerHTML = wrap.querySelector(".chips").innerHTML;
    });
  }
  const output = $("#output-format");
  if (output) output.addEventListener("change", () => { state.outputFormat = output.value; });
  wireDropzone();
};

/* ==========================================================================
 * Library
 * ========================================================================== */

function libraryCard(asset) {
  const preview = asset.preview
    ? `<img src="${esc(asset.preview)}" alt="${esc(asset.name || asset.token)}" loading="lazy" />`
    : icon("library", "xl");
  const origin = ORIGIN_LABEL[asset.origin] || asset.origin || "";
  const timeline = asset.animated && asset.format !== "MP4"
    ? `<button type="button" class="btn ghost sm" data-act="open-timeline" data-token="${esc(asset.token)}">${icon("timeline")}帧</button>`
    : "";
  return `<div class="thumb${asset.token === state.selected ? " is-selected" : ""}">
    <span class="thumb-frame checker" data-act="pick" data-token="${esc(asset.token)}" title="设为当前输入">
      ${preview}
      <span class="thumb-tag">${esc(asset.format)}${asset.animated ? " · " + asset.frames + "f" : ""}</span>
    </span>
    <span class="thumb-meta">
      <b>${esc(asset.name || asset.token)}</b>
      <span>${esc((asset.width || "?") + "×" + (asset.height || "?"))} · ${esc(fmtBytes(asset.size))}${origin ? " · " + esc(origin) : ""}</span>
    </span>
    <span class="asset-actions">
      <button type="button" class="btn sm" data-act="download" data-token="${esc(asset.token)}">${icon("download")}下载</button>
      ${timeline}
      <span class="spacer"></span>
      <button type="button" class="icon-btn" data-act="release-one" data-token="${esc(asset.token)}" title="释放">${icon("trash")}</button>
    </span>
  </div>`;
}

RENDERERS.library = () => {
  const stats = state.sessionStats || state.meta.session;
  const head = `<div class="panel"><div class="panel-head">
      <div><span class="eyebrow">Session</span><h2>会话素材</h2><p>素材只存在内存里，超时或重启后自动释放。</p></div>
      <div class="head-actions">
        <span class="badge accent">${stats.entries} / ${stats.max_entries} 项</span>
        <span class="badge">${fmtBytes(stats.bytes)} / ${fmtBytes(stats.max_bytes)}</span>
        <span class="badge">TTL ${esc(fmtDuration(stats.ttl_seconds))}</span>
        <button type="button" class="icon-btn" data-act="reload-library" title="刷新">${icon("refresh")}</button>
        <button type="button" class="btn ghost sm danger" data-act="release-all">${icon("trash")}释放全部</button>
      </div>
    </div></div>`;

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
    return `<div class="panel"><div class="panel-body">${emptyState(
      "没有可编辑的动图",
      "帧时间轴只对多帧动图生效（GIF / APNG / 动态 WebP）。先上传一张动图，或把视频转成动图。",
      `<a class="btn primary sm" href="#/studio">${icon("studio")}去工作台</a>`
    )}</div></div>`;
  }

  const picker = `<div class="panel"><div class="panel-head">
      <div><span class="eyebrow">Target</span><h2>挑一张动图</h2></div>
      <div class="head-actions">
        <button type="button" class="btn sm" data-act="load-frames">${icon("refresh")}读取帧</button>
      </div>
    </div>
    <div class="panel-body dense">
      <div class="strip">${targets.map((a) => thumbHtml(a, { selected: a.token === state.selected, act: "pick-frames" })).join("")}</div>
    </div>
  </div>`;

  const data = state.frames;
  if (!data) return picker;

  const kept = data.frames.filter((f) => state.frameKeep.get(f.index) !== false).length;
  const cells = data.frames
    .map((frame) => {
      const keep = state.frameKeep.get(frame.index) !== false;
      const duration = state.frameDur.has(frame.index) ? state.frameDur.get(frame.index) : frame.duration;
      return `<div class="frame${keep ? "" : " is-dropped"}" data-frame="${frame.index}">
        <div class="frame-img checker">
          <img src="${esc(frame.thumbnail)}" alt="第 ${frame.index} 帧" loading="lazy" />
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

  return picker + `<div class="panel"><div class="panel-head">
      <div><span class="eyebrow">Timeline</span><h2>逐帧取舍与重定时</h2><p>共 ${data.total} 帧${data.truncated ? "（只展示前 " + data.returned + " 帧）" : ""}，当前保留 <b id="kept-count">${kept}</b> 帧。</p></div>
      <div class="head-actions">
        <button type="button" class="btn ghost sm" data-act="frames-all">全选</button>
        <button type="button" class="btn ghost sm" data-act="frames-invert">反选</button>
        <button type="button" class="btn ghost sm" data-act="frames-odd">隔帧保留</button>
      </div>
    </div>
    <div class="panel-body">
      <div class="row">
        <div class="field" style="max-width:170px">
          <span class="field-label">统一时长 <span class="unit">ms</span></span>
          <input type="number" id="bulk-duration" value="80" min="10" max="10000" step="10" />
        </div>
        <button type="button" class="btn sm" data-act="frames-bulk" style="margin-top:20px">应用到保留帧</button>
      </div>
      <div class="frames">${cells}</div>
    </div>
    <div class="panel-foot">
      <span class="badge accent">保留 <b id="kept-count-foot">${kept}</b> / ${data.returned}</span>
      <span class="spacer"></span>
      <button type="button" class="btn ghost" data-act="frames-reset">还原</button>
      <button type="button" class="btn primary" data-act="frames-apply">${icon("check")}生成新动图</button>
    </div>
  </div>`;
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

RENDERERS.batch = () => {
  const asset = currentAsset();
  const splitOp = state.opsByKey.get(state.splitOp) || splitOps()[0];
  const composeOp = state.opsByKey.get(state.composeOp) || composeOps()[0];
  const limits = state.meta.limits;

  const splitResults = state.splitResult
    ? `<div class="asset-grid">${state.splitResult.results.map((a, i) => thumbHtml(a, { order: i + 1 })).join("")}</div>`
    : `<div class="note">${icon("info")}<span>拆出来的每一张都会进素材库，可以直接拿去合成或下载。</span></div>`;

  const splitPanel = `<div class="panel"><div class="panel-head">
      <div><span class="eyebrow">One → Many</span><h2>拆分</h2><p>把动图拆成逐帧，或把长图/精灵图切成网格。</p></div>
    </div>
    <div class="panel-body">
      ${segmented("split-op", splitOps().map((o) => ({ key: o.key, label: o.label })), splitOp.key)}
      <p class="field-hint">${esc(splitOp.summary)}</p>
      <div class="step-params" style="padding:0;border:0">${paramsHtml(splitOp, state.splitParams, "split")}</div>
      <div class="row">
        <span class="badge${asset ? " accent" : ""}">${asset ? esc(asset.name || asset.token) : "未选素材"}</span>
        <span class="spacer"></span>
        <button type="button" class="btn primary sm" data-act="run-split" ${asset ? "" : "disabled"}>${icon("scissors")}拆开</button>
      </div>
      ${state.splitResult ? `<p class="field-hint">共 ${state.splitResult.count} 张${state.splitResult.truncated ? "（已截断到上限）" : ""}。</p>` : ""}
      ${splitResults}
    </div>
  </div>`;

  const picks = state.composePicks
    .map((token, index) => {
      const item = assetOf(token);
      return item ? thumbHtml(item, { order: index + 1, act: "compose-drop" }) : "";
    })
    .join("");

  const pool = state.assets.length
    ? `<div class="strip">${state.assets
        .map((a) => thumbHtml(a, { selected: state.composePicks.includes(a.token), act: "compose-add" }))
        .join("")}</div>`
    : emptyState("素材库是空的", "先去工作台上传几张图。");

  const composePanel = `<div class="panel"><div class="panel-head">
      <div><span class="eyebrow">Many → One</span><h2>合成</h2><p>按点击顺序排列，最多 ${limits.max_compose_items} 张。</p></div>
      <div class="head-actions">
        <span class="badge${state.composePicks.length ? " accent" : ""}">已选 ${state.composePicks.length}</span>
        ${state.composePicks.length ? `<button type="button" class="btn ghost sm" data-act="compose-clear">清空</button>` : ""}
      </div>
    </div>
    <div class="panel-body">
      ${segmented("compose-op", composeOps().map((o) => ({ key: o.key, label: o.label })), composeOp.key)}
      <p class="field-hint">${esc(composeOp.summary)}</p>
      <div class="step-params" style="padding:0;border:0">${paramsHtml(composeOp, state.composeParams, "compose")}</div>
      <span class="field-label">点击加入（再点已选项可移除）</span>
      ${pool}
      ${picks ? `<span class="field-label">合成顺序</span><div class="strip">${picks}</div>` : ""}
      <div class="row end">
        <button type="button" class="btn primary sm" data-act="run-compose" ${state.composePicks.length >= 2 ? "" : "disabled"}>${icon("batch")}合成</button>
      </div>
    </div>
  </div>`;

  return `<div class="grid-halves">${splitPanel}${composePanel}</div>`;
};

/* ==========================================================================
 * Cards gallery
 * ========================================================================== */

RENDERERS.cards = () => {
  const tiles = state.themes
    .map((theme) => {
      const preview = state.cards.get(theme.key);
      const shot = preview
        ? `<img src="${esc(preview)}" alt="${esc(theme.name)} 速查卡" loading="lazy" />`
        : `<div class="skeleton block" style="width:100%;height:100%"></div>`;
      return `<div class="card-tile">
        <div class="card-tile-shot" data-act="zoom-card" data-theme="${esc(theme.key)}">${shot}</div>
        <div class="card-tile-foot">
          <span class="swatches">${(theme.swatches || []).map((c) => `<i style="background:${esc(c)}"></i>`).join("")}</span>
          <span class="meta"><b>${esc(theme.name)}</b><small>${esc(theme.tagline)}</small></span>
          <button type="button" class="icon-btn" data-act="apply-theme" data-theme="${esc(theme.key)}" title="把界面也换成这套主题">${icon("palette")}</button>
          <button type="button" class="icon-btn" data-act="card-download" data-theme="${esc(theme.key)}" title="下载 PNG">${icon("download")}</button>
        </div>
      </div>`;
    })
    .join("");

  return `<div class="panel"><div class="panel-head">
      <div><span class="eyebrow">Reference</span><h2>指令速查卡</h2><p>聊天里发「工具箱」就会收到当前主题的速查卡。</p></div>
      <div class="head-actions"><span class="badge accent">当前 ${esc(state.meta.defaults.card_theme)}</span></div>
    </div></div>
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

function zoomCard(themeKey) {
  const src = state.cards.get(themeKey);
  if (!src) return;
  const box = document.createElement("div");
  box.className = "lightbox";
  box.innerHTML = `<img src="${esc(src)}" alt="速查卡" />`;
  box.addEventListener("click", () => box.remove());
  document.body.appendChild(box);
}

/* ==========================================================================
 * Command reference
 * ========================================================================== */

RENDERERS.commands = () => {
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

  return `<div class="panel"><div class="panel-head">
      <div><span class="eyebrow">Commands</span><h2>聊天指令</h2><p>共 ${catalog.command_count} 条，分 ${catalog.category_count} 类；命中 ${shown} 条。</p></div>
      <div class="head-actions" style="min-width:240px">
        <input type="text" id="cmd-search" value="${esc(state.cmdQuery)}" placeholder="搜索指令、别名或说明…" spellcheck="false" />
      </div>
    </div>
    <div class="table-wrap">
      <table class="cmd">
        <thead><tr><th style="width:120px">指令</th><th>用法与说明</th><th style="width:220px">别名</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  </div>`;
};

RENDERERS["commands:after"] = () => {
  const box = $("#cmd-search");
  if (!box) return;
  box.addEventListener("input", () => {
    state.cmdQuery = box.value;
    const pos = box.selectionStart;
    render("commands");
    const next = $("#cmd-search");
    if (next) {
      next.focus();
      next.setSelectionRange(pos, pos);
    }
  });
};

/* ==========================================================================
 * About
 * ========================================================================== */

RENDERERS.about = () => {
  const meta = state.meta;
  const stats = state.sessionStats || meta.session;
  const limits = meta.limits;
  const repo = "https://github.com/Whereis-Alice/astrbot_plugin_gif_toolbox";

  return `<div class="hero">
      <span class="eyebrow">${esc(meta.plugin)} · v${esc(meta.version)}</span>
      <h2>GIF 工具箱 · Motion Studio</h2>
      <p>一个把静图和动图当成材料来加工的 AstrBot 插件：聊天里一句话就能加速、抠白、配字、拼图；在这个页面里可以把多步操作串成流水线，边看边调。</p>
      <div class="chips" style="margin-top:14px">
        <a class="chip" href="${repo}" target="_blank" rel="noreferrer noopener">${icon("link")}GitHub</a>
        <span class="chip">${meta.catalog.command_count} 条指令</span>
        <span class="chip">${(meta.ops || []).length} 个操作</span>
        <span class="chip">${state.themes.length} 套主题</span>
      </div>
    </div>

    <div class="grid-halves">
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
  return true;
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
  paintNav();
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
      paintNav();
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
  render("studio");
  const steps = $$(".step");
  const last = steps[steps.length - 1];
  if (last) last.scrollIntoView({ block: "nearest", behavior: "smooth" });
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
    toast("先在左边点一个素材当输入", "warn");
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
        paintMeter();
      }
      toast(payload.kind === "text" ? "已生成文本结果" : "处理完成", "ok");
      paintNav();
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
      paintNav();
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
  render("batch");
}

function selectComposeOp(key) {
  const op = state.opsByKey.get(key);
  if (!op) return;
  state.composeOp = key;
  state.composeParams = defaultParams(op);
  render("batch");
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
  render("batch");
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
      paintNav();
      render("batch");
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
      state.result = {
        kind: "media",
        applied: [(op ? op.label : state.composeOp) + " · " + state.composePicks.length + " 张"],
        notes: payload.notes || [],
        result: payload.result,
      };
      toast("合成完成", "ok");
      paintNav();
      go("studio");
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
      paintMeter();
      paintNav();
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
      paintMeter();
      paintNav();
      render();
    } catch (error) {
      toast("释放失败：" + errText(error), "err");
    }
  });
}

async function reloadLibrary(button) {
  await withBusy(button, async () => {
    try {
      const payload = await apiGet("library");
      if (payload && payload.session) state.sessionStats = payload.session;
      paintMeter();
      render();
      toast("已刷新会话状态", "ok", 2400);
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
      paintNav();
      paintMeter();
      render();
      toast("能力清单已重新载入", "ok", 2400);
    } catch (error) {
      toast("载入失败：" + errText(error), "err");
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
      render("batch");
      break;
    case "op-cat":
      state.opCat = trigger.dataset.cat || "all";
      render("studio");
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

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      closeThemeMenu();
      const box = $(".lightbox");
      if (box) box.remove();
      return;
    }
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && state.view === "studio") {
      event.preventDefault();
      const run = $('[data-act="run"]');
      if (run && !run.disabled) void runPipeline(run);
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
    const defaults = state.meta.defaults || {};
    const wanted = (prefs && prefs.theme) || defaults.webui_theme || state.theme;
    if (state.themes.some((t) => t.key === wanted)) state.theme = wanted;
    else if (state.themes.length) state.theme = state.themes[0].key;
    applyTheme(state.theme);

    if (!location.hash && prefs && VIEW_KEYS.includes(prefs.view)) {
      location.hash = "#/" + prefs.view;
    }

    const version = state.meta.version ? String(state.meta.version) : "";
    const label = $("#rail-version");
    if (label) label.textContent = version ? (version.charAt(0) === "v" ? version : "v" + version) : "v—";

    state.ready = true;
    wireEvents();
    window.addEventListener("hashchange", onRoute);
    onRoute();
    paintMeter();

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
