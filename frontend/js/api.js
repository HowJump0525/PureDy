const STORAGE_KEY = "puredy_api_base";

export function getApiBase() {
  const params = new URLSearchParams(window.location.search);
  const fromQuery = params.get("api");
  if (fromQuery) {
    return fromQuery.replace(/\/+$/, "");
  }
  const saved = (localStorage.getItem(STORAGE_KEY) || "").trim();
  return saved.replace(/\/+$/, "");
}

export function setApiBase(url) {
  const cleaned = (url || "").trim().replace(/\/+$/, "");
  if (cleaned) {
    localStorage.setItem(STORAGE_KEY, cleaned);
  } else {
    localStorage.removeItem(STORAGE_KEY);
  }
}

export function buildUrl(path) {
  const base = getApiBase();
  return `${base}${path}`;
}

export function proxyMediaUrl(rawUrl) {
  if (!rawUrl) return "";
  return buildUrl(`/api/v1/proxy/media?url=${encodeURIComponent(rawUrl)}`);
}

export function taskFileUrl(taskId) {
  return buildUrl(`/api/v1/tasks/${encodeURIComponent(taskId)}/file`);
}

async function request(path, options = {}) {
  const resp = await fetch(buildUrl(path), {
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });

  let payload = null;
  try {
    payload = await resp.json();
  } catch {
    throw new Error(`服务端响应异常 (HTTP ${resp.status})`);
  }

  if (!resp.ok || !payload?.ok) {
    const msg = payload?.error?.message || `请求失败 (HTTP ${resp.status})`;
    const err = new Error(msg);
    err.code = payload?.error?.code || "API_ERROR";
    err.status = resp.status;
    throw err;
  }
  return payload.data;
}

export const api = {
  health: () => request("/api/v1/health"),
  extractLinks: (input) => request("/api/v1/links/extract", { method: "POST", body: JSON.stringify({ input }) }),
  parse: (input, page = null) =>
    request("/api/v1/parse", {
      method: "POST",
      body: JSON.stringify(page ? { input, page } : { input }),
    }),
  parseBatch: (input) => request("/api/v1/parse/batch", { method: "POST", body: JSON.stringify({ input }) }),
  createDownloads: (payload) => request("/api/v1/downloads", { method: "POST", body: JSON.stringify(payload) }),
  listTasks: () => request("/api/v1/tasks"),
  pauseTask: (id) => request(`/api/v1/tasks/${encodeURIComponent(id)}/pause`, { method: "POST" }),
  resumeTask: (id) => request(`/api/v1/tasks/${encodeURIComponent(id)}/resume`, { method: "POST" }),
  pauseAllTasks: () => request("/api/v1/tasks/pause-all", { method: "POST" }),
  resumeAllTasks: () => request("/api/v1/tasks/resume-all", { method: "POST" }),
  cancelTask: (id) => request(`/api/v1/tasks/${encodeURIComponent(id)}/cancel`, { method: "POST" }),
  deleteTask: (id, deleteFile = false) =>
    request(`/api/v1/tasks/${encodeURIComponent(id)}?deleteFile=${deleteFile ? "true" : "false"}`, {
      method: "DELETE",
    }),
  clearTasks: () => request("/api/v1/tasks/clear", { method: "POST" }),
  openTaskFolder: (id) => request(`/api/v1/tasks/${encodeURIComponent(id)}/open-folder`, { method: "POST" }),
  openDownloadDir: () => request("/api/v1/system/open-download-dir", { method: "POST" }),
  listHistory: (q = "") => request(`/api/v1/history?q=${encodeURIComponent(q)}`),
  getHistoryItem: (awemeId) => request(`/api/v1/history/${encodeURIComponent(awemeId)}`),
  deleteHistory: (awemeId) => request(`/api/v1/history/${encodeURIComponent(awemeId)}`, { method: "DELETE" }),
  clearHistory: () => request("/api/v1/history", { method: "DELETE" }),
  getSettings: () => request("/api/v1/settings"),
  saveSettings: (patch) => request("/api/v1/settings", { method: "PUT", body: JSON.stringify(patch) }),

  subscribeEvents({ onSnapshot, onTask, onTaskDeleted, onTasksCleared, onState }) {
    let es = null;
    let closed = false;
    let retryTimer = null;

    function connect() {
      if (closed) return;
      try {
        es = new EventSource(buildUrl("/api/v1/events"));
      } catch {
        onState?.("offline");
        retryTimer = setTimeout(connect, 3000);
        return;
      }

      es.addEventListener("open", () => onState?.("online"));
      es.addEventListener("snapshot", (e) => {
        try {
          onSnapshot?.(JSON.parse(e.data));
        } catch {}
      });
      es.addEventListener("task", (e) => {
        try {
          onTask?.(JSON.parse(e.data));
        } catch {}
      });
      es.addEventListener("task_deleted", (e) => {
        try {
          onTaskDeleted?.(JSON.parse(e.data));
        } catch {}
      });
      es.addEventListener("tasks_cleared", () => onTasksCleared?.());
      es.addEventListener("error", () => {
        onState?.("offline");
        es.close();
        if (!closed) {
          retryTimer = setTimeout(connect, 3000);
        }
      });
    }

    connect();
    return () => {
      closed = true;
      if (retryTimer) clearTimeout(retryTimer);
      if (es) es.close();
    };
  },
};
