const API = "http://127.0.0.1:38942";
const api = typeof browser !== "undefined" ? browser : chrome;
let current = null;
let pending = [];

async function loadQueue() {
  const stored = await api.storage.local.get("pending_events");
  pending = Array.isArray(stored.pending_events) ? stored.pending_events : [];
}

async function saveQueue() {
  await api.storage.local.set({ pending_events: pending.slice(-100) });
}

function hostFromUrl(value) {
  try {
    const parsed = new URL(value);
    return parsed.protocol === "http:" || parsed.protocol === "https:"
      ? parsed.hostname.toLowerCase()
      : "";
  } catch {
    return "";
  }
}

async function getConfig() {
  const response = await fetch(`${API}/api/config`, { cache: "no-store" });
  if (!response.ok) throw new Error(`Tracker returned HTTP ${response.status}`);
  return response.json();
}

function matchesHost(host, ruleHost) {
  return host === ruleHost || host.endsWith(`.${ruleHost}`);
}

async function enforceBlock(tab) {
  const host = hostFromUrl(tab.url);
  if (!host) return false;
  const config = await getConfig();
  const now = Date.now() / 1000;
  const rule = (config.site_blocks || []).find(
    (item) => Number(item.blocked_until) > now && matchesHost(host, item.host)
  );
  if (!rule) return false;
  await api.tabs.update(tab.id, {
    url: `about:blank#kali-usage-tracker-blocked-${encodeURIComponent(host)}`
  });
  return true;
}

async function sendEvent(event) {
  const response = await fetch(`${API}/api/events`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(event)
  });
  if (!response.ok) throw new Error(`Tracker returned HTTP ${response.status}`);
}

async function flushQueue() {
  while (pending.length) {
    try {
      await sendEvent(pending[0]);
      pending.shift();
      await saveQueue();
    } catch {
      return;
    }
  }
}

async function finalize(reason) {
  if (!current) return;
  const session = current;
  current = null;
  const duration = Math.round((Date.now() - session.startedAt) / 1000);
  if (duration < 2) return;
  const event = {
    type: "website",
    host: session.host,
    started_at: new Date(session.startedAt).toISOString(),
    duration_seconds: duration,
    reason
  };
  try {
    await sendEvent(event);
    await flushQueue();
  } catch {
    pending.push(event);
    pending = pending.slice(-100);
    await saveQueue();
  }
}

async function trackTab(tab, reason) {
  const host = hostFromUrl(tab && tab.url);
  if (current && current.host === host && current.tabId === tab.id) return;
  await finalize(reason);
  if (!host) return;
  if (await enforceBlock(tab)) return;
  current = { host, tabId: tab.id, startedAt: Date.now() };
}

async function refreshActive() {
  const tabs = await api.tabs.query({ active: true, lastFocusedWindow: true });
  const tab = tabs[0];
  if (tab) await trackTab(tab, "tab-changed");
  else await finalize("no-active-tab");
}

async function checkPolicy() {
  if (!current) {
    await refreshActive();
    return;
  }
  const tab = await api.tabs.get(current.tabId);
  const blocked = await enforceBlock(tab);
  if (blocked) await finalize("site-blocked");
}

api.tabs.onActivated.addListener(async ({ tabId }) => {
  try {
    await trackTab(await api.tabs.get(tabId), "tab-switched");
  } catch {}
});

api.tabs.onUpdated.addListener(async (tabId, changes, tab) => {
  if (tabId !== (current && current.tabId)) {
    if (tab.active && changes.url) {
      try { await trackTab(tab, "navigation"); } catch {}
    }
    return;
  }
  if (changes.url || changes.status === "complete") {
    try { await trackTab(tab, "navigation"); } catch {}
  }
});

api.tabs.onRemoved.addListener(async (tabId) => {
  if (current && current.tabId === tabId) {
    await finalize("tab-closed");
    try { await refreshActive(); } catch {}
  }
});

api.windows.onFocusChanged.addListener(async (windowId) => {
  if (windowId === api.windows.WINDOW_ID_NONE) {
    await finalize("browser-blurred");
    return;
  }
  try { await refreshActive(); } catch {}
});

api.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name !== "tracker-heartbeat") return;
  try {
    await flushQueue();
    await checkPolicy();
  } catch {}
});

api.runtime.onInstalled.addListener(() => {
  api.alarms.create("tracker-heartbeat", { periodInMinutes: 0.25 });
  loadQueue().then(refreshActive).catch(() => {});
});

api.runtime.onStartup.addListener(() => {
  api.alarms.create("tracker-heartbeat", { periodInMinutes: 0.25 });
  loadQueue().then(flushQueue).then(refreshActive).catch(() => {});
});
