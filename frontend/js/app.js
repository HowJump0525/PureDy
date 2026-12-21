import { api, getApiBase, proxyMediaUrl, setApiBase, taskFileUrl } from "./api.js";
import { icons } from "./icons.js";
import { showToast } from "./toast.js";

/* ================= Utilities ================= */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function fmtBytes(bytes) {
  const n = Number(bytes || 0);
  if (!n || n <= 0) return "—";
  const units = ["B", "KB", "MB", "GB"];
  let idx = 0;
  let val = n;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${idx === 0 ? val.toFixed(0) : val.toFixed(val >= 100 ? 1 : 2)} ${units[idx]}`;
}

function fmtSpeed(bps) {
  const n = Number(bps || 0);
  if (n <= 0) return "";
  return `${fmtBytes(n)}/s`;
}

function fmtDuration(ms) {
  const totalSec = Math.round(Number(ms || 0) / 1000);
  if (!totalSec) return "";
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function fmtCount(n) {
  const num = Number(n || 0);
  if (num >= 100000000) return `${(num / 100000000).toFixed(1)}亿`;
  if (num >= 10000) return `${(num / 10000).toFixed(1)}万`;
  return String(num);
}

function fmtBitrate(kbps) {
  const k = Number(kbps || 0);
  if (!k) return "";
  return k >= 1000 ? `${(k / 1000).toFixed(2)} Mbps` : `${k} kbps`;
}

function fmtTime(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  const pad = (x) => String(x).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fmtEta(downloaded, total, speed) {
  if (!total || !speed || speed <= 0 || downloaded >= total) return "";
  const sec = Math.ceil((total - downloaded) / speed);
  if (sec < 60) return `剩余 ${sec}s`;
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `剩余 ${m}m${s}s`;
}

function detectLocalPlatform(text) {
  const raw = String(text || "").trim();
  if (!raw) return null;
  if (/xiaohongshu\.com|xhslink\.com/i.test(raw)) return "xiaohongshu";
  if (/bilibili\.com|b23\.tv|\bBV1[0-9A-Za-z]{9}\b|\bav\d{4,15}\b/i.test(raw)) return "bilibili";
  if (/douyin\.com|iesdouyin\.com|^\s*\d{18,20}\s*$/i.test(raw)) return "douyin";
  return null;
}

function extractLocalUrlHint(text) {
  return Boolean(detectLocalPlatform(text));
}

function updateDetectedChip(text) {
  const chip = $("#detected-platform");
  if (!chip) return;
  const plat = detectLocalPlatform(text);
  if (!plat) {
    chip.hidden = true;
    chip.textContent = "";
    return;
  }
  chip.hidden = false;
  if (plat === "xiaohongshu") {
    chip.textContent = "小红书";
    chip.className = "detected-chip is-xhs";
  } else if (plat === "bilibili") {
    chip.textContent = "B 站";
    chip.className = "detected-chip is-bili";
  } else {
    chip.textContent = "抖音";
    chip.className = "detected-chip";
  }
}

function platformBadgeHtml(platform) {
  if (platform === "xiaohongshu") {
    return `<span class="badge badge-xhs">小红书</span>`;
  }
  if (platform === "bilibili") {
    return `<span class="badge badge-bili">B 站</span>`;
  }
  return `<span class="badge badge-douyin">抖音</span>`;
}

async function copyText(text, successMsg = "已复制") {
  try {
    await navigator.clipboard.writeText(text);
    showToast(successMsg, "success", 2200);
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    showToast(successMsg, "success", 2200);
  }
}

/* ================= State ================= */
const state = {
  view: "parse",
  batchMode: false,
  parsing: false,
  currentItem: null,
  selectedStreamId: "",
  selectedImageIndices: new Set(),
  imageFormat: "raw",
  wantCover: false,
  wantAudio: false,
  wantLive: false,
  batchResults: [],
  tasks: [],
  taskFilter: "all",
  history: [],
  settings: null,
  sseCleanup: null,
  confirmResolver: null,
};

/* ================= Theme ================= */
const THEME_KEY = "puredy_theme";

function applyTheme(mode) {
  const root = document.documentElement;
  if (mode === "light" || mode === "dark") {
    root.dataset.theme = mode;
  } else {
    delete root.dataset.theme;
  }
  const effectiveDark =
    mode === "dark" || (mode !== "light" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  const ico = $("#theme-icon");
  if (ico) {
    ico.outerHTML = (effectiveDark ? icons.sun : icons.moon).replace("<svg ", `<svg id="theme-icon" `);
  }
}

function initTheme() {
  const saved = localStorage.getItem(THEME_KEY) || "auto";
  applyTheme(saved);
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    const curr = localStorage.getItem(THEME_KEY) || "auto";
    if (curr === "auto") applyTheme("auto");
  });
  $("#btn-theme")?.addEventListener("click", () => {
    const currentEffectiveDark =
      document.documentElement.dataset.theme === "dark" ||
      (!document.documentElement.dataset.theme && window.matchMedia("(prefers-color-scheme: dark)").matches);
    const next = currentEffectiveDark ? "light" : "dark";
    localStorage.setItem(THEME_KEY, next);
    applyTheme(next);
  });
}

/* ================= Dialog Light-Dismiss Fallback ================= */
function initDialogFallbacks() {
  if (!("closedBy" in HTMLDialogElement.prototype)) {
    const outside = (e, dialog) => {
      const r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    for (const dialog of $$('dialog[closedby="any"]')) {
      let pressedOutside = false;
      dialog.addEventListener("pointerdown", (e) => {
        pressedOutside = outside(e, dialog);
      });
      dialog.addEventListener("pointerup", (e) => {
        if (pressedOutside && outside(e, dialog)) dialog.close();
      });
    }
  }

  const confirmDialog = $("#confirm-dialog");
  confirmDialog?.addEventListener("close", () => {
    const val = confirmDialog.returnValue;
    confirmDialog.returnValue = "";
    if (state.confirmResolver) {
      const resolve = state.confirmResolver;
      state.confirmResolver = null;
      resolve(val === "confirm");
    }
  });
}

function askConfirm(title, message, okLabel = "确认") {
  const dialog = $("#confirm-dialog");
  $("#confirm-title").textContent = title;
  $("#confirm-message").textContent = message;
  $("#confirm-ok-btn").textContent = okLabel;
  return new Promise((resolve) => {
    state.confirmResolver = resolve;
    dialog.showModal();
  });
}

/* ================= Navigation ================= */
function switchView(view) {
  state.view = view;
  for (const tab of $$(".nav-tab")) {
    const active = tab.dataset.view === view;
    tab.setAttribute("aria-selected", active ? "true" : "false");
  }
  for (const v of ["parse", "queue", "history"]) {
    const panel = $(`#view-${v}`);
    if (panel) panel.hidden = v !== view;
  }
  if (view === "queue") renderQueue();
  if (view === "history") loadHistory($("#history-search").value);
}

/* ================= Health & SSE ================= */
async function refreshHealth() {
  const dot = $("#backend-dot");
  const label = $("#backend-status");
  const cookieWrap = $("#cookie-status-wrap");
  const cookieText = $("#cookie-status-text");
  try {
    const data = await api.health();
    dot.className = "status-dot online";
    const engineList = [];
    if (data.engines?.iesdouyinSsr) engineList.push("抖音");
    if (data.engines?.bilibiliApi) engineList.push(data.engines?.ffmpeg ? "B站合流" : "B站");
    if (data.engines?.xiaohongshuSsr) engineList.push("小红书");
    label.textContent = engineList.length ? `服务就绪 · ${engineList.join(" / ")}` : "服务就绪";
    const cookies = [];
    if (data.engines?.cookieConfigured) cookies.push("抖音");
    if (data.engines?.bilibiliCookieConfigured) cookies.push("B站");
    if (data.engines?.xiaohongshuCookieConfigured) cookies.push("小红书");
    cookieWrap.hidden = cookies.length === 0;
    if (cookieText && cookies.length) {
      cookieText.textContent = `${cookies.join("/")} Cookie 已配置`;
    }
    return true;
  } catch {
    dot.className = "status-dot offline";
    label.textContent = "无法连接后端服务，请检查运行状态";
    cookieWrap.hidden = true;
    return false;
  }
}

function connectEvents() {
  if (state.sseCleanup) state.sseCleanup();
  state.sseCleanup = api.subscribeEvents({
    onSnapshot(tasks) {
      state.tasks = Array.isArray(tasks) ? tasks : [];
      updateQueueBadge();
      if (state.view === "queue") renderQueue();
    },
    onTask(task) {
      const idx = state.tasks.findIndex((t) => t.id === task.id);
      const prevStatus = idx >= 0 ? state.tasks[idx].status : null;
      if (idx >= 0) {
        state.tasks[idx] = task;
      } else {
        state.tasks.unshift(task);
      }
      updateQueueBadge();
      if (state.view === "queue") renderQueue();
      if (prevStatus && prevStatus !== "completed" && task.status === "completed") {
        showToast(`下载完成：${task.filename}`, "success", 3600);
      } else if (prevStatus && prevStatus !== "failed" && task.status === "failed") {
        showToast(`下载失败：${task.error || task.filename}`, "error", 4800);
      }
    },
    onTaskDeleted({ id }) {
      state.tasks = state.tasks.filter((t) => t.id !== id);
      updateQueueBadge();
      if (state.view === "queue") renderQueue();
    },
    onTasksCleared() {
      state.tasks = state.tasks.filter((t) => ["queued", "downloading", "muxing", "paused"].includes(t.status));
      updateQueueBadge();
      if (state.view === "queue") renderQueue();
    },
  });
}

function updateQueueBadge() {
  const activeCount = state.tasks.filter((t) => t.status === "downloading" || t.status === "queued" || t.status === "muxing").length;
  const badge = $("#queue-badge");
  if (!badge) return;
  badge.hidden = activeCount === 0;
  badge.textContent = String(activeCount);
}

/* ================= Parse Flow ================= */
function setParseError(msg) {
  const el = $("#parse-error");
  if (!msg) {
    el.hidden = true;
    el.innerHTML = "";
    return;
  }
  el.hidden = false;
  el.innerHTML = `${icons.alert}<span>${esc(msg)}</span>`;
}

function toggleBatchMode(force) {
  state.batchMode = typeof force === "boolean" ? force : !state.batchMode;
  $("#single-row").hidden = state.batchMode;
  $("#batch-row").hidden = !state.batchMode;
  const btn = $("#btn-toggle-batch");
  btn.setAttribute("aria-pressed", state.batchMode ? "true" : "false");
  btn.classList.toggle("active", state.batchMode);
  btn.textContent = state.batchMode ? "返回单条" : "批量模式";
  if (state.batchMode) {
    $("#batch-input").focus();
  } else {
    $("#url-input").focus();
  }
}

function updateHeroCompact() {
  const hasContent =
    state.parsing ||
    Boolean(state.currentItem) ||
    state.batchResults.length > 0;
  $("#hero-block").classList.toggle("compact", hasContent);
}

async function handleParseSubmit(e) {
  e.preventDefault();
  setParseError("");
  if (state.batchMode) {
    await runBatchParse();
  } else {
    await runSingleParse();
  }
}

async function runSingleParse(overrideInput, page = null) {
  const inputEl = $("#url-input");
  const raw = (overrideInput ?? inputEl.value).trim();
  if (!raw) {
    setParseError("请先粘贴抖音、B 站或小红书链接、分享口令或 BV 号");
    inputEl.focus();
    return;
  }
  if (overrideInput) inputEl.value = overrideInput;
  $("#btn-clear-input").hidden = !inputEl.value;
  updateDetectedChip(inputEl.value);

  state.parsing = true;
  state.batchResults = [];
  $("#batch-container").hidden = true;
  $("#result-container").hidden = true;
  $("#recent-strip").hidden = true;
  $("#parse-skeleton").hidden = false;
  updateHeroCompact();

  const submitBtn = $("#btn-parse-submit");
  submitBtn.disabled = true;
  submitBtn.innerHTML = `${icons.loader}<span>解析中</span>`;

  try {
    const item = await api.parse(raw, page);
    presentParsedItem(item);
    loadRecentStrip();
  } catch (err) {
    setParseError(err.message || "解析失败，请稍后重试");
    state.currentItem = null;
    updateHeroCompact();
  } finally {
    state.parsing = false;
    $("#parse-skeleton").hidden = true;
    submitBtn.disabled = false;
    submitBtn.textContent = "解析";
  }
}

async function runBatchParse() {
  const raw = $("#batch-input").value.trim();
  if (!raw) {
    setParseError("请至少粘贴一条抖音链接");
    $("#batch-input").focus();
    return;
  }
  state.parsing = true;
  state.currentItem = null;
  $("#result-container").hidden = true;
  $("#recent-strip").hidden = true;
  $("#batch-container").hidden = true;
  updateHeroCompact();

  const btn = $("#btn-batch-submit");
  btn.disabled = true;
  btn.innerHTML = `${icons.loader}<span>正在解析…</span>`;

  try {
    const results = await api.parseBatch(raw);
    state.batchResults = results;
    renderBatchResults();
    const okCount = results.filter((r) => r.ok).length;
    showToast(`批量解析完成：成功 ${okCount} / ${results.length}`, okCount > 0 ? "success" : "error");
    loadRecentStrip();
  } catch (err) {
    setParseError(err.message || "批量解析失败");
  } finally {
    state.parsing = false;
    btn.disabled = false;
    btn.textContent = "批量解析";
    updateHeroCompact();
  }
}

function presentParsedItem(item) {
  state.currentItem = item;
  state.imageFormat = "raw";
  state.wantCover = false;
  state.wantAudio = false;
  state.wantLive = false;
  if (item.mediaType === "video") {
    const streams = item.streams || [];
    const preferLossless = state.settings?.preferLossless !== false;
    const chosen = preferLossless
      ? streams.find((s) => s.isLossless) || streams[0]
      : streams.find((s) => s.browserCompatible) || streams[0];
    state.selectedStreamId = chosen ? chosen.id : "";
  } else {
    state.selectedImageIndices = new Set((item.images || []).map((i) => i.index));
  }
  renderInspector();
  updateHeroCompact();
}

function getSelectedStream() {
  if (!state.currentItem || state.currentItem.mediaType !== "video") return null;
  const streams = state.currentItem.streams || [];
  return streams.find((s) => s.id === state.selectedStreamId) || streams[0] || null;
}

function renderInspector() {
  const container = $("#result-container");
  const item = state.currentItem;
  if (!item) {
    container.hidden = true;
    container.innerHTML = "";
    return;
  }

  container.hidden = false;
  const coverSrc = item.coverUrl ? proxyMediaUrl(item.coverUrl) : "";
  const avatarSrc = item.author?.avatarUrl ? proxyMediaUrl(item.author.avatarUrl) : "";
  const stats = item.stats || {};

  const isBili = item.platform === "bilibili";
  const isXhs = item.platform === "xiaohongshu";
  const authorRow = `
    <div class="author-row">
      <div class="author-info">
        ${avatarSrc ? `<img class="author-avatar" src="${esc(avatarSrc)}" alt="" width="30" height="30">` : ""}
        <div style="min-inline-size:0;">
          <div class="author-name">${esc(item.author?.nickname || "未知作者")}</div>
          ${item.author?.uniqueId ? `<div class="author-handle">${esc(isBili ? item.author.uniqueId : (isXhs ? `ID ${item.author.uniqueId.slice(0, 12)}` : `@${item.author.uniqueId}`))}</div>` : ""}
        </div>
      </div>
      <div style="display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap;">
        ${platformBadgeHtml(item.platform)}
        <span class="badge badge-lossless">${icons.shield}<span>${isBili ? "原流直出" : "无水印"}</span></span>
        <span class="engine-pill">${esc(item.mediaType === "images" ? "图集" : "视频")} · ${esc(item.engine)}</span>
      </div>
    </div>
  `;

  const statsRow = `
    <div class="stats-row">
      <span class="stat-item">${icons.heart}<span>${fmtCount(stats.diggCount)}</span></span>
      <span class="stat-item">${icons.comment}<span>${fmtCount(stats.commentCount)}</span></span>
      <span class="stat-item">${icons.bookmark}<span>${fmtCount(stats.collectCount)}</span></span>
      <span class="stat-item">${icons.share}<span>${fmtCount(stats.shareCount)}</span></span>
      ${item.durationMs ? `<span class="stat-item mono">${fmtDuration(item.durationMs)}</span>` : ""}
    </div>
  `;

  if (item.mediaType === "images") {
    const imgs = item.images || [];
    const hasLive = imgs.some((i) => i.liveVideoUrl);
    const hasFormatChoices = imgs.some((i) => i.pngUrl && i.jpgUrl);
    const selectedCount = state.selectedImageIndices.size;

    container.innerHTML = `
      <article class="inspector-card images-layout">
        <div class="inspector-body">
          ${authorRow}
          <h2 class="item-title">${esc(item.title)}</h2>
          ${statsRow}
          <div class="section-label">
            <span>无水印原图 · 已选 ${selectedCount} / ${imgs.length} 张</span>
            <div style="display:inline-flex;align-items:center;gap:10px;flex-wrap:wrap;">
              ${
                hasFormatChoices
                  ? `<div class="seg-inline" role="group" aria-label="图片导出格式">
                      <button type="button" class="seg-btn ${state.imageFormat === "raw" ? "active" : ""}" data-img-fmt="raw">原图直出</button>
                      <button type="button" class="seg-btn ${state.imageFormat === "png" ? "active" : ""}" data-img-fmt="png">无损 PNG</button>
                      <button type="button" class="seg-btn ${state.imageFormat === "jpg" ? "active" : ""}" data-img-fmt="jpg">高兼容 JPG</button>
                    </div>`
                  : ""
              }
              <button type="button" class="link-btn" id="btn-img-toggle-all">
                ${selectedCount === imgs.length ? "取消全选" : "全选"}
              </button>
            </div>
          </div>
          <div class="images-grid">
            ${imgs
              .map((img) => {
                const sel = state.selectedImageIndices.has(img.index);
                const src = proxyMediaUrl(img.previewUrl || img.url);
                return `
                  <div class="image-tile ${sel ? "selected" : ""}" data-img-index="${img.index}" role="checkbox" aria-checked="${sel}" tabindex="0">
                    <img src="${esc(src)}" alt="图集第 ${img.index} 张" loading="lazy" width="300" height="400">
                    <span class="image-tile-index">#${img.index}${img.width && img.height ? ` · ${img.width}×${img.height}` : ""}${img.liveVideoUrl ? " · LIVE" : ""}</span>
                    <button type="button" class="image-tile-check" data-check-only="${img.index}" aria-label="选择第 ${img.index} 张">
                      ${sel ? icons.check : ""}
                    </button>
                  </div>
                `;
              })
              .join("")}
          </div>
          <div class="extras-row">
            ${hasLive ? `<label class="check-label"><input type="checkbox" id="chk-live" ${state.wantLive ? "checked" : ""}><span>同时下载实况视频 (.mp4)</span></label>` : ""}
            ${item.audio ? `<label class="check-label"><input type="checkbox" id="chk-audio" ${state.wantAudio ? "checked" : ""}><span>同时下载背景原声 (.${esc(item.audio.ext)})</span></label>` : ""}
          </div>
          <div class="inspector-actions">
            <button type="button" class="btn btn-primary btn-lg" id="btn-download-images" ${selectedCount === 0 ? "disabled" : ""}>
              ${icons.download}
              <span>下载所选原图 (${selectedCount})</span>
            </button>
            <button type="button" class="btn btn-lg" id="btn-copy-share">
              ${icons.copy}
              <span>复制作品链接</span>
            </button>
          </div>
        </div>
      </article>
    `;

    for (const fmtBtn of $$("[data-img-fmt]", container)) {
      fmtBtn.addEventListener("click", () => {
        state.imageFormat = fmtBtn.dataset.imgFmt;
        for (const other of $$("[data-img-fmt]", container)) {
          other.classList.toggle("active", other === fmtBtn);
        }
      });
    }

    $("#btn-img-toggle-all")?.addEventListener("click", () => {
      if (state.selectedImageIndices.size === imgs.length) {
        state.selectedImageIndices.clear();
      } else {
        state.selectedImageIndices = new Set(imgs.map((i) => i.index));
      }
      renderInspector();
    });

    for (const tile of $$(".image-tile", container)) {
      const idx = Number(tile.dataset.imgIndex);
      tile.addEventListener("click", (ev) => {
        if (ev.target.closest("[data-check-only]")) {
          if (state.selectedImageIndices.has(idx)) state.selectedImageIndices.delete(idx);
          else state.selectedImageIndices.add(idx);
          renderInspector();
          return;
        }
        const imgObj = imgs.find((i) => i.index === idx);
        if (imgObj) {
          $("#lightbox-img").src = proxyMediaUrl(imgObj.previewUrl || imgObj.url);
          $("#lightbox-dialog").showModal();
        }
      });
      tile.addEventListener("keydown", (ev) => {
        if (ev.key === " " || ev.key === "Enter") {
          ev.preventDefault();
          if (state.selectedImageIndices.has(idx)) state.selectedImageIndices.delete(idx);
          else state.selectedImageIndices.add(idx);
          renderInspector();
        }
      });
    }

    $("#chk-live")?.addEventListener("change", (e) => (state.wantLive = e.target.checked));
    $("#chk-audio")?.addEventListener("change", (e) => (state.wantAudio = e.target.checked));
    $("#btn-copy-share")?.addEventListener("click", () => copyText(item.shareUrl, "已复制作品链接"));
    $("#btn-download-images")?.addEventListener("click", async () => {
      const btn = $("#btn-download-images");
      btn.disabled = true;
      try {
        const created = await api.createDownloads({
          awemeId: item.awemeId,
          item,
          downloadImages: true,
          imageFormat: state.imageFormat,
          imageIndices: Array.from(state.selectedImageIndices).sort((a, b) => a - b),
          downloadLiveVideos: state.wantLive,
          downloadAudio: state.wantAudio,
        });
        showToast(`已加入 ${created.length} 个原图下载任务`, "success");
        switchView("queue");
      } catch (err) {
        showToast(err.message, "error");
        btn.disabled = false;
      }
    });
    return;
  }

  /* ---- Video Layout ---- */
  const streams = item.streams || [];
  const selected = getSelectedStream();
  const isLandscape = selected && selected.width && selected.height && selected.width > selected.height;
  const pages = Array.isArray(item.pages) ? item.pages : [];
  const lockedQualities = Array.isArray(item.lockedQualities) ? item.lockedQualities : [];

  // Real bitrate comparison vs highest standard transcoded stream (Douyin / Xiaohongshu)
  let gainNote = "";
  if (!isBili) {
    const master = streams.find((s) => s.isLossless);
    const trans = streams.find((s) => !s.isLossless && s.bitrateKbps > 0);
    if (master && trans && master.bitrateKbps > 0 && trans.bitrateKbps > 0) {
      const ratio = master.bitrateKbps / trans.bitrateKbps;
      if (ratio >= 1.25) {
        const short = Math.min(trans.width || 0, trans.height || 0);
        const long_ = Math.max(trans.width || 0, trans.height || 0);
        const tier = (long_ >= 1900 || short >= 1000) ? "1080P" : (long_ >= 1200 || short >= 700 ? "720P" : "转码流");
        gainNote = `${icons.sparkles}<span>原画码率达转码 ${tier} 的 ${ratio.toFixed(1)}×</span>`;
      }
    }
  } else if (selected?.isDash) {
    gainNote = `${icons.sparkles}<span>音视频分离流 · 自动无损合流</span>`;
  }

  const pagesBarHtml =
    isBili && pages.length > 1
      ? `
        <div class="pages-bar">
          <div class="section-label">
            <span>分 P 选集（共 ${pages.length} 集）</span>
            <button type="button" class="link-btn" id="btn-bili-dl-all-pages">下载全部分 P</button>
          </div>
          <div class="pages-scroll">
            ${pages
              .map(
                (p) =>
                  `<button type="button" class="page-pill ${p.page === item.currentPage ? "active" : ""}" data-bili-page="${p.page}" title="P${p.page} ${esc(p.part)}">P${p.page} · ${esc(p.part)}</button>`
              )
              .join("")}
          </div>
        </div>
      `
      : "";

  container.innerHTML = `
    <article class="inspector-card">
      <div class="preview-stage ${isLandscape ? "landscape" : ""}" id="preview-stage">
        ${coverSrc ? `<img src="${esc(coverSrc)}" alt="${esc(item.title)}" width="${isLandscape ? 640 : 360}" height="${isLandscape ? 360 : 540}" id="preview-poster">` : ""}
        ${
          item.previewUrl
            ? `<button type="button" class="preview-play-overlay" id="btn-play-preview" aria-label="在线预览视频">
                <span class="preview-play-circle">${icons.play}</span>
              </button>`
            : ""
        }
        <span class="preview-wm-badge">${icons.shield}<span>${isBili ? "B 站预览" : "无水印预览"}</span></span>
        ${item.durationMs ? `<span class="preview-duration">${fmtDuration(item.durationMs)}</span>` : ""}
      </div>

      <div class="inspector-body">
        ${authorRow}
        <h2 class="item-title">${esc(item.title)}</h2>
        ${statsRow}
        ${pagesBarHtml}

        <div class="section-label">
          <span>${isBili ? "选择下载画质（DASH 无损合流 / MP4 直出）" : (isXhs ? "选择下载画质（小红书无水印直链）" : "选择下载画质（字节原始直链）")}</span>
          ${gainNote ? `<span class="ratio-gain-note">${gainNote}</span>` : ""}
        </div>

        <div class="quality-list" role="radiogroup" aria-label="画质档位">
          ${streams
            .map((s) => {
              const active = selected && s.id === selected.id;
              const badgeCls = s.isLossless ? "badge-lossless" : s.browserCompatible ? "badge-compat" : "badge-neutral";
              const specs = [
                s.resolution || "",
                s.fps ? `${Number(s.fps) % 1 === 0 ? s.fps : s.fps.toFixed(1)} fps` : "",
                s.codec || "",
                fmtBitrate(s.bitrateKbps),
                s.hasAudio ? (s.audioCodec || "AAC") : "无音轨",
              ].filter(Boolean);
              return `
                <button type="button" class="quality-option ${active ? "selected" : ""}" role="radio" aria-checked="${active}" data-stream-id="${esc(s.id)}">
                  <span class="quality-radio" aria-hidden="true"></span>
                  <span class="quality-main">
                    <span class="quality-head">
                      <span class="quality-name">${esc(s.label)}</span>
                      <span class="badge ${badgeCls}">${esc(s.badge)}</span>
                    </span>
                    <span class="quality-specs">${specs.map((x) => `<span>${esc(x)}</span>`).join("<span>·</span>")}</span>
                  </span>
                  <span class="quality-size">${fmtBytes(s.sizeBytes)}</span>
                </button>
              `;
            })
            .join("")}
        </div>

        ${
          lockedQualities.length
            ? `<div class="locked-hint">${icons.info}<span>在设置中填入 B 站 Cookie（SESSDATA）可进一步解锁：${esc(lockedQualities.join(" / "))}</span></div>`
            : ""
        }

        <div class="extras-row">
          ${item.coverUrl ? `<label class="check-label"><input type="checkbox" id="chk-cover" ${state.wantCover ? "checked" : ""}><span>同时下载封面</span></label>` : ""}
          ${item.audio ? `<label class="check-label"><input type="checkbox" id="chk-audio" ${state.wantAudio ? "checked" : ""}><span>同时下载原声音频 (.${esc(item.audio.ext)})</span></label>` : ""}
        </div>

        <div class="inspector-actions">
          <button type="button" class="btn btn-primary btn-lg" id="btn-download-video" ${selected ? "" : "disabled"}>
            ${icons.download}
            <span>${selected ? `${selected.isLossless ? "下载无损原画" : "下载所选画质"} (${fmtBytes(selected.sizeBytes)})` : "无可用流"}</span>
          </button>
          <button type="button" class="btn btn-lg" id="btn-copy-direct" ${selected ? "" : "disabled"}>
            ${icons.copy}
            <span>复制直链</span>
          </button>
        </div>
      </div>
    </article>
  `;

  // Bilibili multi-P switch & download-all
  for (const pBtn of $$("[data-bili-page]", container)) {
    pBtn.addEventListener("click", () => {
      const pNum = Number(pBtn.dataset.biliPage);
      if (pNum && pNum !== item.currentPage) {
        runSingleParse(item.bvid || item.shareUrl, pNum);
      }
    });
  }
  $("#btn-bili-dl-all-pages")?.addEventListener("click", async () => {
    const btn = $("#btn-bili-dl-all-pages");
    btn.disabled = true;
    btn.textContent = "正在加入队列…";
    let added = 0;
    for (const p of pages) {
      try {
        const pItem = p.page === item.currentPage ? item : await api.parse(item.bvid || item.shareUrl, p.page);
        if (pItem?.streams?.length) {
          await api.createDownloads({
            awemeId: pItem.awemeId,
            item: pItem,
            streamId: pItem.streams[0].id,
          });
          added++;
        }
      } catch {}
    }
    showToast(`已将 ${added} / ${pages.length} 集加入下载队列`, added > 0 ? "success" : "error");
    if (added > 0) switchView("queue");
    btn.disabled = false;
    btn.textContent = "下载全部分 P";
  });

  // Play inline preview through Range-aware local proxy
  $("#btn-play-preview")?.addEventListener("click", () => {
    const stage = $("#preview-stage");
    const src = proxyMediaUrl(item.previewUrl);
    const posterAttr = coverSrc ? `poster="${esc(coverSrc)}"` : "";
    stage.innerHTML = `<video controls autoplay playsinline preload="metadata" ${posterAttr} src="${esc(src)}"></video>`;
    const vid = $("video", stage);
    vid?.addEventListener("error", () => {
      showToast("当前浏览器不支持直接解码该视频编码，但下载文件可用本地播放器正常无损播放。", "info", 4800);
    });
  });

  // Quality switch
  for (const opt of $$(".quality-option", container)) {
    opt.addEventListener("click", () => {
      state.selectedStreamId = opt.dataset.streamId;
      for (const other of $$(".quality-option", container)) {
        const isSel = other.dataset.streamId === state.selectedStreamId;
        other.classList.toggle("selected", isSel);
        other.setAttribute("aria-checked", isSel ? "true" : "false");
      }
      const chosen = getSelectedStream();
      const dlBtn = $("#btn-download-video");
      if (chosen && dlBtn) {
        dlBtn.innerHTML = `${icons.download}<span>${chosen.isLossless ? "下载无损原画" : "下载所选画质"} (${fmtBytes(chosen.sizeBytes)})</span>`;
      }
    });
  }

  $("#chk-cover")?.addEventListener("change", (e) => (state.wantCover = e.target.checked));
  $("#chk-audio")?.addEventListener("change", (e) => (state.wantAudio = e.target.checked));
  $("#btn-copy-direct")?.addEventListener("click", () => {
    const chosen = getSelectedStream();
    if (chosen) {
      const ref = isXhs ? "https://www.xiaohongshu.com/" : (isBili ? "https://www.bilibili.com/" : "https://www.douyin.com/");
      copyText(chosen.url, `已复制直链（外部下载需携带 Referer: ${ref}）`);
    }
  });

  $("#btn-download-video")?.addEventListener("click", async () => {
    const chosen = getSelectedStream();
    if (!chosen) return;
    const btn = $("#btn-download-video");
    btn.disabled = true;
    try {
      const created = await api.createDownloads({
        awemeId: item.awemeId,
        item,
        streamId: chosen.id,
        downloadCover: state.wantCover,
        downloadAudio: state.wantAudio,
      });
      showToast(
        created.length > 1 ? `已加入 ${created.length} 个下载任务` : `已开始下载：${chosen.label}`,
        "success"
      );
      switchView("queue");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });
}

/* ================= Batch Results ================= */
function renderBatchResults() {
  const box = $("#batch-container");
  const rows = state.batchResults || [];
  if (!rows.length) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  const okItems = rows.filter((r) => r.ok && r.data);
  box.hidden = false;
  box.innerHTML = `
    <div class="panel-header">
      <span class="panel-title">批量解析结果（${okItems.length} / ${rows.length} 成功）</span>
      <button type="button" class="btn btn-primary btn-sm" id="btn-batch-dl-all" ${okItems.length ? "" : "disabled"}>
        ${icons.download}
        <span>全部下载最高无损画质</span>
      </button>
    </div>
    <div>
      ${rows
        .map((r, idx) => {
          if (!r.ok) {
            return `
              <div class="list-row">
                <div class="list-info">
                  <div class="list-title" style="color:var(--danger);">${esc(r.input)}</div>
                  <div class="list-meta">${esc(r.error || "解析失败")}</div>
                </div>
                <span class="badge badge-danger">失败</span>
              </div>
            `;
          }
          const it = r.data;
          const best = it.bestQuality;
          const thumb = it.coverUrl ? proxyMediaUrl(it.coverUrl) : "";
          return `
            <div class="list-row">
              ${thumb ? `<img class="list-thumb" src="${esc(thumb)}" alt="" width="46" height="60" loading="lazy">` : ""}
              <div class="list-info">
                <div class="list-title">${esc(it.title)}</div>
                <div class="list-meta">
                  ${platformBadgeHtml(it.platform)}
                  <span>${esc(it.author?.nickname || "")}</span>
                  <span>·</span>
                  <span>${esc(it.mediaType === "images" ? `${it.images.length} 张图集` : best?.label || "视频")}</span>
                  ${best?.resolution ? `<span>· ${esc(best.resolution)}</span>` : ""}
                  ${best?.sizeBytes ? `<span>· ${fmtBytes(best.sizeBytes)}</span>` : ""}
                </div>
              </div>
              <button type="button" class="btn btn-sm" data-batch-inspect="${idx}">检视</button>
              <button type="button" class="btn btn-primary btn-sm" data-batch-dl="${idx}">下载</button>
            </div>
          `;
        })
        .join("")}
    </div>
  `;

  for (const b of $$("[data-batch-inspect]", box)) {
    b.addEventListener("click", () => {
      const r = rows[Number(b.dataset.batchInspect)];
      if (r?.ok && r.data) {
        presentParsedItem(r.data);
        $("#result-container").scrollIntoView({ behavior: "smooth", block: "start" });
      }
    });
  }

  for (const b of $$("[data-batch-dl]", box)) {
    b.addEventListener("click", async () => {
      const r = rows[Number(b.dataset.batchDl)];
      if (!r?.ok || !r.data) return;
      try {
        await api.createDownloads({
          awemeId: r.data.awemeId,
          item: r.data,
          streamId: r.data.streams?.[0]?.id || "",
          downloadImages: r.data.mediaType === "images",
        });
        showToast("已加入下载队列", "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  $("#btn-batch-dl-all")?.addEventListener("click", async () => {
    const btn = $("#btn-batch-dl-all");
    btn.disabled = true;
    let total = 0;
    for (const r of okItems) {
      try {
        const res = await api.createDownloads({
          awemeId: r.data.awemeId,
          item: r.data,
          streamId: r.data.streams?.[0]?.id || "",
          downloadImages: r.data.mediaType === "images",
        });
        total += res.length;
      } catch {}
    }
    showToast(`已将 ${total} 个任务加入下载队列`, "success");
    switchView("queue");
    btn.disabled = false;
  });
}

/* ================= Recent Strip ================= */
async function loadRecentStrip() {
  const strip = $("#recent-strip");
  if (state.currentItem || state.batchResults.length || state.parsing) {
    strip.hidden = true;
    return;
  }
  try {
    const rows = await api.listHistory("");
    const top = rows.slice(0, 3);
    if (!top.length) {
      strip.hidden = true;
      return;
    }
    strip.hidden = false;
    strip.innerHTML = `
      <div class="section-label" style="padding-inline:4px;">
        <span>最近解析</span>
        <button type="button" class="link-btn" id="btn-goto-history">查看全部</button>
      </div>
      ${top
        .map((r) => {
          const thumb = r.coverUrl ? proxyMediaUrl(r.coverUrl) : "";
          return `
            <button type="button" class="recent-item" data-recent-id="${esc(r.awemeId)}">
              ${thumb ? `<img class="list-thumb square" src="${esc(thumb)}" alt="" width="46" height="46" loading="lazy">` : ""}
              <div class="list-info">
                <div class="list-title">${esc(r.title)}</div>
                <div class="list-meta">
                  ${platformBadgeHtml(r.platform)}
                  <span>${esc(r.author)}</span>
                  ${r.bestResolution ? `<span>· ${esc(r.bestResolution)}</span>` : ""}
                  ${r.bestSize ? `<span>· ${fmtBytes(r.bestSize)}</span>` : ""}
                  ${r.bestIsLossless ? `<span class="badge badge-lossless">原画</span>` : ""}
                </div>
              </div>
              <span class="badge badge-neutral">重开</span>
            </button>
          `;
        })
        .join("")}
    `;
    $("#btn-goto-history")?.addEventListener("click", () => switchView("history"));
    for (const btn of $$("[data-recent-id]", strip)) {
      btn.addEventListener("click", async () => {
        try {
          const full = await api.getHistoryItem(btn.dataset.recentId);
          presentParsedItem(full);
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    }
  } catch {
    strip.hidden = true;
  }
}

/* ================= Queue Rendering ================= */
const STATUS_LABELS = {
  queued: ["排队中", "badge-neutral"],
  downloading: ["下载中", "badge-compat"],
  muxing: ["无损合流中", "badge-compat"],
  paused: ["已暂停", "badge-warn"],
  completed: ["已完成", "badge-lossless"],
  failed: ["失败", "badge-danger"],
  cancelled: ["已取消", "badge-neutral"],
};

function renderQueue() {
  const host = $("#queue-content");
  let list = state.tasks;
  if (state.taskFilter === "active") {
    list = list.filter((t) => t.status === "queued" || t.status === "downloading" || t.status === "muxing");
  } else if (state.taskFilter === "completed") {
    list = list.filter((t) => t.status === "completed");
  } else if (state.taskFilter === "failed") {
    list = list.filter((t) => t.status === "failed" || t.status === "paused" || t.status === "cancelled");
  }

  if (!list.length) {
    host.innerHTML = `
      <div class="empty-state">
        ${icons.inbox}
        <div class="empty-title">当前没有下载任务</div>
        <div class="empty-desc">在「解析」页粘贴抖音或 B 站链接，选定最高画质即可零重编码直下。</div>
        <button type="button" class="btn btn-sm" id="btn-empty-go-parse">前往解析</button>
      </div>
    `;
    $("#btn-empty-go-parse")?.addEventListener("click", () => switchView("parse"));
    return;
  }

  host.innerHTML = `<div class="task-list">${list
    .map((t) => {
      const [statusText, statusCls] = STATUS_LABELS[t.status] || [t.status, "badge-neutral"];
      const thumb = t.coverUrl ? proxyMediaUrl(t.coverUrl) : "";
      const isIndet = t.status === "queued" || t.status === "muxing" || (t.status === "downloading" && !t.totalBytes);
      const progCls =
        t.status === "completed"
          ? "is-done"
          : t.status === "failed"
            ? "is-failed"
            : t.status === "paused"
              ? "is-paused"
              : "";
      const pctText = t.status === "completed" ? "100%" : isIndet ? "—" : `${Number(t.progress || 0).toFixed(1)}%`;
      const speedText = t.status === "downloading" ? fmtSpeed(t.speedBps) : "";
      const etaText = t.status === "downloading" ? fmtEta(t.downloadedBytes, t.totalBytes, t.speedBps) : "";

      return `
        <div class="task-row" data-task-id="${esc(t.id)}">
          ${thumb ? `<img class="list-thumb" src="${esc(thumb)}" alt="" width="46" height="60" loading="lazy">` : `<div class="list-thumb"></div>`}
          <div class="list-info">
            <div class="list-title" title="${esc(t.filename || t.title)}">${esc(t.filename || t.title)}</div>
            <div class="list-meta">
              ${platformBadgeHtml(t.platform)}
              <span class="badge ${statusCls}">${esc(statusText)}</span>
              ${t.isLossless ? `<span class="badge badge-lossless">原画</span>` : ""}
              ${t.resolution ? `<span>${esc(t.resolution)}</span>` : ""}
              ${t.codec ? `<span>${esc(t.codec)}</span>` : ""}
              <span>${fmtBytes(t.downloadedBytes)}${t.totalBytes ? ` / ${fmtBytes(t.totalBytes)}` : ""}</span>
              ${speedText ? `<span>${speedText}</span>` : ""}
              ${etaText ? `<span>${etaText}</span>` : ""}
            </div>
            <div class="task-progress-wrap">
              <progress class="dl-progress ${progCls}" max="100" ${isIndet ? "" : `value="${t.status === "completed" ? 100 : t.progress}"`} aria-label="${esc(t.title)} 下载进度"></progress>
              <span class="task-pct">${pctText}</span>
            </div>
            ${t.error ? `<div class="task-error">${esc(t.error)}</div>` : ""}
            ${
              t.sha256
                ? `<details class="hash-details"><summary>SHA-256 校验值</summary><code>${esc(t.sha256)}</code></details>`
                : ""
            }
          </div>
          <div class="task-actions">
            ${
              t.status === "downloading" || t.status === "queued"
                ? `<button type="button" class="icon-btn" data-act="pause" title="暂停" aria-label="暂停">${icons.pause}</button>`
                : ""
            }
            ${
              t.status === "paused" || t.status === "failed" || t.status === "cancelled"
                ? `<button type="button" class="icon-btn" data-act="resume" title="继续/重试" aria-label="继续">${icons.resume}</button>`
                : ""
            }
            ${
              t.status === "completed" && t.fileExists
                ? `
                  <button type="button" class="icon-btn" data-act="folder" title="在文件夹中显示" aria-label="在文件夹中显示">${icons.folder}</button>
                  <a class="icon-btn" href="${esc(taskFileUrl(t.id))}" download="${esc(t.filename)}" title="通过浏览器另存" aria-label="通过浏览器另存">${icons.saveFile}</a>
                `
                : ""
            }
            <button type="button" class="icon-btn" data-act="delete" title="移除任务" aria-label="移除任务">${icons.trash}</button>
          </div>
        </div>
      `;
    })
    .join("")}</div>`;

  for (const row of $$(".task-row", host)) {
    const id = row.dataset.taskId;
    for (const btn of $$("[data-act]", row)) {
      btn.addEventListener("click", async () => {
        const act = btn.dataset.act;
        try {
          if (act === "pause") await api.pauseTask(id);
          else if (act === "resume") await api.resumeTask(id);
          else if (act === "folder") await api.openTaskFolder(id);
          else if (act === "delete") await api.deleteTask(id, false);
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    }
  }
}

/* ================= History ================= */
async function loadHistory(query = "") {
  const host = $("#history-content");
  try {
    const rows = await api.listHistory(query);
    state.history = rows;
    if (!rows.length) {
      host.innerHTML = `
        <div class="empty-state">
          ${icons.clock}
          <div class="empty-title">${query ? "未找到匹配记录" : "暂无解析历史"}</div>
          <div class="empty-desc">${query ? "换个关键词试试。" : "每次解析都会本地归档，方便随时重开选择其他画质。"}</div>
        </div>
      `;
      return;
    }
    host.innerHTML = `<div class="task-list">${rows
      .map((r) => {
        const thumb = r.coverUrl ? proxyMediaUrl(r.coverUrl) : "";
        return `
          <div class="list-row" data-hist-id="${esc(r.awemeId)}">
            ${thumb ? `<img class="list-thumb" src="${esc(thumb)}" alt="" width="46" height="60" loading="lazy">` : `<div class="list-thumb"></div>`}
            <div class="list-info">
              <div class="list-title">${esc(r.title)}</div>
              <div class="list-meta">
                ${platformBadgeHtml(r.platform)}
                <span>${esc(r.author)}</span>
                <span>·</span>
                <span>${esc(r.mediaType === "images" ? "图集" : r.bestQuality || "视频")}</span>
                ${r.bestResolution ? `<span>· ${esc(r.bestResolution)}</span>` : ""}
                ${r.bestSize ? `<span>· ${fmtBytes(r.bestSize)}</span>` : ""}
                <span>· ${fmtTime(r.parsedAt)}</span>
              </div>
            </div>
            <div class="task-actions">
              <button type="button" class="btn btn-sm" data-hist-open="${esc(r.awemeId)}">打开</button>
              <button type="button" class="icon-btn" data-hist-del="${esc(r.awemeId)}" title="删除" aria-label="删除">${icons.trash}</button>
            </div>
          </div>
        `;
      })
      .join("")}</div>`;

    for (const btn of $$("[data-hist-open]", host)) {
      btn.addEventListener("click", async () => {
        try {
          const item = await api.getHistoryItem(btn.dataset.histOpen);
          presentParsedItem(item);
          switchView("parse");
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    }
    for (const btn of $$("[data-hist-del]", host)) {
      btn.addEventListener("click", async () => {
        try {
          await api.deleteHistory(btn.dataset.histDel);
          loadHistory($("#history-search").value);
          loadRecentStrip();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    }
  } catch (err) {
    host.innerHTML = `<div class="inline-alert">${icons.alert}<span>${esc(err.message)}</span></div>`;
  }
}

/* ================= Settings Dialog ================= */
async function openSettings() {
  const dialog = $("#settings-dialog");
  $("#set-api-base").value = getApiBase();
  try {
    const s = await api.getSettings();
    state.settings = s;
    $("#set-download-dir").value = s.downloadDir || "";
    $("#set-template").value = s.filenameTemplate || "{author}_{title}_{id}_{quality}";
    $("#set-concurrent").value = s.maxConcurrent ?? 3;
    $("#set-prefer-lossless").checked = s.preferLossless !== false;
    $("#set-verify-sha").checked = Boolean(s.verifySha256);
    $("#set-ytdlp").checked = s.useYtDlpFallback !== false;
    $("#set-proxy").value = s.proxyUrl || "";
    $("#set-cookie").value = "";
    const badge = $("#cookie-badge");
    badge.textContent = s.hasCookie ? "已配置" : "未配置";
    badge.className = s.hasCookie ? "badge badge-lossless" : "badge badge-neutral";
    $("#btn-clear-cookie").hidden = !s.hasCookie;

    $("#set-bili-cookie").value = "";
    const bBadge = $("#bili-cookie-badge");
    bBadge.textContent = s.hasBilibiliCookie ? "已配置" : "未配置";
    bBadge.className = s.hasBilibiliCookie ? "badge badge-lossless" : "badge badge-neutral";
    $("#btn-clear-bili-cookie").hidden = !s.hasBilibiliCookie;

    $("#set-xhs-cookie").value = "";
    const xBadge = $("#xhs-cookie-badge");
    xBadge.textContent = s.hasXhsCookie ? "已配置" : "未配置";
    xBadge.className = s.hasXhsCookie ? "badge badge-lossless" : "badge badge-neutral";
    $("#btn-clear-xhs-cookie").hidden = !s.hasXhsCookie;
  } catch (err) {
    showToast(`读取设置失败：${err.message}`, "error");
  }
  dialog.showModal();
}

function initSettings() {
  const dialog = $("#settings-dialog");
  $("#btn-settings").addEventListener("click", openSettings);
  $("#btn-settings-close").addEventListener("click", () => dialog.close());
  $("#btn-settings-cancel").addEventListener("click", () => dialog.close());

  $("#btn-clear-cookie").addEventListener("click", async () => {
    try {
      const updated = await api.saveSettings({ clearCookie: true });
      state.settings = updated;
      $("#cookie-badge").textContent = "未配置";
      $("#cookie-badge").className = "badge badge-neutral";
      $("#btn-clear-cookie").hidden = true;
      refreshHealth();
      showToast("已清除抖音 Cookie", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("#btn-clear-bili-cookie").addEventListener("click", async () => {
    try {
      const updated = await api.saveSettings({ clearBilibiliCookie: true });
      state.settings = updated;
      $("#bili-cookie-badge").textContent = "未配置";
      $("#bili-cookie-badge").className = "badge badge-neutral";
      $("#btn-clear-bili-cookie").hidden = true;
      refreshHealth();
      showToast("已清除 B 站 Cookie", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("#btn-clear-xhs-cookie").addEventListener("click", async () => {
    try {
      const updated = await api.saveSettings({ clearXhsCookie: true });
      state.settings = updated;
      $("#xhs-cookie-badge").textContent = "未配置";
      $("#xhs-cookie-badge").className = "badge badge-neutral";
      $("#btn-clear-xhs-cookie").hidden = true;
      refreshHealth();
      showToast("已清除小红书 Cookie", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("#settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const saveBtn = $("#btn-settings-save");
    saveBtn.disabled = true;
    const prevBase = getApiBase();
    const nextBase = $("#set-api-base").value.trim().replace(/\/+$/, "");
    setApiBase(nextBase);

    const patch = {
      downloadDir: $("#set-download-dir").value.trim(),
      filenameTemplate: $("#set-template").value.trim(),
      maxConcurrent: Number($("#set-concurrent").value || 3),
      preferLossless: $("#set-prefer-lossless").checked,
      verifySha256: $("#set-verify-sha").checked,
      useYtDlpFallback: $("#set-ytdlp").checked,
      proxyUrl: $("#set-proxy").value.trim(),
    };
    const newCookie = $("#set-cookie").value.trim();
    if (newCookie) patch.douyinCookie = newCookie;
    const newBiliCookie = $("#set-bili-cookie").value.trim();
    if (newBiliCookie) patch.bilibiliCookie = newBiliCookie;
    const newXhsCookie = $("#set-xhs-cookie").value.trim();
    if (newXhsCookie) patch.xiaohongshuCookie = newXhsCookie;

    try {
      state.settings = await api.saveSettings(patch);
      dialog.close();
      showToast("设置已保存", "success");
      await refreshHealth();
      if (prevBase !== nextBase) connectEvents();
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      saveBtn.disabled = false;
    }
  });
}

/* ================= Bootstrap ================= */
function init() {
  initTheme();
  initDialogFallbacks();
  initSettings();

  // Top nav tabs
  for (const tab of $$(".nav-tab")) {
    tab.addEventListener("click", () => switchView(tab.dataset.view));
  }
  $("#brand-home").addEventListener("click", () => {
    state.currentItem = null;
    state.batchResults = [];
    $("#result-container").hidden = true;
    $("#batch-container").hidden = true;
    setParseError("");
    switchView("parse");
    updateHeroCompact();
    loadRecentStrip();
  });
  $("#btn-open-dir").addEventListener("click", async () => {
    try {
      await api.openDownloadDir();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  $("#btn-queue-open-dir").addEventListener("click", async () => {
    try {
      await api.openDownloadDir();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Parse input controls
  const urlInput = $("#url-input");
  const clearBtn = $("#btn-clear-input");
  urlInput.addEventListener("input", () => {
    clearBtn.hidden = !urlInput.value;
    updateDetectedChip(urlInput.value);
    setParseError("");
  });
  clearBtn.addEventListener("click", () => {
    urlInput.value = "";
    clearBtn.hidden = true;
    updateDetectedChip("");
    state.currentItem = null;
    $("#result-container").hidden = true;
    setParseError("");
    updateHeroCompact();
    loadRecentStrip();
    urlInput.focus();
  });

  $("#btn-paste").addEventListener("click", async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (text) {
        urlInput.value = text.trim();
        clearBtn.hidden = false;
        updateDetectedChip(urlInput.value);
        setParseError("");
        if (extractLocalUrlHint(text)) {
          runSingleParse(text.trim());
        }
      }
    } catch {
      showToast("无法读取剪贴板，请直接按 Ctrl+V 粘贴", "info");
      urlInput.focus();
    }
  });

  $("#btn-toggle-batch").addEventListener("click", () => toggleBatchMode());
  $("#btn-batch-clear").addEventListener("click", () => {
    $("#batch-input").value = "";
    state.batchResults = [];
    renderBatchResults();
    updateHeroCompact();
  });
  $("#parse-form").addEventListener("submit", handleParseSubmit);

  // Queue filters & clear
  for (const pill of $$(".pill-btn")) {
    pill.addEventListener("click", () => {
      state.taskFilter = pill.dataset.filter;
      for (const p of $$(".pill-btn")) p.classList.toggle("active", p === pill);
      renderQueue();
    });
  }
  $("#btn-queue-clear").addEventListener("click", async () => {
    try {
      const res = await api.clearTasks();
      showToast(`已清理 ${res.removed} 条已完成/异常记录`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // History search & clear
  let searchTimer = null;
  $("#history-search").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadHistory(e.target.value), 200);
  });
  $("#btn-history-clear").addEventListener("click", async () => {
    const ok = await askConfirm("清空历史记录", "将移除全部本地解析历史记录，已下载的视频文件不会被删除。", "清空历史");
    if (!ok) return;
    try {
      await api.clearHistory();
      loadHistory("");
      loadRecentStrip();
      showToast("已清空历史记录", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Lightbox click-to-close
  $("#lightbox-dialog")?.addEventListener("click", () => $("#lightbox-dialog").close());

  // Connect backend
  refreshHealth().then(async (ok) => {
    if (ok) {
      try {
        state.settings = await api.getSettings();
      } catch {}
      connectEvents();
      loadRecentStrip();
    }
  });
}

init();
