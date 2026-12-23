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

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function platformBadgeHtml(platform) {
  if (platform === "instagram") return `<span class="badge badge-ig">Instagram</span>`;
  if (platform === "xiaohongshu") return `<span class="badge badge-xhs">小红书</span>`;
  if (platform === "bilibili") return `<span class="badge badge-bili">B 站</span>`;
  return `<span class="badge badge-douyin">抖音</span>`;
}

function pickBestStream(item) {
  if (!item || item.mediaType !== "video") return null;
  const streams = Array.isArray(item.streams) ? item.streams : [];
  if (!streams.length) return null;
  return streams.find((s) => s.isLossless) || streams[0];
}

function summarizeInputLinks(rawText) {
  const text = String(rawText || "").trim();
  if (!text) return { total: 0, counts: {} };

  const seen = new Set();
  const counts = { douyin: 0, bilibili: 0, xiaohongshu: 0, instagram: 0 };
  const add = (plat, token) => {
    const cleaned = token.replace(/[).,;!?'\"~]+$/, "");
    if (!cleaned || seen.has(cleaned)) return;
    seen.add(cleaned);
    counts[plat] += 1;
  };

  const igRe = /https?:\/\/(?:[a-zA-Z0-9-]+\.)*(?:instagram\.com|instagr\.am)\/[^\s"'<>\]\[()，。！？；：、（）【】《》~]+/gi;
  const xhsRe = /https?:\/\/(?:[a-zA-Z0-9-]+\.)*(?:xiaohongshu\.com|xhslink\.com)\/[^\s"'<>\]\[()，。！？；：、（）【】《》~]+/gi;
  const biliUrlRe = /https?:\/\/(?:[a-zA-Z0-9-]+\.)*(?:bilibili\.com|b23\.tv)\/[^\s"'<>\]\[()，。！？；：、（）【】《》]+/gi;
  const bvRe = /\b(BV1[0-9A-Za-z]{9})\b/g;
  const avRe = /\bav(\d{4,15})\b/gi;
  const dyUrlRe = /https?:\/\/(?:[a-zA-Z0-9-]+\.)*(?:douyin\.com|iesdouyin\.com)\/[^\s"'<>\]\[()，。！？；：、（）【】《》]+/gi;
  const dyIdRe = /^\s*(7\d{18}|\d{18,20})\s*$/;

  for (const line of text.split(/\r?\n/)) {
    const s = line.trim();
    if (!s) continue;
    for (const m of s.matchAll(igRe)) add("instagram", m[0]);
    for (const m of s.matchAll(xhsRe)) add("xiaohongshu", m[0]);
    const biliMatches = Array.from(s.matchAll(biliUrlRe));
    if (biliMatches.length) {
      for (const m of biliMatches) add("bilibili", m[0]);
    } else {
      for (const m of s.matchAll(bvRe)) add("bilibili", m[1]);
      for (const m of s.matchAll(avRe)) add("bilibili", `av${m[1]}`);
    }
    const dyMatches = Array.from(s.matchAll(dyUrlRe));
    if (dyMatches.length) {
      for (const m of dyMatches) add("douyin", m[0]);
    } else if (dyIdRe.test(s)) {
      add("douyin", s);
    }
  }

  const total = counts.douyin + counts.bilibili + counts.xiaohongshu + counts.instagram;
  return { total, counts };
}

function updateInputDetection() {
  const input = $("#batch-input");
  const summaryEl = $("#batch-detect-summary");
  const clearBtn = $("#btn-batch-clear");
  const raw = input.value;
  clearBtn.hidden = !raw;

  if (!raw.trim()) {
    summaryEl.textContent = "抖音 · B 站 · 小红书 · INS";
    summaryEl.classList.remove("has-links");
    return;
  }

  const { total, counts } = summarizeInputLinks(raw);
  if (!total) {
    summaryEl.textContent = "未识别到支持平台的链接";
    summaryEl.classList.remove("has-links");
    return;
  }

  const parts = [];
  if (counts.douyin) parts.push(`抖音 ${counts.douyin}`);
  if (counts.bilibili) parts.push(`B 站 ${counts.bilibili}`);
  if (counts.xiaohongshu) parts.push(`小红书 ${counts.xiaohongshu}`);
  if (counts.instagram) parts.push(`INS ${counts.instagram}`);
  summaryEl.textContent = `已识别 ${total} 条 · ${parts.join(" · ")}`;
  summaryEl.classList.add("has-links");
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
  view: "download",
  parsing: false,
  parseRunId: 0,
  parseCancelled: false,
  lastModeAutoDownload: true,
  lastParsedRawInput: "",
  parsedItems: [], // { key, input, platform, status: 'pending'|'parsing'|'parsed'|'failed', item, error, enqueued, taskCount }
  recentHistory: [],
  tasks: [],
  taskFilter: "all",
  history: [],
  historyPlatform: "all",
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

/* ================= Navigation (Download | History) ================= */
function switchView(view) {
  state.view = view;
  const tabs = $$(".nav-tab");
  for (const tab of tabs) {
    const active = tab.dataset.view === view;
    tab.setAttribute("aria-selected", active ? "true" : "false");
    tab.tabIndex = active ? 0 : -1;
  }
  for (const v of ["download", "history"]) {
    const panel = $(`#view-${v}`);
    if (panel) panel.hidden = v !== view;
  }
  if (view === "download") {
    renderQueue();
    renderParsedList();
  } else if (view === "history") {
    loadHistory($("#history-search").value);
  }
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
    const engineCount = [
      data.engines?.iesdouyinSsr,
      data.engines?.bilibiliApi,
      data.engines?.xiaohongshuSsr,
      data.engines?.instagramSsr,
    ].filter(Boolean).length;
    label.textContent = data.engines?.ffmpeg ? `${engineCount} 平台就绪 · 无损合流` : `${engineCount} 平台就绪`;
    const cookies = [];
    if (data.engines?.cookieConfigured) cookies.push("抖音");
    if (data.engines?.bilibiliCookieConfigured) cookies.push("B站");
    if (data.engines?.xiaohongshuCookieConfigured) cookies.push("小红书");
    if (data.engines?.instagramCookieConfigured) cookies.push("INS");
    cookieWrap.hidden = cookies.length === 0;
    if (cookieText && cookies.length) {
      cookieText.textContent = `${cookies.join("/")} Cookie`;
    }
    return true;
  } catch {
    dot.className = "status-dot offline";
    label.textContent = "服务离线";
    cookieWrap.hidden = true;
    return false;
  }
}

function connectEvents() {
  if (state.sseCleanup) state.sseCleanup();
  state.sseCleanup = api.subscribeEvents({
    onSnapshot(tasks) {
      state.tasks = Array.isArray(tasks) ? tasks : [];
      syncQueueUI();
    },
    onTask(task) {
      const idx = state.tasks.findIndex((t) => t.id === task.id);
      const prevStatus = idx >= 0 ? state.tasks[idx].status : null;
      if (idx >= 0) {
        state.tasks[idx] = task;
      } else {
        state.tasks.unshift(task);
      }
      syncQueueUI();
      if (prevStatus && prevStatus !== "completed" && task.status === "completed") {
        showToast(`下载完成：${task.filename}`, "success", 3200);
      } else if (prevStatus && prevStatus !== "failed" && task.status === "failed") {
        showToast(`下载失败：${task.error || task.filename}`, "error", 4800);
      }
    },
    onTaskDeleted({ id }) {
      state.tasks = state.tasks.filter((t) => t.id !== id);
      syncQueueUI();
    },
    onTasksCleared() {
      state.tasks = state.tasks.filter((t) => ["queued", "downloading", "muxing", "paused"].includes(t.status));
      syncQueueUI();
    },
  });
}

function syncQueueUI() {
  updateQueueBadge();
  updateQueueDock();
  if (state.view === "download") renderQueue();
}

function updateQueueBadge() {
  const activeCount = state.tasks.filter(
    (t) => t.status === "downloading" || t.status === "queued" || t.status === "muxing"
  ).length;
  const badge = $("#queue-badge");
  if (!badge) return;
  badge.hidden = activeCount === 0;
  badge.textContent = String(activeCount);
}

/* ================= Highest-Quality Download Enqueue ================= */
async function enqueueHighestQuality(item) {
  if (!item) return [];
  if (item.mediaType === "images") {
    return api.createDownloads({
      awemeId: item.awemeId,
      item,
      downloadImages: true,
      imageFormat: "raw",
    });
  }
  const best = pickBestStream(item);
  return api.createDownloads({
    awemeId: item.awemeId,
    item,
    streamId: best?.id || "",
  });
}

function formatBestQualitySpec(item) {
  if (!item) return "";
  if (item.mediaType === "images") {
    const imgs = item.images || [];
    const hasVideo = imgs.some((i) => i.isVideo);
    return hasVideo ? `${imgs.length} 项原图/视频` : `${imgs.length} 张无水印原图`;
  }
  const best = pickBestStream(item) || item.bestQuality;
  if (!best) return "最高画质";
  const parts = [];
  if (best.resolution) parts.push(best.resolution);
  if (best.fps && Number(best.fps) > 0) {
    const fps = Number(best.fps);
    parts.push(`${fps % 1 === 0 ? fps : fps.toFixed(1)}fps`);
  }
  if (best.sizeBytes) parts.push(fmtBytes(best.sizeBytes));
  return parts.length ? parts.join(" · ") : best.label || "最高画质";
}

/* ================= Batch Parse & Auto-Download Engine ================= */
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

function setBatchBusyUI(busy, { autoDownload = true, done = 0, total = 0 } = {}) {
  const dlBtn = $("#btn-parse-download");
  const onlyBtn = $("#btn-parse-only");
  const stopBtn = $("#btn-parse-stop");
  const progWrap = $("#parse-progress-wrap");
  const progFill = $("#parse-progress-fill");

  dlBtn.disabled = busy;
  onlyBtn.disabled = busy;
  stopBtn.hidden = !busy;

  if (busy) {
    progWrap.hidden = false;
    const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 12;
    progFill.style.inlineSize = `${Math.max(8, pct)}%`;
    if (autoDownload) {
      dlBtn.innerHTML = `${icons.loader}<span>${total ? `解析并下载 ${done}/${total}` : "正在提取链接…"}</span>`;
      onlyBtn.textContent = "仅解析";
    } else {
      onlyBtn.innerHTML = `${icons.loader}<span>${total ? `解析中 ${done}/${total}` : "正在提取…"}</span>`;
      dlBtn.innerHTML = `${icons.download}<span>一键解析并下载</span>`;
    }
  } else {
    progWrap.hidden = true;
    progFill.style.inlineSize = "0%";
    dlBtn.innerHTML = `${icons.download}<span>一键解析并下载</span>`;
    onlyBtn.textContent = "仅解析";
  }
}

async function runBatchWorkflow({ autoDownload }) {
  if (state.parsing) return;
  setParseError("");

  const inputEl = $("#batch-input");
  const raw = inputEl.value.trim();
  if (!raw) {
    setParseError("请先粘贴一条或多条抖音、B 站、小红书或 Instagram 链接");
    inputEl.focus();
    return;
  }

  state.lastModeAutoDownload = autoDownload;

  // Smart reuse: if user already ran "仅解析" on this exact text and now clicks "一键解析并下载",
  // immediately enqueue all unqueued parsed items without wasteful duplicate parsing.
  if (
    autoDownload &&
    state.lastParsedRawInput === raw &&
    state.parsedItems.length > 0 &&
    state.parsedItems.some((e) => e.status === "parsed" && !e.enqueued) &&
    state.parsedItems.every((e) => e.status === "parsed" || e.status === "failed")
  ) {
    await enqueueAllParsedItems();
    return;
  }

  state.parsing = true;
  state.parseCancelled = false;
  const runId = ++state.parseRunId;
  setBatchBusyUI(true, { autoDownload, done: 0, total: 0 });

  let extracted;
  try {
    extracted = await api.extractLinks(raw);
  } catch (err) {
    setParseError(err.message || "提取链接失败，请检查后端连接");
    state.parsing = false;
    setBatchBusyUI(false);
    return;
  }

  const targets = Array.isArray(extracted?.items) ? extracted.items : [];
  if (!targets.length) {
    setParseError("未在输入内容中识别到有效的抖音、B 站、小红书或 Instagram 链接 / 口令 / BV 号");
    state.parsing = false;
    setBatchBusyUI(false);
    inputEl.focus();
    return;
  }

  if (extracted.truncated) {
    showToast(`检测到 ${extracted.total} 条链接，本次已自动截取前 ${extracted.limit} 条`, "info", 4200);
  }

  state.lastParsedRawInput = raw;
  state.parsedItems = targets.map((t, idx) => ({
    key: `${runId}-${idx}`,
    input: t.url,
    platform: t.platform,
    status: "pending",
    item: null,
    error: "",
    enqueued: false,
    taskCount: 0,
  }));
  renderParsedList();

  let okCount = 0;
  let queuedTasks = 0;
  let processed = 0;

  for (let i = 0; i < state.parsedItems.length; i++) {
    if (state.parseCancelled || state.parseRunId !== runId) break;
    const entry = state.parsedItems[i];
    entry.status = "parsing";
    setBatchBusyUI(true, { autoDownload, done: processed, total: targets.length });
    renderParsedList();

    if (i > 0) await sleep(220);
    if (state.parseCancelled || state.parseRunId !== runId) {
      entry.status = "pending";
      break;
    }

    try {
      const item = await api.parse(entry.input);
      entry.item = item;
      entry.platform = item.platform || entry.platform;
      entry.status = "parsed";
      entry.error = "";
      okCount++;

      if (autoDownload) {
        try {
          const created = await enqueueHighestQuality(item);
          entry.enqueued = true;
          entry.taskCount = created.length;
          queuedTasks += created.length;
        } catch (dlErr) {
          entry.enqueued = false;
          showToast(`入队失败：${dlErr.message}`, "error", 3800);
        }
      }
    } catch (err) {
      entry.status = "failed";
      entry.error = err.message || "解析失败";
    }

    processed++;
    setBatchBusyUI(true, { autoDownload, done: processed, total: targets.length });
    renderParsedList();
  }

  state.parsing = false;
  setBatchBusyUI(false);
  renderParsedList();
  loadRecentHistory();

  if (state.parseCancelled) {
    showToast(`已停止剩余解析（已完成 ${processed} / ${targets.length}）`, "info");
  } else if (autoDownload) {
    if (queuedTasks > 0) {
      showToast(`已解析 ${okCount}/${targets.length} 条，加入 ${queuedTasks} 个最高画质下载任务`, "success", 3800);
    } else {
      showToast(`批量解析完成：成功 ${okCount} / ${targets.length}`, okCount > 0 ? "info" : "error");
    }
  } else {
    showToast(`仅解析完成：成功 ${okCount} / ${targets.length} 条`, okCount > 0 ? "success" : "error");
  }
}

async function enqueueSingleParsedEntry(entry) {
  if (!entry?.item) return;
  try {
    const created = await enqueueHighestQuality(entry.item);
    entry.enqueued = true;
    entry.taskCount = (entry.taskCount || 0) + created.length;
    renderParsedList();
    showToast(
      created.length > 1 ? `已加入 ${created.length} 个最高画质任务` : `已加入队列（最高画质）`,
      "success",
      2600
    );
  } catch (err) {
    showToast(err.message || "加入队列失败", "error");
  }
}

async function enqueueAllParsedItems() {
  const ready = state.parsedItems.filter((e) => e.status === "parsed" && !e.enqueued && e.item);
  if (!ready.length) {
    showToast("当前没有待下载的解析项", "info");
    return;
  }
  const btn = $("#btn-parsed-dl-all");
  if (btn) btn.disabled = true;
  let totalTasks = 0;
  for (const entry of ready) {
    try {
      const created = await enqueueHighestQuality(entry.item);
      entry.enqueued = true;
      entry.taskCount = created.length;
      totalTasks += created.length;
    } catch {}
  }
  renderParsedList();
  showToast(`已将 ${totalTasks} 个最高画质任务加入队列`, totalTasks > 0 ? "success" : "error");
  if (btn) btn.disabled = false;
}

async function retryParsedEntry(entry) {
  if (!entry || entry.status === "parsing") return;
  entry.status = "parsing";
  entry.error = "";
  renderParsedList();
  try {
    const item = await api.parse(entry.input);
    entry.item = item;
    entry.platform = item.platform || entry.platform;
    entry.status = "parsed";
    if (state.lastModeAutoDownload) {
      const created = await enqueueHighestQuality(item);
      entry.enqueued = true;
      entry.taskCount = created.length;
      showToast(`重试成功，已加入 ${created.length} 个最高画质任务`, "success");
    } else {
      showToast("重试解析成功", "success");
    }
    loadRecentHistory();
  } catch (err) {
    entry.status = "failed";
    entry.error = err.message || "解析失败";
    showToast(`重试失败：${entry.error}`, "error");
  }
  renderParsedList();
}

async function enqueueAllBiliPages(entry, triggerBtn) {
  const item = entry?.item;
  const pages = Array.isArray(item?.pages) ? item.pages : [];
  if (!item || pages.length <= 1) return;
  if (triggerBtn) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = "入队中…";
  }
  let added = 0;
  for (const p of pages) {
    try {
      const pItem = p.page === item.currentPage ? item : await api.parse(item.bvid || item.shareUrl, p.page);
      const created = await enqueueHighestQuality(pItem);
      added += created.length;
    } catch {}
  }
  entry.enqueued = true;
  entry.taskCount = Math.max(entry.taskCount || 0, added);
  renderParsedList();
  showToast(`已将 ${added} / ${pages.length} 个分 P 加入队列（最高画质）`, added > 0 ? "success" : "error");
}

/* ================= Bottom-Left: Parsed List Rendering ================= */
async function loadRecentHistory() {
  try {
    const rows = await api.listHistory("");
    state.recentHistory = Array.isArray(rows) ? rows.slice(0, 4) : [];
  } catch {
    state.recentHistory = [];
  }
  if (!state.parsedItems.length && state.view === "download") {
    renderParsedList();
  }
}

function renderParsedList() {
  const host = $("#parsed-content");
  const summary = $("#parsed-summary");
  const dlAllBtn = $("#btn-parsed-dl-all");
  const clearBtn = $("#btn-parsed-clear");

  const items = state.parsedItems;
  if (!items.length) {
    summary.textContent = "";
    dlAllBtn.hidden = true;
    clearBtn.hidden = true;

    const recent = state.recentHistory || [];
    if (recent.length) {
      host.innerHTML = `
        <div class="empty-banner">
          <span class="empty-banner-icon">${icons.layers}</span>
          <div class="empty-banner-text">
            <span class="empty-banner-title">准备就绪 · 批量解析清单</span>
            <span class="empty-banner-desc">上方粘贴链接默认一键解析最高画质直入队列，或点「仅解析」先查看结果。</span>
          </div>
        </div>
        <div class="recent-divider">
          <span>最近解析 · 快捷再下</span>
          <button type="button" class="link-btn" id="btn-parsed-open-history">全部历史 →</button>
        </div>
        ${recent
          .map((r) => {
            const thumb = r.coverUrl ? proxyMediaUrl(r.coverUrl) : "";
            return `
              <div class="parsed-row" data-recent-aweme="${esc(r.awemeId)}">
                <div class="parsed-thumb-wrap">
                  ${thumb ? `<img src="${esc(thumb)}" alt="" width="42" height="54" loading="lazy">` : icons.link}
                </div>
                <div class="list-info">
                  <div class="list-title" title="${esc(r.title)}">${esc(r.title)}</div>
                  <div class="list-meta">
                    ${platformBadgeHtml(r.platform)}
                    <span>${esc(r.author || "未知作者")}</span>
                    ${r.bestResolution ? `<span class="mono">${esc(r.bestResolution)}</span>` : ""}
                    ${r.bestSize ? `<span class="mono">${fmtBytes(r.bestSize)}</span>` : ""}
                  </div>
                </div>
                <div class="parsed-actions">
                  <button type="button" class="btn btn-xs" data-recent-dl="${esc(r.awemeId)}" title="以最高画质直接下载">
                    ${icons.download}<span>下载</span>
                  </button>
                </div>
              </div>
            `;
          })
          .join("")}
      `;
    } else {
      host.innerHTML = `
        <div class="empty-pane">
          <div class="empty-icon-wrap">${icons.layers}</div>
          <div class="empty-title">批量解析清单</div>
          <div class="empty-desc">在上方粘贴一条或多条链接，默认点击「一键解析并下载」自动提取最高画质直入右侧队列，也可点「仅解析」先查看结果。</div>
        </div>
      `;
    }

    $("#btn-parsed-open-history")?.addEventListener("click", () => switchView("history"));
    for (const btn of $$("[data-recent-dl]", host)) {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          const full = await api.getHistoryItem(btn.dataset.recentDl);
          const created = await enqueueHighestQuality(full);
          showToast(`已加入 ${created.length} 个最高画质下载任务`, "success");
        } catch (err) {
          showToast(err.message || "下载失败", "error");
        } finally {
          btn.disabled = false;
        }
      });
    }
    return;
  }

  const okCount = items.filter((e) => e.status === "parsed").length;
  const failCount = items.filter((e) => e.status === "failed").length;
  const unqueuedCount = items.filter((e) => e.status === "parsed" && !e.enqueued).length;

  summary.textContent = failCount
    ? `${okCount}/${items.length} 成功 · ${failCount} 失败`
    : `${okCount}/${items.length} 条`;
  dlAllBtn.hidden = unqueuedCount === 0;
  dlAllBtn.textContent = `全部下载 (${unqueuedCount})`;
  clearBtn.hidden = state.parsing;

  host.innerHTML = items
    .map((entry, idx) => {
      if (entry.status === "pending" || entry.status === "parsing") {
        const isParsing = entry.status === "parsing";
        return `
          <div class="parsed-row" data-parsed-idx="${idx}">
            <div class="parsed-thumb-wrap">
              ${isParsing ? icons.loader : icons.link}
            </div>
            <div class="list-info">
              <div class="list-title mono" style="font-size:12px;" title="${esc(entry.input)}">${esc(entry.input)}</div>
              <div class="list-meta">
                ${platformBadgeHtml(entry.platform)}
                <span>${isParsing ? "正在解析最高无损画质…" : "等待解析"}</span>
              </div>
            </div>
            <div class="parsed-actions">
              <span class="badge ${isParsing ? "badge-compat" : "badge-neutral"}">${isParsing ? "解析中" : "排队"}</span>
            </div>
          </div>
        `;
      }

      if (entry.status === "failed") {
        return `
          <div class="parsed-row" data-parsed-idx="${idx}">
            <div class="parsed-thumb-wrap" style="color:var(--danger);">${icons.alert}</div>
            <div class="list-info">
              <div class="list-title" style="color:var(--danger);" title="${esc(entry.input)}">${esc(entry.input)}</div>
              <div class="list-meta">
                ${platformBadgeHtml(entry.platform)}
                <span style="color:var(--danger);">${esc(entry.error || "解析失败")}</span>
              </div>
            </div>
            <div class="parsed-actions">
              <button type="button" class="btn btn-xs" data-parsed-retry="${idx}">${icons.refresh}<span>重试</span></button>
            </div>
          </div>
        `;
      }

      const it = entry.item;
      const thumb = it.coverUrl ? proxyMediaUrl(it.coverUrl) : "";
      const spec = formatBestQualitySpec(it);
      const isLossless = it.mediaType === "images" || Boolean(pickBestStream(it)?.isLossless);
      const hasMultiP = it.platform === "bilibili" && Array.isArray(it.pages) && it.pages.length > 1;

      return `
        <div class="parsed-row" data-parsed-idx="${idx}">
          <div class="parsed-thumb-wrap ${thumb ? "is-clickable" : ""}" data-parsed-preview="${idx}" title="${thumb ? "点击预览封面" : ""}">
            ${thumb ? `<img src="${esc(thumb)}" alt="" width="42" height="54" loading="lazy">` : icons.link}
          </div>
          <div class="list-info">
            <div class="list-title" title="${esc(it.title)}">${esc(it.title)}</div>
            <div class="list-meta">
              ${platformBadgeHtml(it.platform)}
              ${isLossless ? `<span class="badge badge-lossless">原画</span>` : ""}
              <span>${esc(it.author?.nickname || "未知作者")}</span>
              ${spec ? `<span class="mono">${esc(spec)}</span>` : ""}
            </div>
          </div>
          <div class="parsed-actions">
            ${
              hasMultiP
                ? `<button type="button" class="btn btn-xs" data-parsed-all-pages="${idx}" title="下载该视频全部分 P（最高画质）">全 ${it.pages.length}P</button>`
                : ""
            }
            ${
              entry.enqueued
                ? `
                  <span class="badge badge-lossless">${icons.check}<span>已入队</span></span>
                  <button type="button" class="icon-btn" data-parsed-dl="${idx}" title="再次加入队列" aria-label="再次加入队列">${icons.download}</button>
                `
                : `<button type="button" class="btn btn-primary btn-xs" data-parsed-dl="${idx}">${icons.download}<span>下载</span></button>`
            }
          </div>
        </div>
      `;
    })
    .join("");

  for (const btn of $$("[data-parsed-dl]", host)) {
    btn.addEventListener("click", () => {
      const entry = state.parsedItems[Number(btn.dataset.parsedDl)];
      enqueueSingleParsedEntry(entry);
    });
  }
  for (const btn of $$("[data-parsed-retry]", host)) {
    btn.addEventListener("click", () => {
      const entry = state.parsedItems[Number(btn.dataset.parsedRetry)];
      retryParsedEntry(entry);
    });
  }
  for (const btn of $$("[data-parsed-all-pages]", host)) {
    btn.addEventListener("click", () => {
      const entry = state.parsedItems[Number(btn.dataset.parsedAllPages)];
      enqueueAllBiliPages(entry, btn);
    });
  }
  for (const thumbEl of $$("[data-parsed-preview]", host)) {
    thumbEl.addEventListener("click", () => {
      const entry = state.parsedItems[Number(thumbEl.dataset.parsedPreview)];
      const cover = entry?.item?.coverUrl;
      if (cover) {
        $("#lightbox-img").src = proxyMediaUrl(cover);
        $("#lightbox-dialog").showModal();
      }
    });
  }
}

/* ================= Right Top: Queue Rendering & Bottom 4-Tile Dock ================= */
const STATUS_LABELS = {
  queued: ["排队中", "badge-neutral"],
  downloading: ["下载中", "badge-compat"],
  muxing: ["无损合流", "badge-compat"],
  paused: ["已暂停", "badge-warn"],
  completed: ["已完成", "badge-lossless"],
  failed: ["失败", "badge-danger"],
  cancelled: ["已取消", "badge-neutral"],
};

function updateQueueDock() {
  const activeCount = state.tasks.filter((t) => t.status === "downloading" || t.status === "queued").length;
  const muxingCount = state.tasks.filter((t) => t.status === "muxing").length;
  const resumableCount = state.tasks.filter((t) => t.status === "paused" || t.status === "failed").length;
  const clearableCount = state.tasks.filter(
    (t) => t.status === "completed" || t.status === "failed" || t.status === "cancelled"
  ).length;
  const completedCount = state.tasks.filter((t) => t.status === "completed").length;

  const pauseBtn = $("#btn-dock-pause");
  const resumeBtn = $("#btn-dock-resume");
  const clearBtn = $("#btn-dock-clear");

  if (pauseBtn) {
    pauseBtn.disabled = activeCount === 0;
    $("#dock-pause-sub").textContent = activeCount > 0 ? `${activeCount} 个活跃中` : "无活跃任务";
  }
  if (resumeBtn) {
    resumeBtn.disabled = resumableCount === 0;
    $("#dock-resume-sub").textContent = resumableCount > 0 ? `${resumableCount} 个可续传` : "无暂停任务";
  }
  if (clearBtn) {
    clearBtn.disabled = clearableCount === 0;
    $("#dock-clear-sub").textContent = `${clearableCount} 条可清理`;
  }

  // Queue header summary + live aggregate speed
  const summary = $("#queue-summary");
  if (summary) {
    const running = activeCount + muxingCount;
    if (!state.tasks.length) {
      summary.textContent = "";
    } else if (running > 0) {
      summary.textContent = `${running} 进行中 · ${completedCount} 完成`;
    } else {
      summary.textContent = `共 ${state.tasks.length} 条 · ${completedCount} 完成`;
    }
  }

  const totalSpeed = state.tasks
    .filter((t) => t.status === "downloading")
    .reduce((acc, t) => acc + Number(t.speedBps || 0), 0);
  const speedEl = $("#queue-speed");
  if (speedEl) {
    speedEl.hidden = totalSpeed <= 0;
    if (totalSpeed > 0) speedEl.textContent = `↓ ${fmtSpeed(totalSpeed)}`;
  }
}

function renderQueue() {
  const host = $("#queue-content");
  if (!host) return;

  let list = state.tasks;
  if (state.taskFilter === "active") {
    list = list.filter((t) => t.status === "queued" || t.status === "downloading" || t.status === "muxing");
  } else if (state.taskFilter === "completed") {
    list = list.filter((t) => t.status === "completed");
  } else if (state.taskFilter === "failed") {
    list = list.filter((t) => t.status === "failed" || t.status === "paused" || t.status === "cancelled");
  }

  if (!list.length) {
    const filterEmpty = state.tasks.length > 0 && state.taskFilter !== "all";
    host.innerHTML = `
      <div class="empty-pane">
        <div class="empty-icon-wrap">${icons.inbox}</div>
        <div class="empty-title">${filterEmpty ? "该筛选下暂无任务" : "下载队列空闲"}</div>
        <div class="empty-desc">${
          filterEmpty
            ? "切换筛选条件查看其他任务状态。"
            : "在左侧粘贴链接点击「一键解析并下载」，最高无损画质任务会实时流式进入此处。"
        }</div>
      </div>
    `;
    return;
  }

  host.innerHTML = list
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
          ${thumb ? `<img class="list-thumb" src="${esc(thumb)}" alt="" width="44" height="56" loading="lazy">` : `<div class="list-thumb"></div>`}
          <div class="list-info">
            <div class="list-title" title="${esc(t.filename || t.title)}">${esc(t.filename || t.title)}</div>
            <div class="list-meta">
              ${platformBadgeHtml(t.platform)}
              <span class="badge ${statusCls}">${esc(statusText)}</span>
              ${t.isLossless ? `<span class="badge badge-lossless">原画</span>` : ""}
              ${t.resolution ? `<span>${esc(t.resolution)}</span>` : ""}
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
    .join("");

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

/* ================= History View ================= */
async function loadHistory(query = "") {
  const host = $("#history-content");
  try {
    const rows = await api.listHistory(query);
    state.history = rows;
    renderHistory(query);
  } catch (err) {
    host.innerHTML = `<div class="inline-alert" style="margin:16px;">${icons.alert}<span>${esc(err.message)}</span></div>`;
  }
}

function renderHistory(query = "") {
  const host = $("#history-content");
  let rows = state.history || [];
  if (state.historyPlatform !== "all") {
    rows = rows.filter((r) => r.platform === state.historyPlatform);
  }

  if (!rows.length) {
    host.innerHTML = `
      <div class="empty-pane">
        <div class="empty-icon-wrap">${icons.clock}</div>
        <div class="empty-title">${query || state.historyPlatform !== "all" ? "未找到匹配记录" : "暂无解析历史"}</div>
        <div class="empty-desc">${
          query || state.historyPlatform !== "all"
            ? "试试切换平台筛选或更换搜索关键词。"
            : "每次解析都会本地归档，方便随时以最高无损画质重新下载。"
        }</div>
      </div>
    `;
    return;
  }

  host.innerHTML = rows
    .map((r) => {
      const thumb = r.coverUrl ? proxyMediaUrl(r.coverUrl) : "";
      return `
        <div class="list-row" data-hist-id="${esc(r.awemeId)}">
          ${thumb ? `<img class="list-thumb" src="${esc(thumb)}" alt="" width="44" height="56" loading="lazy">` : `<div class="list-thumb"></div>`}
          <div class="list-info">
            <div class="list-title" title="${esc(r.title)}">${esc(r.title)}</div>
              <div class="list-meta">
                ${platformBadgeHtml(r.platform)}
                ${r.bestIsLossless ? `<span class="badge badge-lossless">原画</span>` : ""}
                <span>${esc(r.author || "未知作者")}</span>
                <span>${esc(r.mediaType === "images" ? "无水印图集" : r.bestQuality || "视频")}</span>
                ${r.bestResolution ? `<span class="mono">${esc(r.bestResolution)}</span>` : ""}
                ${r.bestSize ? `<span class="mono">${fmtBytes(r.bestSize)}</span>` : ""}
                <span class="mono">${fmtTime(r.parsedAt)}</span>
              </div>
          </div>
          <div class="task-actions">
            <button type="button" class="btn btn-primary btn-xs" data-hist-dl="${esc(r.awemeId)}">
              ${icons.download}<span>下载最高画质</span>
            </button>
            ${
              r.shareUrl
                ? `<button type="button" class="icon-btn" data-hist-copy="${esc(r.shareUrl)}" title="复制作品链接" aria-label="复制作品链接">${icons.copy}</button>`
                : ""
            }
            <button type="button" class="icon-btn" data-hist-del="${esc(r.awemeId)}" title="删除" aria-label="删除">${icons.trash}</button>
          </div>
        </div>
      `;
    })
    .join("");

  for (const btn of $$("[data-hist-dl]", host)) {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        const item = await api.getHistoryItem(btn.dataset.histDl);
        const created = await enqueueHighestQuality(item);
        showToast(`已加入 ${created.length} 个最高画质下载任务`, "success");
      } catch (err) {
        showToast(err.message || "加入队列失败", "error");
      } finally {
        btn.disabled = false;
      }
    });
  }
  for (const btn of $$("[data-hist-copy]", host)) {
    btn.addEventListener("click", () => copyText(btn.dataset.histCopy, "已复制作品链接"));
  }
  for (const btn of $$("[data-hist-del]", host)) {
    btn.addEventListener("click", async () => {
      try {
        await api.deleteHistory(btn.dataset.histDel);
        loadHistory($("#history-search").value);
        loadRecentHistory();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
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
    $("#set-verify-sha").checked = Boolean(s.verifySha256);
    $("#set-ytdlp").checked = s.useYtDlpFallback !== false;
    $("#set-proxy").value = s.proxyUrl || "";

    const setCookieState = (inputId, badgeId, clearId, hasVal) => {
      $(inputId).value = "";
      const b = $(badgeId);
      b.textContent = hasVal ? "已配置" : "未配置";
      b.className = hasVal ? "badge badge-lossless" : "badge badge-neutral";
      $(clearId).hidden = !hasVal;
    };
    setCookieState("#set-cookie", "#cookie-badge", "#btn-clear-cookie", s.hasCookie);
    setCookieState("#set-bili-cookie", "#bili-cookie-badge", "#btn-clear-bili-cookie", s.hasBilibiliCookie);
    setCookieState("#set-xhs-cookie", "#xhs-cookie-badge", "#btn-clear-xhs-cookie", s.hasXhsCookie);
    setCookieState("#set-ig-cookie", "#ig-cookie-badge", "#btn-clear-ig-cookie", s.hasInstagramCookie);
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

  const bindClearCookie = (btnId, key, badgeId, label) => {
    $(btnId).addEventListener("click", async () => {
      try {
        state.settings = await api.saveSettings({ [key]: true });
        const b = $(badgeId);
        b.textContent = "未配置";
        b.className = "badge badge-neutral";
        $(btnId).hidden = true;
        refreshHealth();
        showToast(`已清除 ${label} Cookie`, "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  };

  bindClearCookie("#btn-clear-cookie", "clearCookie", "#cookie-badge", "抖音");
  bindClearCookie("#btn-clear-bili-cookie", "clearBilibiliCookie", "#bili-cookie-badge", "B 站");
  bindClearCookie("#btn-clear-xhs-cookie", "clearXhsCookie", "#xhs-cookie-badge", "小红书");
  bindClearCookie("#btn-clear-ig-cookie", "clearInstagramCookie", "#ig-cookie-badge", "Instagram");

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
      preferLossless: true,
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
    const newIgCookie = $("#set-ig-cookie").value.trim();
    if (newIgCookie) patch.instagramCookie = newIgCookie;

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

  // Top nav tabs with roving keyboard support
  const tabs = $$(".nav-tab");
  tabs.forEach((tab, idx) => {
    tab.tabIndex = tab.getAttribute("aria-selected") === "true" ? 0 : -1;
    tab.addEventListener("click", () => switchView(tab.dataset.view));
    tab.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        e.preventDefault();
        const nextIdx = (idx + (e.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
        tabs[nextIdx].focus();
        switchView(tabs[nextIdx].dataset.view);
      }
    });
  });

  $("#brand-home").addEventListener("click", () => {
    switchView("download");
    $("#batch-input").focus();
  });

  // Batch textarea & controls
  const batchInput = $("#batch-input");
  batchInput.addEventListener("input", () => {
    updateInputDetection();
    setParseError("");
  });

  // IME-safe Ctrl/Cmd+Enter shortcut for default 一键解析并下载
  batchInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      if (e.isComposing || e.keyCode === 229) return;
      $("#batch-form").requestSubmit();
    }
  });

  $("#btn-paste").addEventListener("click", async () => {
    try {
      const clip = (await navigator.clipboard.readText()).trim();
      if (!clip) {
        showToast("剪贴板为空", "info", 2000);
        return;
      }
      const existing = batchInput.value.trim();
      if (!existing) {
        batchInput.value = clip;
      } else if (existing.includes(clip)) {
        showToast("剪贴板中的链接已在输入框内", "info", 2200);
      } else {
        batchInput.value = `${existing}\n${clip}`;
        batchInput.scrollTop = batchInput.scrollHeight;
      }
      updateInputDetection();
      setParseError("");
      batchInput.focus();
    } catch {
      showToast("无法读取剪贴板，请直接按 Ctrl+V 粘贴", "info");
      batchInput.focus();
    }
  });

  $("#btn-batch-clear").addEventListener("click", () => {
    batchInput.value = "";
    state.lastParsedRawInput = "";
    updateInputDetection();
    setParseError("");
    batchInput.focus();
  });

  // Default submit: 一键解析并下载
  $("#batch-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runBatchWorkflow({ autoDownload: true });
  });

  // Secondary action: 仅解析
  $("#btn-parse-only").addEventListener("click", () => {
    runBatchWorkflow({ autoDownload: false });
  });

  // Stop running batch parse
  $("#btn-parse-stop").addEventListener("click", () => {
    state.parseCancelled = true;
  });

  // Parsed list header actions
  $("#btn-parsed-dl-all").addEventListener("click", enqueueAllParsedItems);
  $("#btn-parsed-clear").addEventListener("click", () => {
    state.parsedItems = [];
    state.lastParsedRawInput = "";
    renderParsedList();
  });

  // Queue filters
  for (const pill of $$(".queue-card .pill-btn")) {
    pill.addEventListener("click", () => {
      state.taskFilter = pill.dataset.filter;
      for (const p of $$(".queue-card .pill-btn")) p.classList.toggle("active", p === pill);
      renderQueue();
    });
  }

  // Right-bottom 4 Action Tiles
  $("#btn-dock-pause").addEventListener("click", async () => {
    try {
      const res = await api.pauseAllTasks();
      showToast(res.paused ? `已暂停 ${res.paused} 个下载任务` : "当前没有进行中的任务", "info");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("#btn-dock-resume").addEventListener("click", async () => {
    try {
      const res = await api.resumeAllTasks();
      showToast(res.resumed ? `已继续/重试 ${res.resumed} 个任务` : "当前没有可继续的任务", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("#btn-dock-clear").addEventListener("click", async () => {
    try {
      const res = await api.clearTasks();
      showToast(`已清理 ${res.removed} 条已完成/异常记录`, "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  $("#btn-dock-dir").addEventListener("click", async () => {
    try {
      await api.openDownloadDir();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // History search, platform filters & clear
  let searchTimer = null;
  $("#history-search").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadHistory(e.target.value), 180);
  });

  for (const pill of $$("[data-hist-platform]")) {
    pill.addEventListener("click", () => {
      state.historyPlatform = pill.dataset.histPlatform;
      for (const p of $$("[data-hist-platform]")) p.classList.toggle("active", p === pill);
      renderHistory($("#history-search").value);
    });
  }

  $("#btn-history-clear").addEventListener("click", async () => {
    const ok = await askConfirm("清空历史记录", "将移除全部本地解析历史记录，已下载的视频文件不会被删除。", "清空历史");
    if (!ok) return;
    try {
      await api.clearHistory();
      loadHistory("");
      loadRecentHistory();
      showToast("已清空历史记录", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Lightbox click-to-close
  $("#lightbox-dialog")?.addEventListener("click", () => $("#lightbox-dialog").close());

  // Initial render before SSE arrives
  updateInputDetection();
  renderParsedList();
  syncQueueUI();

  // Connect backend
  refreshHealth().then(async (ok) => {
    if (ok) {
      try {
        state.settings = await api.getSettings();
      } catch {}
      connectEvents();
      loadRecentHistory();
    }
  });
}

init();
