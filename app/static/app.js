const $ = (id) => document.getElementById(id);
const HC_API = "/api/engines/happy_capy";
const GDL_API = "/api/engines/gallery_dl";
const DY_API = "/api/engines/douyin";
const VS_API = "/api/engines/video_subs";
const POD_API = "/api/engines/podcast";
const WB_API = "/api/engines/weibo";
const TG_API = "/api/engines/telegram";
const GEN_API = "/api/engines/generic";

const state = {
  tab: "generic",
  settings: {},
  hc: {
    providers: [],
    curPid: "",
    curCatId: "__home__",
    curCatTitle: "推荐/最新",
    page: 1,
    pageCount: 1,
    multi: new Set(),
    items: [],
    selected: new Set(),
    abort: null,
  },
};

const ST_LABEL = {
  queued: "排队中", resolving: "解析中", downloading: "下载中",
  completed: "已完成", failed: "失败", canceled: "已取消",
  pending: "待下载", done: "完成", aborted: "已中止",
};

function esc(s) {
  return String(s || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function toast(msg, ms = 2800) {
  if (init._done) saveUiState();
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add("hidden"), ms);
}

function fmtSize(b) {
  if (!b || b <= 0) return "";
  if (b >= 1024 ** 3) return (b / 1024 ** 3).toFixed(2) + " GB";
  if (b >= 1024 ** 2) return (b / 1024 ** 2).toFixed(1) + " MB";
  return Math.round(b / 1024) + " KB";
}

function formatLogsNewestFirst(raw) {
  const lines = String(raw || "").trim().split(/\r?\n/).filter(Boolean);
  return lines.length ? lines.reverse().join("\n") : "暂无日志";
}

const UI_STATE_KEY = "md_ui_state_v1";
const PERSIST_FIELD_IDS = [
  "hcProviderFilter", "hcHideBad", "hcRangeCount", "hcSearchScope", "hcSearchKw",
  "vsUrls", "vsQuality", "vsMode", "vsLimit", "vsProxyMode", "vsIncludePlaylist", "vsSubs", "vsSubUrl", "vsSubLabel",
  "podUrls", "podBookName", "podFormat", "podLimit", "podSubUrl", "podSubBook",
  "wbUrls", "wbFilter", "wbMode", "wbLimit", "wbSubUrl", "wbSubFilter", "wbSubLabel",
  "tgTargetInput", "tgMediaFilter", "tgLimit", "tgSubTarget", "tgSubFilter", "tgSubLabel", "tgProxyOverride",
  "gdlUrls", "gdlMode", "gdlUseProxy", "gdlSubUrl", "gdlSubLabel",
  "dyUrls", "dyMode", "dyTab", "dySubUrl", "dySubLabel",
  "ingestTextInput", "ingestTargetHint", "ingestWbFilter",
  "genUrl", "genMode", "genSubdir", "genTitle", "genReferer", "genProxy", "genNoPlaylist",
  "uqEngine", "uqStatus",
];
const PERSIST_DETAILS_IDS = ["cookieCloudDetails", "hcSettingsDetails", "tgAuthDetails"];
const SYNC_PREF_FIELD_IDS = [
  "hcHideBad", "hcRangeCount", "hcSearchScope", "hcCheckUpdatesScope", "hcRefreshCacheScope",
  "vsQuality", "vsMode", "vsLimit", "vsProxyMode", "vsIncludePlaylist",
  "vsSearchPlatform", "vsSearchKind", "vsSearchSort",
  "podFormat", "podLimit",
  "wbFilter", "wbMode", "wbLimit",
  "tgMediaFilter", "tgLimit", "tgProxyOverride",
  "gdlMode", "gdlUseProxy",
  "dyMode",
  "ingestTargetHint", "ingestWbFilter",
  "genMode", "genSubdir", "genProxy", "genNoPlaylist",
  "uqEngine", "uqStatus",
];
let _uiSyncTimer = null;
let _uiPrefsLoaded = false;

function scheduleSyncUiPrefsToServer(extraPatch = null) {
  if (!_uiPrefsLoaded && !extraPatch) return;
  if (_uiSyncTimer) clearTimeout(_uiSyncTimer);
  _uiSyncTimer = setTimeout(async () => {
    try {
      const fields = {};
      for (const id of SYNC_PREF_FIELD_IDS) {
        const el = $(id);
        if (!el) continue;
        fields[id] = el.type === "checkbox" ? Boolean(el.checked) : String(el.value ?? "");
      }
      const mergedFields = { ...fields, ...((extraPatch && extraPatch.fields) || {}) };
      const payload = { ...(extraPatch || {}), fields: mergedFields };
      await fetch("/api/ui-prefs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    } catch {}
  }, 400);
}

function readSavedUiState() {
  try {
    return JSON.parse(localStorage.getItem(UI_STATE_KEY) || "{}") || {};
  } catch { return {}; }
}

function saveUiState() {
  try {
    const prev = readSavedUiState();
    const fields = { ...(prev.fields || {}) };
    for (const id of PERSIST_FIELD_IDS) {
      const el = $(id);
      if (!el) continue;
      fields[id] = el.type === "checkbox" ? Boolean(el.checked) : String(el.value ?? "");
    }
    const details = { ...(prev.details || {}) };
    for (const id of PERSIST_DETAILS_IDS) {
      const el = $(id);
      if (el) details[id] = Boolean(el.open);
    }
    const scrollByTab = { ...(prev.scrollByTab || {}), [state.tab]: window.scrollY || 0 };
    localStorage.setItem(UI_STATE_KEY, JSON.stringify({
      tab: state.tab,
      fields,
      details,
      scrollByTab,
      hc: {
        curPid: state.hc.curPid,
        curCatId: state.hc.curCatId,
        curCatTitle: state.hc.curCatTitle,
        page: state.hc.page,
      },
    }));
    if (init._done) scheduleSyncUiPrefsToServer();
  } catch {}
}

function restoreUiStateFields() {
  const saved = readSavedUiState();
  const fields = saved.fields || {};
  for (const id of PERSIST_FIELD_IDS) {
    if (!(id in fields)) continue;
    const el = $(id);
    if (!el) continue;
    if (el.type === "checkbox") el.checked = Boolean(fields[id]);
    else el.value = String(fields[id]);
  }
  const details = saved.details || {};
  for (const id of PERSIST_DETAILS_IDS) {
    const el = $(id);
    if (el && id in details) {
      el.open = Boolean(details[id]);
      if (id === "tgAuthDetails") el.dataset.userToggled = "1";
    }
  }
  return saved;
}

function activateTab(tabName, restoreScroll = false) {
  const btn = document.querySelector(`.nav-tab[data-tab="${tabName}"]`);
  const page = $("tab-" + tabName);
  if (!btn || !page) return;
  document.querySelectorAll(".nav-tab").forEach((b) => b.classList.remove("active"));
  document.querySelectorAll(".page").forEach((p) => p.classList.remove("active"));
  btn.classList.add("active");
  page.classList.add("active");
  state.tab = tabName;
  if (tabName === "gdl") gdlLoadState();
  if (tabName === "dy") dyLoadState();
  if (tabName === "vs") vsLoadState();
  if (tabName === "pod") podLoadState();
  if (tabName === "wb") wbLoadState();
  if (tabName === "tg" || tabName === "settings") tgLoadState();
  if (tabName === "generic") genLoadTasks();
  if (tabName === "queue") uqLoad();
  if (tabName === "files") mfLoadDir();
  if (tabName === "hc" && state.hc.curPid && !$("hcGrid").children.length) {
    if (!hcRestoreSearchSnapshot()) hcLoadBrowse();
  }
  saveUiState();
  if (restoreScroll) {
    const saved = readSavedUiState();
    const y = Number((saved.scrollByTab || {})[tabName] || 0);
    if (y > 0) setTimeout(() => window.scrollTo(0, y), 60);
  }
}

async function api(url, opts = {}) {
  const r = await fetch(url, { headers: { "Content-Type": "application/json", ...(opts.headers || {}) }, ...opts });
  if (!r.ok) {
    let msg = `HTTP ${r.status}`;
    try { const d = await r.json(); msg = d.detail || d.error || msg; } catch {}
    throw new Error(msg);
  }
  return r.json();
}

// ---------- Happy Capy ----------
function hcKey(it) { return `${it.provider_id}::${it.item_id}`; }
const HC_ORDER_KEY = "md_hc_provider_order";
let hcDragPid = null;
let _hcPinned = new Set();
let _hcCachePollTimer = null;

async function hcSyncPinnedToServer() {
  try {
    await api(`${HC_API}/cache/config`, {
      method: "POST",
      body: JSON.stringify({ pinned_providers: Array.from(_hcPinned) }),
    });
  } catch {}
}

function hcLoadSavedOrder() {
  try {
    const raw = localStorage.getItem(HC_ORDER_KEY);
    const arr = raw ? JSON.parse(raw) : [];
    return Array.isArray(arr) ? arr.map(String) : [];
  } catch { return []; }
}

function hcSaveProviderOrder(orderIds) {
  try { localStorage.setItem(HC_ORDER_KEY, JSON.stringify(orderIds)); } catch {}
  scheduleSyncUiPrefsToServer({ hc_provider_order: orderIds });
}

function hcApplySavedOrder(list) {
  const order = hcLoadSavedOrder();
  if (!order.length) return list;
  const idxMap = new Map(order.map((id, i) => [id, i]));
  return [...list].sort((a, b) => {
    const ia = idxMap.has(a.id) ? idxMap.get(a.id) : 1e9;
    const ib = idxMap.has(b.id) ? idxMap.get(b.id) : 1e9;
    return ia - ib;
  });
}

function hcMoveProvider(srcPid, dstPid) {
  if (!srcPid || !dstPid || srcPid === dstPid) return;
  const arr = hcApplySavedOrder(state.hc.providers);
  const fromIdx = arr.findIndex((x) => x.id === srcPid);
  const toIdx = arr.findIndex((x) => x.id === dstPid);
  if (fromIdx < 0 || toIdx < 0) return;
  // 严格分区：置顶与非置顶不可跨区拖动
  if (_hcPinned.has(srcPid) !== _hcPinned.has(dstPid)) {
    toast("置顶与非置顶组件不可跨区拖动（请先取消置顶）", 2800);
    return;
  }
  const [moved] = arr.splice(fromIdx, 1);
  arr.splice(toIdx, 0, moved);
  // 保证数组始终是「置顶区 + 非置顶区」
  const pinnedPart = arr.filter((x) => _hcPinned.has(x.id));
  const normalPart = arr.filter((x) => !_hcPinned.has(x.id));
  const merged = [...pinnedPart, ...normalPart];
  state.hc.providers = merged;
  hcSaveProviderOrder(merged.map((x) => x.id));
  hcRenderProviders();
}

function hcPinProviderTop(pid, forceMoveTop = false) {
  const arr = hcApplySavedOrder(state.hc.providers);
  const idx = arr.findIndex((x) => x.id === pid);
  if (idx < 0) return;
  const target = arr[idx];
  const pinnedPart = arr.filter((x) => _hcPinned.has(x.id) && x.id !== pid);
  const normalPart = arr.filter((x) => !_hcPinned.has(x.id) && x.id !== pid);

  if (_hcPinned.has(pid)) {
    if (forceMoveTop) {
      // 已置顶再点 ▲：移动到置顶队列最顶部
      const merged = [target, ...pinnedPart, ...normalPart];
      state.hc.providers = merged;
      hcSaveProviderOrder(merged.map((x) => x.id));
      hcRenderProviders();
      hcSyncPinnedToServer();
      toast(`已移至置顶最顶部：${target.title}`);
    } else {
      // 点 ★：取消置顶，回到非置顶区最前面
      _hcPinned.delete(pid);
      const merged = [...pinnedPart, target, ...normalPart];
      state.hc.providers = merged;
      hcSaveProviderOrder(merged.map((x) => x.id));
      hcRenderProviders();
      hcSyncPinnedToServer();
      toast(`已取消置顶：${target.title}`);
    }
    return;
  }
  // 新置顶：放到置顶队列最下面
  _hcPinned.add(pid);
  const merged = [...pinnedPart, target, ...normalPart];
  state.hc.providers = merged;
  hcSaveProviderOrder(merged.map((x) => x.id));
  hcRenderProviders();
  hcSyncPinnedToServer();
  toast(`已置顶到置顶区末尾：${target.title}（每日刷新全部分类）`);
}

function hcCur() { return state.hc.providers.find((p) => p.id === state.hc.curPid) || null; }

function hcRenderProviders() {
  state.hc.providers = hcApplySavedOrder(state.hc.providers);
  const q = $("hcProviderFilter").value.trim().toLowerCase();
  const hideBad = $("hcHideBad").checked;
  const list = state.hc.providers.filter((p) => {
    if (q && !p.title.toLowerCase().includes(q) && !p.id.toLowerCase().includes(q)) return false;
    if (hideBad && (p.health_status === "error" || p.health_status === "empty")) return false;
    return true;
  });
  // 严格分层：置顶区在前、非置顶区在后；各区内正常/未检测在前，无数据/异常沉底
  const _badRank = (s) => (s === "error" ? 2 : s === "empty" ? 1 : 0);
  list.sort((a, b) => {
    const pa = _hcPinned.has(a.id) ? 0 : 1;
    const pb = _hcPinned.has(b.id) ? 0 : 1;
    if (pa !== pb) return pa - pb;
    return _badRank(a.health_status) - _badRank(b.health_status);
  });
  const okN = state.hc.providers.filter((p) => p.health_status === "ok").length;
  const badN = state.hc.providers.filter((p) => p.health_status === "error" || p.health_status === "empty").length;
  $("hcProviderCount").textContent = okN || badN ? `${list.length}/${state.hc.providers.length} (正常${okN} 异常${badN}) · 可拖拽排序` : `${list.length} 个组件 · 可拖拽排序`;
  const box = $("hcProviderList");
  box.innerHTML = "";
  for (const p of list) {
    const row = document.createElement("div");
    row.className = "provider-item" + (p.id === state.hc.curPid ? " active" : "");
    row.draggable = true;
    row.dataset.pid = p.id;
    row.ondragstart = (e) => {
      hcDragPid = p.id;
      row.classList.add("dragging");
      if (e.dataTransfer) { e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", p.id); }
    };
    row.ondragend = () => {
      hcDragPid = null;
      row.classList.remove("dragging");
      box.querySelectorAll(".drag-over").forEach((el) => el.classList.remove("drag-over"));
    };
    row.ondragover = (e) => {
      if (!hcDragPid || hcDragPid === p.id) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "move";
      row.classList.add("drag-over");
    };
    row.ondragleave = () => row.classList.remove("drag-over");
    row.ondrop = (e) => {
      e.preventDefault();
      row.classList.remove("drag-over");
      const src = hcDragPid || (e.dataTransfer ? e.dataTransfer.getData("text/plain") : "");
      hcMoveProvider(src, p.id);
    };

    const grip = document.createElement("span");
    grip.className = "p-grip";
    grip.title = "按住拖动调整顺序";
    grip.textContent = "⋮⋮";

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = state.hc.multi.has(p.id);
    cb.onclick = (e) => {
      e.stopPropagation();
      if (cb.checked) state.hc.multi.add(p.id); else state.hc.multi.delete(p.id);
      $("hcSearchScope").querySelector('option[value="multi"]').textContent = `多选组件 (${state.hc.multi.size})`;
    };
    const st = p.health_status || "unknown";
    const stTag = st === "error"
      ? `<span class="tag-mini" style="background:rgba(239,68,68,.2);color:#f87171">异常</span>`
      : st === "empty"
      ? `<span class="tag-mini" style="background:rgba(245,158,11,.2);color:#fbbf24">无数据</span>`
      : st === "ok"
      ? `<span class="tag-mini" style="background:rgba(34,197,94,.16);color:#4ade80">正常</span>`
      : "";
    const info = document.createElement("div");
    info.className = "p-info";
    info.title = st === "ok" ? `正常(${p.health_count})` : st === "error" ? `异常: ${p.health_error}` : st === "empty" ? "空列表" : "未检测";
    info.innerHTML = `<div class="p-title"><span class="status-dot dot-${st}"></span>${esc(p.title)}${stTag}${p.is_live ? '<span class="tag-mini tag-live">直播</span>' : ""}${p.use_proxy ? '<span class="tag-mini tag-proxy">代理</span>' : ""}</div>
      <div class="p-sub">${esc(p.id)} · ${p.categories.length} 类</div>`;

    const isPinned = _hcPinned.has(p.id);
    const pinWrap = document.createElement("div");
    pinWrap.style.cssText = "display:flex;align-items:center;gap:2px;flex-shrink:0;";
    if (isPinned) {
      const topBtn = document.createElement("button");
      topBtn.type = "button";
      topBtn.className = "p-pin-btn";
      topBtn.title = "移至置顶最顶部";
      topBtn.textContent = "▲";
      topBtn.onclick = (e) => {
        e.stopPropagation();
        hcPinProviderTop(p.id, true);
      };
      pinWrap.appendChild(topBtn);
    }
    const pinBtn = document.createElement("button");
    pinBtn.type = "button";
    pinBtn.className = "p-pin-btn" + (isPinned ? " pinned" : "");
    pinBtn.title = isPinned ? "已置顶（每日刷新全部分类），点击取消置顶" : "置顶此组件（添加到置顶区末尾）";
    pinBtn.textContent = isPinned ? "★" : "▲";
    pinBtn.onclick = (e) => {
      e.stopPropagation();
      hcPinProviderTop(p.id, false);
    };
    pinWrap.appendChild(pinBtn);

    row.onclick = () => hcSelectProvider(p.id);
    row.append(grip, cb, info, pinWrap);
    box.appendChild(row);
  }
}

function hcRenderHeader() {
  const p = hcCur();
  if (!p) { $("hcProviderHeader").classList.add("hidden"); return; }
  $("hcProviderHeader").classList.remove("hidden");
  $("hcCurTitle").textContent = `${p.title} (${p.id})`;
  $("hcProxyBox").checked = Boolean(p.use_proxy);
  $("hcProxyLabel").textContent = `使用代理 (${(state.settings.proxy_url || "未配置代理").replace(/^https?:\/\//, "")})`;
}

const HC_CAT_PAGES_KEY = "md_hc_cat_pages_v1";
function _hcReadCatPages() {
  try {
    const d = JSON.parse(localStorage.getItem(HC_CAT_PAGES_KEY) || "{}");
    return (d && typeof d === "object") ? d : {};
  } catch { return {}; }
}
function _hcMergeCatPages(remoteObj) {
  const merged = { ..._hcReadCatPages(), ...(remoteObj || {}) };
  const entries = Object.entries(merged).slice(-300);
  try { localStorage.setItem(HC_CAT_PAGES_KEY, JSON.stringify(Object.fromEntries(entries))); } catch {}
}
function _hcGetSavedPage(pid, catId) {
  if (!pid || !catId) return 1;
  const v = Number(_hcReadCatPages()[`${pid}|${catId}`] || 1);
  return (isFinite(v) && v >= 1) ? Math.floor(v) : 1;
}
function _hcSavePage(pid, catId, pg) {
  if (!pid || !catId) return;
  const p = Math.max(1, Math.floor(Number(pg) || 1));
  const map = _hcReadCatPages();
  map[`${pid}|${catId}`] = p;
  const entries = Object.entries(map).slice(-300);
  const obj = Object.fromEntries(entries);
  try { localStorage.setItem(HC_CAT_PAGES_KEY, JSON.stringify(obj)); } catch {}
  scheduleSyncUiPrefsToServer({ fields: { hcCatPages: JSON.stringify(obj) } });
}
function _hcUpdatePagerUi(pg, pgCnt, itemLen = null) {
  const p = Math.max(1, Number(pg) || 1);
  const total = Math.max(1, Number(pgCnt) || 1);
  const infoText = itemLen !== null ? `第 ${p} / ${total} 页（${itemLen} 条）` : `第 ${p} / ${total} 页`;
  const cap = Math.min(total, 200);
  const optHtml = Array.from({ length: cap }, (_, i) => `<option value="${i + 1}">第 ${i + 1} 页</option>`).join("");
  for (const sfx of ["", "Top"]) {
    if ($("hcPageInfo" + sfx)) $("hcPageInfo" + sfx).textContent = infoText;
    if ($("hcFirstPage" + sfx)) $("hcFirstPage" + sfx).disabled = p <= 1;
    if ($("hcPrevPage" + sfx)) $("hcPrevPage" + sfx).disabled = p <= 1;
    if ($("hcNextPage" + sfx)) $("hcNextPage" + sfx).disabled = p >= total;
    if ($("hcLastPage" + sfx)) $("hcLastPage" + sfx).disabled = p >= total;
    if ($("hcPageInput" + sfx)) { $("hcPageInput" + sfx).max = String(total); $("hcPageInput" + sfx).value = String(p); }
    const sel = $("hcPageSelect" + sfx);
    if (sel) {
      if (sel.options.length !== cap || sel.dataset.total !== String(total)) {
        sel.innerHTML = optHtml;
        sel.dataset.total = String(total);
      }
      if (p <= cap) sel.value = String(p);
    }
  }
}

function hcSetSnapBtnState(label, highlight = false) {
  const b = $("hcSnapBtn");
  if (!b) return;
  b.textContent = label || "快照";
  b.classList.toggle("btn-secondary", Boolean(highlight));
  b.classList.toggle("btn-ghost", !highlight);
}

function hcReturnToSearchView() {
  if (!state.hc.searchRunning && !(state.hc.searchRawItems && state.hc.searchRawItems.length)) {
    return toast("当前没有可返回的搜索结果");
  }
  state.hc.searchMode = true;
  $("hcExitSearchBtn").classList.remove("hidden");
  $("hcRangeControls").classList.add("hidden");
  $("hcPager").classList.add("hidden");
  $("hcSearchProg").classList.remove("hidden");
  if ($("hcBackToSearchBtn")) $("hcBackToSearchBtn").classList.add("hidden");
  hcSetSnapBtnState("快照", false);
  const rb = $("hcResearchBtn");
  if (rb) rb.classList.toggle("hidden", Boolean(state.hc.searchRunning));
  hcApplySearchView();
}

function hcSelectProvider(pid) {
  if (!state.hc.searchRunning) hcClearSearchSnapshot();
  state.hc.searchMode = false;
  state.hc.curPid = pid;
  state.hc.curCatId = "__home__";
  state.hc.curCatTitle = "推荐/最新";
  state.hc.page = _hcGetSavedPage(pid, "__home__");
  $("hcExitSearchBtn").classList.add("hidden");
  $("hcSearchProg").classList.add("hidden");
  $("hcRangeControls").classList.remove("hidden");
  $("hcPager").classList.remove("hidden");
  if (state.hc.searchRunning) {
    hcSetSnapBtnState("快照 (搜索中)", true);
    if ($("hcBackToSearchBtn")) {
      $("hcBackToSearchBtn").textContent = "返回搜索";
      $("hcBackToSearchBtn").classList.remove("hidden");
    }
  } else if (state.hc.searchRawItems && state.hc.searchRawItems.length && state.hc.lastBgSearchDone) {
    if ($("hcBackToSearchBtn")) $("hcBackToSearchBtn").classList.remove("hidden");
  } else if ($("hcBackToSearchBtn")) {
    $("hcBackToSearchBtn").classList.add("hidden");
  }
  hcRenderProviders();
  hcRenderHeader();
  hcRenderCats();
  hcLoadBrowse();
  saveUiState();
}

function hcRenderCats() {
  const bar = $("hcCategories");
  const p = hcCur();
  bar.innerHTML = "";
  if (!p) return;
  for (const c of [{ id: "__home__", title: "推荐/最新" }, ...p.categories]) {
    const b = document.createElement("button");
    b.className = "cat-chip" + (c.id === state.hc.curCatId ? " active" : "");
    b.textContent = c.title;
    b.onclick = () => {
      state.hc.curCatId = c.id;
      state.hc.curCatTitle = c.title;
      state.hc.page = _hcGetSavedPage(state.hc.curPid, c.id);
      $("hcExitSearchBtn").classList.add("hidden");
      $("hcSearchProg").classList.add("hidden");
      $("hcRangeControls").classList.remove("hidden");
      $("hcPager").classList.remove("hidden");
      hcRenderCats();
      hcLoadBrowse();
    };
    bar.appendChild(b);
  }
}

let _hcBrowseSeq = 0;
let _hcBrowseAbort = null;
const _hcMemCache = new Map();

function _hcCacheKey(pid, catId, page) {
  return `${pid}::${catId}::${page}`;
}

async function hcLoadBrowse(forceRefresh = false) {
  if (!state.hc.curPid) return;
  const pid = state.hc.curPid;
  const catId = state.hc.curCatId;
  const catTitle = state.hc.curCatTitle;
  const page = state.hc.page;
  const ckey = _hcCacheKey(pid, catId, page);
  const seq = ++_hcBrowseSeq;

  // 取消上一条未完成的浏览请求，避免慢响应覆盖新选择
  if (_hcBrowseAbort) {
    try { _hcBrowseAbort.abort(); } catch {}
    _hcBrowseAbort = null;
  }

  // 非强制刷新时，优先用会话内存快照 0ms 秒渲染（不再先清空成“加载中...”）
  const hasPrevDom = state.hc.items && state.hc.items.length > 0 && $("hcGrid").querySelector(".item-card");
  const snap = !forceRefresh ? _hcMemCache.get(ckey) : null;
  if (snap) {
    state.hc.items = snap.items;
    state.hc.page = snap.page;
    state.hc.pageCount = snap.pageCount;
    hcRenderItems();
    _hcUpdatePagerUi(snap.page, snap.pageCount, snap.items.length);
  } else if (!forceRefresh) {
    $("hcGrid").innerHTML = `<div class="muted" style="grid-column:1/-1">加载中...</div>`;
    if ($("hcPageInfo")) $("hcPageInfo").textContent = "加载中...";
    if ($("hcPageInfoTop")) $("hcPageInfoTop").textContent = "加载中...";
    for (const sfx of ["", "Top"]) for (const id of ["hcFirstPage", "hcPrevPage", "hcNextPage", "hcLastPage"]) if ($(id + sfx)) $(id + sfx).disabled = true;
  } else if (forceRefresh && $("hcForceRefreshBtn")) {
    $("hcForceRefreshBtn").disabled = true;
    $("hcForceRefreshBtn").textContent = "刷新中...";
  }

  state.hc.selected.clear();
  $("hcSelectAll").checked = false;
  $("hcEnqueueSel").textContent = "下载已选 (0)";

  const ctrl = new AbortController();
  _hcBrowseAbort = ctrl;
  const timer = setTimeout(() => ctrl.abort(), 15000);
  try {
    const qs = new URLSearchParams({
      provider_id: pid,
      category_id: catId,
      category_title: catTitle,
      page: String(page),
      refresh: forceRefresh ? "true" : "false",
    });
    const res = await fetch(`${HC_API}/browse?${qs}`, { signal: ctrl.signal });
    clearTimeout(timer);
    if (seq !== _hcBrowseSeq) return;
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      try {
        const ej = await res.json();
        msg = ej.detail || ej.error || msg;
      } catch {}
      throw new Error(msg);
    }
    const d = await res.json();
    if (seq !== _hcBrowseSeq) return;
    const items = d.items || [];
    const pg = d.page || 1;
    const pgCnt = Math.max(1, d.page_count || 1);
    state.hc.items = items;
    state.hc.page = pg;
    state.hc.pageCount = pgCnt;
    if (items.length) {
      if (_hcMemCache.size >= 30) {
        const oldestKey = _hcMemCache.keys().next().value;
        _hcMemCache.delete(oldestKey);
      }
      _hcMemCache.set(ckey, { items, page: pg, pageCount: pgCnt, ts: Date.now() });
    }
    hcRenderItems();
    _hcUpdatePagerUi(pg, pgCnt, items.length);
    _hcSavePage(pid, catId, pg);
    if (!forceRefresh && _hcHasExpiredAuthKey(items)) {
      _hcMaybeAutoRefreshExpired(pid, catId, pg, items, "auth_key");
    }
    if (init._done) saveUiState();
  } catch (e) {
    clearTimeout(timer);
    if (seq !== _hcBrowseSeq) return;
    const msg = e && e.name === "AbortError" ? "请求超时（已自动中止，请稍后重试）" : (e.message || "网络异常");
    if (forceRefresh && hasPrevDom) {
      // 强制刷新失败时保留原列表，避免把已缓存内容刷没
      toast(`刷新失败，已保留原缓存内容：${msg}`, 4500);
    } else if (snap) {
      toast(`更新失败，已展示本地缓存：${msg}`, 4000);
    } else {
      $("hcGrid").innerHTML = `<div class="task-err" style="grid-column:1/-1;padding:10px 4px">加载失败：${esc(msg)} <button class="btn btn-sm btn-secondary" style="margin-left:8px" onclick="hcLoadBrowse(false)">重试</button></div>`;
      $("hcPageInfo").textContent = "加载失败";
      if ($("hcPageInfoTop")) $("hcPageInfoTop").textContent = "加载失败";
      for (const sfx of ["", "Top"]) for (const id of ["hcFirstPage", "hcPrevPage", "hcNextPage", "hcLastPage"]) if ($(id + sfx)) $(id + sfx).disabled = true;
    }
  } finally {
    clearTimeout(timer);
    if (seq === _hcBrowseSeq) _hcBrowseAbort = null;
    if ($("hcForceRefreshBtn")) {
      $("hcForceRefreshBtn").disabled = false;
      $("hcForceRefreshBtn").textContent = "刷新列表";
    }
  }
}

function hcOpenCrossCompareModal(item, match) {
  const modal = $("hcCrossModal");
  const body = $("hcxBody");
  const badge = $("hcxBadge");
  if (!modal || !body) { hcEnqueue([item], false); return; }
  modal.classList.remove("hidden");
  if (badge) { badge.textContent = "深度对比中..."; badge.style.cssText = "margin-left:8px;background:rgba(59,130,246,.2);color:#60a5fa"; }
  const remEps = Number(item.latest_ep_count || 0) || (String(item.remark || "").match(/(\d{1,4})\s*集/) ? Number(String(item.remark).match(/(\d{1,4})\s*集/)[1]) : 0);
  const locEps = Number(match.episode_count || 0);
  body.innerHTML = `<div style="padding:6px 0;">
    <div><b>本地已下：</b>${esc(match.title)} <span class="muted">（${esc(match.provider_title)} · ${locEps || "?"} 集）</span></div>
    <div><b>当前新源：</b>${esc(item.title)} <span class="muted">（${esc(item.provider_title || item.provider_id)} · ${remEps || "?"} 集）</span></div>
    <div class="muted" style="margin-top:8px;">正在用 ffprobe 探流时长/分辨率并计算第 1 集 dHash 画面指纹...</div>
  </div>`;
  const close = () => modal.classList.add("hidden");
  if ($("hcxCloseBtn")) $("hcxCloseBtn").onclick = close;
  if ($("hcxCancelBtn")) $("hcxCancelBtn").onclick = close;
  if ($("hcxPlayLocalBtn")) $("hcxPlayLocalBtn").onclick = () => { close(); mvOpenByAbsPath(match.file_path, match.title); };
  if ($("hcxDownloadBtn")) $("hcxDownloadBtn").onclick = () => { close(); hcEnqueue([item], false); };
  modal.onclick = (e) => { if (e.target === modal) close(); };

  api(`${HC_API}/compare`, {
    method: "POST",
    body: JSON.stringify({
      local_path: match.file_path,
      remote_provider_id: item.provider_id,
      remote_item_id: item.item_id,
      local_eps: locEps,
      remote_eps: remEps,
      remote_remark: item.remark || "",
      include_dhash: true,
    }),
  }).then((res) => {
    if (modal.classList.contains("hidden")) return;
    const isSame = String(res.verdict || "").startsWith("same_show");
    const isDiff = res.verdict === "diff_version";
    if (badge) {
      badge.textContent = res.badge || "对比完成";
      badge.style.cssText = isSame
        ? "margin-left:8px;background:rgba(34,197,94,.2);color:#4ade80"
        : isDiff
        ? "margin-left:8px;background:rgba(148,163,184,.2);color:#cbd5e1"
        : "margin-left:8px;background:rgba(245,158,11,.2);color:#fbbf24";
    }
    const visTxt = res.visual_similarity_pct !== null && res.visual_similarity_pct !== undefined
      ? `${res.visual_similarity_pct}% (汉明距离 ${res.dhash_hamming})`
      : "未获取";
    const diffTxt = res.dur_diff_sec !== null && res.dur_diff_sec !== undefined ? `${res.dur_diff_sec} 秒` : "-";
    body.innerHTML = `<table style="width:100%;border-collapse:collapse;font-size:12.5px;margin-top:4px;">
      <thead><tr style="border-bottom:1px solid var(--border);color:var(--muted);text-align:left;">
        <th style="padding:5px 4px;">项目</th><th style="padding:5px 4px;">本地 (${esc(match.provider_title)})</th><th style="padding:5px 4px;">新源 (${esc(item.provider_title || item.provider_id)})</th>
      </tr></thead>
      <tbody>
        <tr style="border-bottom:1px solid var(--border);"><td style="padding:5px 4px;">集数</td><td style="padding:5px 4px;">${locEps || "?"} 集</td><td style="padding:5px 4px;">${remEps || "?"} 集</td></tr>
        <tr style="border-bottom:1px solid var(--border);"><td style="padding:5px 4px;">第1集时长</td><td style="padding:5px 4px;">${esc(res.local.duration_text)}</td><td style="padding:5px 4px;">${esc(res.remote.duration_text)}（差 ${esc(diffTxt)}）</td></tr>
        <tr style="border-bottom:1px solid var(--border);"><td style="padding:5px 4px;">分辨率</td><td style="padding:5px 4px;">${esc(res.local.resolution)}</td><td style="padding:5px 4px;">${esc(res.remote.resolution)}</td></tr>
        <tr style="border-bottom:1px solid var(--border);"><td style="padding:5px 4px;">画面相似度</td><td colspan="2" style="padding:5px 4px;">${esc(visTxt)}</td></tr>
      </tbody>
    </table>
    <div style="margin-top:8px;font-size:12.5px;" class="muted">${esc(res.summary || "")}</div>`;
  }).catch((err) => {
    if (badge) badge.textContent = "对比失败";
    body.innerHTML += `<div class="task-err" style="margin-top:6px;">对比失败：${esc(err.message)}</div>`;
  });
}

const _hcAutoRefreshLock = new Map();
const _HC_AUTO_REFRESH_COOLDOWN_MS = 10 * 60 * 1000;

function _hcHasExpiredAuthKey(items) {
  const nowSec = Math.floor(Date.now() / 1000);
  for (const it of (items || [])) {
    const raw = String((it && it.poster_url) || "");
    if (!raw) continue;
    let decoded = raw;
    try { decoded = decodeURIComponent(decodeURIComponent(raw)); } catch {
      try { decoded = decodeURIComponent(raw); } catch {}
    }
    const m = decoded.match(/[?&]auth_key=(\d{9,12})-/i);
    if (m && Number(m[1]) <= nowSec) return true;
  }
  return false;
}

function _hcMaybeAutoRefreshExpired(pid, catId, page, items, reason) {
  if (state.hc.searchMode || !pid || state.hc.curPid !== pid || state.hc.curCatId !== catId || state.hc.page !== page) return;
  const key = _hcCacheKey(pid, catId, page);
  const last = _hcAutoRefreshLock.get(key) || 0;
  if (Date.now() - last < _HC_AUTO_REFRESH_COOLDOWN_MS) return;
  _hcAutoRefreshLock.set(key, Date.now());
  setTimeout(() => {
    if (!state.hc.searchMode && state.hc.curPid === pid && state.hc.curCatId === catId && state.hc.page === page) {
      hcLoadBrowse(true);
    }
  }, reason === "auth_key" ? 80 : 300);
}

const _HC_POSTER_ORIENT_KEY = "md_hc_poster_orient_v1";
function _hcReadPosterOrientMap() {
  try {
    const o = JSON.parse(localStorage.getItem(_HC_POSTER_ORIENT_KEY) || "{}");
    return (o && typeof o === "object") ? o : {};
  } catch { return {}; }
}
function _hcSavePosterOrient(pid, isPortrait) {
  if (!pid) return;
  const m = _hcReadPosterOrientMap();
  const next = isPortrait ? "p" : "l";
  if (m[pid] === next) return;
  m[pid] = next;
  try { localStorage.setItem(_HC_POSTER_ORIENT_KEY, JSON.stringify(m)); } catch {}
}

function hcRenderItems() {
  const g = $("hcGrid");
  if (!state.hc.items.length) { g.innerHTML = `<div class="muted">暂无数据</div>`; return; }
  g.innerHTML = "";
  const _curPid = state.hc.curPid, _curCat = state.hc.curCatId, _curPg = state.hc.page;
  const _orientMap = _hcReadPosterOrientMap();
  const _savedOrient = (!state.hc.searchMode && _curPid) ? _orientMap[_curPid] : "";
  g.classList.toggle("grid-portrait", _savedOrient === "p");
  let _imgTotal = 0, _imgFail = 0, _imgPortrait = 0, _imgLandscape = 0;
  const _normBase = (s) => String(s || "").replace(/[\s·\-_:：（）\(\)\[\]【】,，。!！?？]+/g, "").toLowerCase();
  const seriesCounts = new Map();
  for (const x of state.hc.items) {
    const bt = (x.season_info && x.season_info.base_title) || x.title || "";
    const key = `${x.provider_id || ""}::${_normBase(bt)}`;
    if (key.length > 3) seriesCounts.set(key, (seriesCounts.get(key) || 0) + 1);
  }
  const _makeCatCtx = (idx0) => ({
    provider_id: state.hc.curPid || "",
    category_id: state.hc.curCatId || "",
    category_title: state.hc.curCatTitle || "",
    page: Number(state.hc.page || 1),
    page_count: Number(state.hc.pageCount || 1),
    is_search: Boolean(state.hc.searchMode),
    items: state.hc.items.slice(),
    idx: idx0,
  });
  for (let _itemIdx = 0; _itemIdx < state.hc.items.length; _itemIdx++) {
    const it = state.hc.items[_itemIdx];
    const k = hcKey(it);
    const card = document.createElement("div");
    card.className = "item-card" + (state.hc.selected.has(k) ? " selected" : "");
    const wrap = document.createElement("div");
    wrap.className = "cover-wrap" + (_savedOrient === "p" ? " is-portrait" : "");
    if (it.poster_url) {
      _imgTotal += 1;
      const img = document.createElement("img");
      img.loading = "lazy";
      img.referrerPolicy = "no-referrer";
      img.addEventListener("load", () => {
        const nw = img.naturalWidth || 0;
        const nh = img.naturalHeight || 0;
        if (!nw || !nh) return;
        const isP = nh > nw * 1.05;
        wrap.classList.toggle("is-portrait", isP);
        if (isP) _imgPortrait += 1;
        else _imgLandscape += 1;
        if (!state.hc.searchMode && _curPid && (_imgPortrait + _imgLandscape) >= 2) {
          const gridP = _imgPortrait >= _imgLandscape;
          if (state.hc.curPid === _curPid) {
            g.classList.toggle("grid-portrait", gridP);
          }
          _hcSavePosterOrient(_curPid, gridP);
        }
      });
      const isHeic = /\.heic(\?|$)|\.heif(\?|$)/i.test(it.poster_url);
      if (isHeic) {
        img.dataset.proxied = "1";
        img.src = `${HC_API}/cover?pid=${encodeURIComponent(it.provider_id || "")}&url=${encodeURIComponent(it.poster_url)}`;
      } else {
        img.src = it.poster_url;
      }
      img.onerror = () => {
        const alreadyProxy = /\/api\/v1\/[^/]+\/cover/i.test(it.poster_url) || !/^https?:\/\//i.test(it.poster_url);
        if (!img.dataset.proxied && !alreadyProxy) {
          img.dataset.proxied = "1";
          img.src = `${HC_API}/cover?pid=${encodeURIComponent(it.provider_id || "")}&url=${encodeURIComponent(it.poster_url)}`;
        } else {
          img.style.display = "none";
          if (!img.dataset.failCounted) {
            img.dataset.failCounted = "1";
            _imgFail += 1;
            if (_imgFail >= 4 && _imgFail * 2 >= _imgTotal) {
              _hcMaybeAutoRefreshExpired(_curPid, _curCat, _curPg, state.hc.items, "fail_rate");
            }
          }
        }
      };
      wrap.appendChild(img);
    }
    const cb = document.createElement("input");
    cb.type = "checkbox"; cb.className = "item-check"; cb.checked = state.hc.selected.has(k);
    cb.title = "勾选以批量下载";
    cb.onchange = () => {
      if (cb.checked) state.hc.selected.add(k); else state.hc.selected.delete(k);
      card.classList.toggle("selected", cb.checked);
      $("hcEnqueueSel").textContent = `下载已选 (${state.hc.selected.size})`;
    };
    if (it.has_update) {
      wrap.insertAdjacentHTML("beforeend", `<span class="pill pill-update" title="已下 ${it.downloaded_ep_count} 集，最新 ${it.latest_ep_count} 集">有更新 (${it.downloaded_ep_count}→${it.latest_ep_count})</span>`);
    } else if (it.active) {
      wrap.insertAdjacentHTML("beforeend", `<span class="pill pill-active">队列中</span>`);
    } else if (it.downloaded) {
      const doneTxt = it.downloaded_ep_count > 0 ? `已下载 (${it.downloaded_ep_count}集)` : "已下载";
      wrap.insertAdjacentHTML("beforeend", `<span class="pill pill-done">${doneTxt}</span>`);
    }
    const remarkTxt = it.remark || (it.latest_ep_count > 0 ? `全${it.latest_ep_count}集` : "");
    if (remarkTxt) wrap.insertAdjacentHTML("beforeend", `<span class="pill-remark" title="${esc(remarkTxt)}">${esc(remarkTxt)}</span>`);
    const crossList = Array.isArray(it.cross_matches) ? it.cross_matches : [];
    if (!it.downloaded && crossList.length > 0) {
      const c0 = crossList[0];
      const cTxt = c0.episode_count > 0 ? `他源(${c0.episode_count}集)` : "他源已下";
      wrap.insertAdjacentHTML("beforeend", `<span class="pill-cross" title="已在「${esc(c0.provider_title)}」下载：${esc(c0.title)}"> ${esc(cTxt)}</span>`);
    }
    wrap.title = "点击选集在线观看";
    wrap.addEventListener("click", (e) => {
      if (e.target === cb || e.target.closest(".item-check")) return;
      hcOpenPlayerModal(it, _makeCatCtx(_itemIdx));
    });
    const body = document.createElement("div");
    body.className = "item-body";
    body.innerHTML = `<div class="item-title-row"><div class="item-title" title="${esc(it.title)} — 点击在线观看">${esc(it.title)}</div><button type="button" class="item-quick-search" title="跨源搜索同名：${esc(hcCleanSearchTitle(it.title))}" aria-label="搜同名">🔍</button></div>`;
    body.querySelector(".item-title").addEventListener("click", () => hcOpenPlayerModal(it, _makeCatCtx(_itemIdx)));
    body.querySelector(".item-quick-search").addEventListener("click", (e) => {
      e.stopPropagation();
      hcQuickSearchTitle(it.title);
    });
    const meta = document.createElement("div");
    meta.className = "item-meta";
    const srcWrap = document.createElement("div");
    srcWrap.style.cssText = "display:flex;align-items:center;gap:5px;min-width:0;overflow:hidden;";
    const srcSpan = document.createElement("span");
    srcSpan.className = "item-src";
    srcSpan.textContent = it.provider_title || "";
    srcWrap.append(cb, srcSpan);
    meta.appendChild(srcWrap);
    const btn = document.createElement("button");
    btn.className = "btn btn-sm " + (it.has_update ? "btn-warn" : it.active ? "btn-ghost" : "btn-secondary");
    const fromSearch = String(it.category_title || "").startsWith("搜索:");
    btn.textContent = it.has_update
      ? "补下新集"
      : it.active
      ? "队列中"
      : it.downloaded
      ? (fromSearch ? "已下(链入搜索)" : "已下载")
      : "下载";
    if (it.active && !it.has_update) {
      btn.disabled = true;
      btn.title = "该资源已在下载队列中";
    }
    btn.onclick = () => {
      if (it.has_update) {
        hcEnqueue([it], true);
      } else if (it.downloaded && fromSearch) {
        // 搜索模式下点击已下载项：严禁重复下载，自动跳过并补建硬链接至“搜索”文件夹
        hcEnqueue([it], false);
      } else if (it.downloaded) {
        if (confirm("该资源已下载过，确定要强制重新下载吗？")) hcEnqueue([it], true);
      } else if (Array.isArray(it.cross_matches) && it.cross_matches.length > 0) {
        hcOpenCrossCompareModal(it, it.cross_matches[0]);
      } else {
        hcEnqueue([it], false);
      }
    };
    const _bt = (it.season_info && it.season_info.base_title) || it.title || "";
    const _dupKey = `${it.provider_id || ""}::${_normBase(_bt)}`;
    const isMultiSeason = Boolean(
      (it.season_info && it.season_info.is_multi_season) ||
      (seriesCounts.get(_dupKey) || 0) >= 2 ||
      /第\s*[零〇一二两三四五六七八九十百\d]+\s*[季部]|Season\s*\d+|\bS\d{1,2}\b/i.test(String(it.title || "")) ||
      /^[\u4e00-\u9fa5a-zA-Z]{2,}?\s*([1-9]|[12]\d|30)\s*[:：\-—·]\s*.+$/.test(String(it.title || "")) ||
      (/[\u4e00-\u9fa5a-zA-Z）\)\]】]\s*([1-9]|[12]\d|30)\s*$/.test(String(it.title || "")) && !/(?:19|20)\d{2}\s*$/.test(String(it.title || "")))
    );
    if (isMultiSeason) {
      const sBtn = document.createElement("button");
      sBtn.type = "button";
      sBtn.className = "btn btn-sm btn-ghost";
      sBtn.textContent = "全季";
      sBtn.title = "检索同系列全部季并多选打包下载";
      sBtn.onclick = (e) => {
        e.stopPropagation();
        hsOpenSeasonsModal(it);
      };
      meta.appendChild(sBtn);
    }
    const doneFile = it.downloaded && it.file_path;
    if (doneFile) {
      const playBtn = document.createElement("button");
      playBtn.type = "button";
      playBtn.className = "btn btn-sm btn-primary";
      playBtn.textContent = "播放";
      playBtn.title = "在线播放/连播已下载文件";
      playBtn.onclick = (e) => {
        e.stopPropagation();
        mvOpenByAbsPath(it.file_path, it.title);
      };
      meta.appendChild(playBtn);
    }
    meta.appendChild(btn);
    body.appendChild(meta);
    card.append(wrap, body);
    g.appendChild(card);
  }
}

const _HC_QUICK_MERGE_KEY = "md_hc_quick_merge_v1";

function _hcSyncQuickMergeUi() {
  const m = $("hcQuickMergeMode") ? $("hcQuickMergeMode").value : "none";
  const valWrap = $("hcQuickMergeValWrap");
  const inp = $("hcQuickMergeVal");
  const unit = $("hcQuickMergeUnit");
  const maxSel = $("hcQuickMergeMaxMb");
  if (maxSel) maxSel.classList.toggle("hidden", m === "none");
  if (m === "duration") {
    if (valWrap) valWrap.classList.remove("hidden");
    if (inp) { inp.max = "360"; if (!inp.value || Number(inp.value) > 360) inp.value = "60"; }
    if (unit) unit.textContent = "分钟";
  } else if (m === "episodes") {
    if (valWrap) valWrap.classList.remove("hidden");
    if (inp) { inp.max = "5000"; if (!inp.value) inp.value = "30"; }
    if (unit) unit.textContent = "集";
  } else {
    if (valWrap) valWrap.classList.add("hidden");
  }
}

function _hcGetQuickMergePrefs() {
  const mergeMode = $("hcQuickMergeMode") ? $("hcQuickMergeMode").value : "none";
  const mergeEnabled = mergeMode !== "none";
  const rawVal = $("hcQuickMergeVal") ? Number($("hcQuickMergeVal").value || 0) : 60;
  const mergeValue = mergeMode === "episodes"
    ? Math.max(1, Math.min(5000, rawVal || 30))
    : Math.max(1, Math.min(360, rawVal || 60));
  const maxFileMb = mergeEnabled && $("hcQuickMergeMaxMb") ? Math.max(0, Number($("hcQuickMergeMaxMb").value || 0)) : 0;
  return { mergeEnabled, mergeMode, mergeValue, maxFileMb };
}

function _hcSaveQuickMergePrefs() {
  try {
    const p = _hcGetQuickMergePrefs();
    localStorage.setItem(_HC_QUICK_MERGE_KEY, JSON.stringify({
      mode: p.mergeMode,
      val: p.mergeValue,
      maxMb: $("hcQuickMergeMaxMb") ? Number($("hcQuickMergeMaxMb").value || 1024) : 1024,
    }));
  } catch {}
}

function _hcInitQuickMergeControls() {
  if (!$("hcQuickMergeMode")) return;
  try {
    const saved = JSON.parse(localStorage.getItem(_HC_QUICK_MERGE_KEY) || "null");
    if (saved && typeof saved === "object") {
      if (["none", "season", "duration", "episodes"].includes(saved.mode)) $("hcQuickMergeMode").value = saved.mode;
      if (saved.val && $("hcQuickMergeVal")) $("hcQuickMergeVal").value = String(saved.val);
      if (saved.maxMb !== undefined && $("hcQuickMergeMaxMb")) $("hcQuickMergeMaxMb").value = String(saved.maxMb);
    }
  } catch {}
  _hcSyncQuickMergeUi();
  $("hcQuickMergeMode").onchange = () => {
    const m = $("hcQuickMergeMode").value;
    if ($("hcQuickMergeVal")) {
      if (m === "duration") $("hcQuickMergeVal").value = "60";
      else if (m === "episodes") $("hcQuickMergeVal").value = "30";
    }
    _hcSyncQuickMergeUi();
    _hcSaveQuickMergePrefs();
  };
  if ($("hcQuickMergeVal")) $("hcQuickMergeVal").onchange = _hcSaveQuickMergePrefs;
  if ($("hcQuickMergeMaxMb")) $("hcQuickMergeMaxMb").onchange = _hcSaveQuickMergePrefs;
}

async function hcEnqueue(items, force = false) {
  if (!items.length) return toast("请先勾选资源");
  const qm = _hcGetQuickMergePrefs();
  try {
    const r = await api(`${HC_API}/tasks/enqueue`, {
      method: "POST",
      body: JSON.stringify({
        items: items.map((it) => ({
          provider_id: it.provider_id,
          provider_title: it.provider_title,
          item_id: it.item_id,
          title: it.title,
          category_title: it.category_title || state.hc.curCatTitle,
          poster_url: it.poster_url || "",
          force,
          merge_enabled: qm.mergeEnabled,
          merge_mode: qm.mergeEnabled ? qm.mergeMode : "duration",
          merge_value: qm.mergeValue,
          merge_minutes: qm.mergeMode === "duration" ? qm.mergeValue : 60,
          max_file_mb: qm.maxFileMb,
        })),
      }),
    });
    const sizeTip = qm.maxFileMb > 0 ? `·限${qm.maxFileMb}MB/卷` : "";
    const modeTip = !qm.mergeEnabled ? "" : (qm.mergeMode === "season" ? `，按季打包${sizeTip}` : qm.mergeMode === "episodes" ? `，每${qm.mergeValue}集打包${sizeTip}` : `，${qm.mergeValue}分钟打包${sizeTip}`);
    const extra = r.linked ? `，已硬链接至「搜索」目录 ${r.linked} 条` : "";
    toast(`已入队 ${r.enqueued + r.requeued} 条${modeTip}，跳过已下载/重复 ${r.skipped} 条${extra}`, 4000);
    // 立即更新卡片队列状态并清理受影响缓存，避免刚点击下载仍显示“下载”
    if ((r.enqueued + r.requeued) > 0) {
      const targetKeys = new Set(items.filter((it) => force || !it.downloaded).map(hcKey));
      for (const it of state.hc.items) {
        if (targetKeys.has(hcKey(it))) {
          it.active = true;
          if (force) it.has_update = false;
        }
      }
      // 同步清理相关组件的会话内存快照，避免切换回来仍显示旧未入队状态
      const affectedPids = new Set(items.map((it) => it.provider_id));
      for (const k of Array.from(_hcMemCache.keys())) {
        if (Array.from(affectedPids).some((pid) => k.startsWith(`${pid}::`))) {
          _hcMemCache.delete(k);
        }
      }
      hcRenderItems();
    }
    refreshHealth();
  } catch (e) { toast(`入队失败: ${e.message}`, 4000); }
}

const HC_SEARCH_SNAP_KEY = "md_hc_search_snapshot_v1";

function hcSaveSearchSnapshot(meta) {
  try {
    const raw = (state.hc.searchRawItems || []).slice(0, 300);
    const payload = {
      ts: Date.now(),
      keyword: meta.keyword || "",
      scope: meta.scope || "all",
      provider_ids: meta.provider_ids || [],
      mode: meta.mode || "rel",
      min_score: meta.min_score ?? 40,
      found: meta.found || 0,
      filtered_low: meta.filtered_low || 0,
      total_provs: meta.total_provs || 0,
      errs: meta.errs || 0,
      status_text: meta.status_text || "",
      items: raw,
    };
    localStorage.setItem(HC_SEARCH_SNAP_KEY, JSON.stringify(payload));
  } catch { /* localStorage 配额不足时静默忽略 */ }
}

function hcClearSearchSnapshot() {
  try { localStorage.removeItem(HC_SEARCH_SNAP_KEY); } catch {}
}

function hcRestoreSearchSnapshot() {
  try {
    const txt = localStorage.getItem(HC_SEARCH_SNAP_KEY);
    if (!txt) return false;
    const snap = JSON.parse(txt);
    if (!snap || !Array.isArray(snap.items) || !snap.items.length) return false;
    if (Date.now() - Number(snap.ts || 0) > 24 * 3600 * 1000) {
      hcClearSearchSnapshot();
      return false;
    }
    state.hc.searchMode = true;
    state.hc.searchRawItems = snap.items;
    state.hc.lastSearchMinScore = Number(snap.min_score ?? 40);
    if ($("hcSearchKw") && snap.keyword) $("hcSearchKw").value = snap.keyword;
    if ($("hcSearchScope") && snap.scope) $("hcSearchScope").value = snap.scope;
    const filterEl = $("hcSearchRelFilter");
    const restoreMode = (snap.mode === "exact" || snap.mode === "rel" || snap.mode === "all") ? snap.mode : hcGetDefaultRelMode();
    hcSetDefaultRelMode(restoreMode, false);
    if (filterEl) {
      filterEl.onchange = () => {
        const next = filterEl.value;
        hcSetDefaultRelMode(next, true);
        hcSyncRelFilterNotice(next);
        hcApplySearchView();
      };
    }
    $("hcExitSearchBtn").classList.remove("hidden");
    $("hcRangeControls").classList.add("hidden");
    $("hcPager").classList.add("hidden");
    $("hcSearchProg").classList.remove("hidden");
    $("hcSearchProgFill").style.width = "100%";
    const d = new Date(Number(snap.ts));
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    const baseTxt = (snap.status_text || `总存 ${snap.items.length} 条`) + ` · 已恢复 ${hh}:${mm} 快照`;
    $("hcSearchProgText").dataset.baseText = baseTxt;
    $("hcSearchProgText").textContent = baseTxt;
    hcApplySearchView();
    return true;
  } catch {
    return false;
  }
}

const HC_SEARCH_REL_DEFAULT_KEY = "md_hc_search_rel_default_v1";

function hcGetDefaultRelMode() {
  try {
    const v = localStorage.getItem(HC_SEARCH_REL_DEFAULT_KEY);
    if (v === "exact" || v === "rel" || v === "all") return v;
  } catch {}
  return "exact";
}

function hcSetDefaultRelMode(mode, save = true) {
  const m = (mode === "exact" || mode === "rel" || mode === "all") ? mode : "exact";
  if (save) {
    try { localStorage.setItem(HC_SEARCH_REL_DEFAULT_KEY, m); } catch {}
  }
  const dEl = $("hcSearchRelDefault");
  if (dEl) dEl.value = m;
  const fEl = $("hcSearchRelFilter");
  if (fEl) fEl.value = m;
  return m;
}

function hcSyncRelFilterNotice(mode) {
  if (mode === "all" && Number(state.hc.lastSearchMinScore || 0) > 0) {
    toast("该旧快照未包含低相关条目；如需完整结果可点「重新实时搜索」", 3500);
  }
}

function hcApplySearchView() {
  const filterEl = $("hcSearchRelFilter");
  const curMode = filterEl ? filterEl.value : hcGetDefaultRelMode();
  const src = state.hc.searchRawItems || [];
  const list = curMode === "exact" ? src.filter((x) => (x.search_score || 0) >= 90)
    : curMode === "rel" ? src.filter((x) => (x.search_score || 0) >= 40)
    : src.slice();
  list.sort((a, b) => {
    const sd = (b.search_score || 0) - (a.search_score || 0);
    if (sd !== 0) return sd;
    const ad = a.is_downloaded ? 1 : 0, bd = b.is_downloaded ? 1 : 0;
    if (bd !== ad) return bd - ad;
    return ((b.cross_matches && b.cross_matches.length) ? 1 : 0) - ((a.cross_matches && a.cross_matches.length) ? 1 : 0);
  });
  state.hc.items = list;
  hcRenderItems();
  if (!list.length && src.length > 0 && curMode === "exact") {
    const relCnt = src.filter((x) => (x.search_score || 0) >= 40).length;
    const g = $("hcGrid");
    if (g) {
      g.innerHTML = `<div class="muted" style="grid-column:1/-1;padding:24px 12px;text-align:center;display:flex;flex-direction:column;gap:10px;align-items:center;">`
        + `<div>「仅完整匹配」下无完全一致结果（共搜到 ${src.length} 条，相关度≥40 有 ${relCnt} 条；长标题建议缩短关键词）</div>`
        + `<div class="row-gap" style="gap:8px;">`
        + `<button type="button" id="hcEmptySwitchRel" class="btn btn-secondary btn-sm">切换为隐藏低相关 (${relCnt})</button>`
        + `<button type="button" id="hcEmptySwitchAll" class="btn btn-ghost btn-sm">显示全部 (${src.length})</button>`
        + `</div></div>`;
      if ($("hcEmptySwitchRel")) $("hcEmptySwitchRel").onclick = () => { hcSetDefaultRelMode("rel", true); hcApplySearchView(); };
      if ($("hcEmptySwitchAll")) $("hcEmptySwitchAll").onclick = () => { hcSetDefaultRelMode("all", true); hcApplySearchView(); };
    }
  }
  const progEl = $("hcSearchProgText");
  if (progEl && state.hc.searchMode && src.length > 0) {
    const base = String(progEl.dataset.baseText || progEl.textContent || "").replace(/\s*·\s*当前显示\s+\d+\/\d+\s*条.*$/, "");
    progEl.dataset.baseText = base;
    const label = curMode === "exact" ? "仅完整匹配" : curMode === "rel" ? "隐藏低相关" : "显示全部";
    progEl.textContent = `${base} · 当前显示 ${list.length}/${src.length} 条（${label}）`;
  }
}

async function hcLoadSnapshotById(snapId, overrideMode) {
  try {
    const snap = await api(`${HC_API}/search/snapshots/${snapId}`);
    if (!snap || !Array.isArray(snap.items)) return toast("快照内容无效");
    if (state.hc.abort) state.hc.abort.abort();
    state.hc.searchMode = true;
    state.hc.searchRawItems = snap.items;
    state.hc.lastSearchMinScore = Number(snap.min_score ?? 40);
    if ($("hcSearchKw")) $("hcSearchKw").value = snap.keyword || "";
    if ($("hcSearchScope")) $("hcSearchScope").value = snap.scope || "all";
    const useMode = (overrideMode === "exact" || overrideMode === "rel" || overrideMode === "all")
      ? overrideMode
      : hcGetDefaultRelMode();
    hcSetDefaultRelMode(useMode, false);
    const filterEl = $("hcSearchRelFilter");
    if (filterEl) {
      filterEl.onchange = () => {
        const next = filterEl.value;
        hcSetDefaultRelMode(next, true);
        hcSyncRelFilterNotice(next);
        hcApplySearchView();
      };
    }
    $("hcExitSearchBtn").classList.remove("hidden");
    $("hcRangeControls").classList.add("hidden");
    $("hcPager").classList.add("hidden");
    $("hcSearchProg").classList.remove("hidden");
    $("hcSearchProgFill").style.width = "100%";
    const rb = $("hcResearchBtn");
    if (rb) { rb.classList.remove("hidden"); rb.onclick = () => hcSearch(null, true); }
    const d = new Date(Number(snap.updated_at || 0) * 1000);
    const ts = `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
    const fNote = snap.filtered_low ? `（旧快照曾过滤低相关 ${snap.filtered_low} 条）` : "";
    const txt = `已加载快照（${ts}）· ${snap.scope_label || snap.scope} · 总存 ${snap.item_count} 条${fNote}`;
    $("hcSearchProgText").dataset.baseText = txt;
    $("hcSearchProgText").textContent = txt;
    hcSyncRelFilterNotice(useMode);
    hcApplySearchView();
    hcSaveSearchSnapshot({ keyword: snap.keyword, scope: snap.scope, provider_ids: snap.provider_ids || [], mode: useMode, min_score: snap.min_score ?? 40, found: snap.item_count, filtered_low: snap.filtered_low || 0, total_provs: snap.total_provs || 0, errs: 0, status_text: txt });
    const modal = $("hcSnapModal");
    if (modal) modal.classList.add("hidden");
    return true;
  } catch (e) {
    toast(`加载快照失败: ${e.message}`, 4000);
    return false;
  }
}

async function hcRefreshPcWorkerStatus(showToast = false) {
  const btn = $("hcPcWorkerBtn");
  if (!btn) return null;
  try {
    const d = await api(`${HC_API}/pc_worker/status`);
    if (!d || !d.configured) {
      btn.classList.add("hidden");
      return d;
    }
    btn.classList.remove("hidden");
    if (d.online) {
      btn.textContent = d.busy ? "PC硬编 ●忙" : "PC硬编 ●在线";
      btn.style.color = d.busy ? "#fbbf24" : "#4ade80";
      btn.title = d.busy ? "PC 硬编节点正在转码中" : `PC 硬编节点在线（${d.encoder || "hevc_qsv"}），已完成 ${(d.stats && d.stats.jobs_ok) || 0} 个`;
      if (showToast) toast(btn.title);
    } else {
      btn.textContent = d.wol_configured ? "PC硬编 ○唤醒" : "PC硬编 ○离线";
      btn.style.color = "#94a3b8";
      btn.title = d.wol_configured ? "PC 硬编节点离线，点击发送 WOL 魔术包远程唤醒" : "PC 硬编节点离线";
      if (showToast) toast("PC 硬编节点当前离线");
    }
    return d;
  } catch {
    return null;
  }
}

async function hcHandlePcWorkerClick() {
  const d = await hcRefreshPcWorkerStatus(false);
  if (!d) return;
  if (d.online) {
    toast(`PC 硬编节点在线（${d.encoder || "hevc_qsv"}）· 已完成 ${(d.stats && d.stats.jobs_ok) || 0} 个`);
    return;
  }
  if (!d.wol_configured) return toast("尚未配置 PC 网卡 MAC 地址，无法远程唤醒");
  if (!confirm("PC 硬编节点当前离线，是否发送网络唤醒包（WOL）远程开机？")) return;
  try {
    await api(`${HC_API}/pc_worker/wake`, { method: "POST" });
    toast("已发送 WOL 唤醒包，PC 开机后节点会自动启动（约 30–60 秒）", 4500);
    setTimeout(() => hcRefreshPcWorkerStatus(false), 35000);
  } catch (e) {
    toast(`唤醒失败: ${e.message}`, 4000);
  }
}

async function hcOpenSnapModal() {
  if (!state.hc.searchRunning) hcSetSnapBtnState("快照", false);
  const modal = $("hcSnapModal");
  const listEl = $("hcSnapList");
  const sumEl = $("hcSnapSummary");
  if (!modal || !listEl || !sumEl) return;
  modal.classList.remove("hidden");
  sumEl.textContent = "加载中...";
  listEl.innerHTML = "";
  const close = () => modal.classList.add("hidden");
  if ($("hcSnapCloseBtn")) $("hcSnapCloseBtn").onclick = close;
  modal.onclick = (e) => { if (e.target === modal) close(); };
  if ($("hcSnapClearAllBtn")) {
    $("hcSnapClearAllBtn").onclick = async () => {
      if (!confirm("确定清空全部已保存的搜索快照吗？")) return;
      try {
        await api(`${HC_API}/search/snapshots`, { method: "DELETE" });
        hcClearSearchSnapshot();
        toast("已清空全部搜索快照");
        hcOpenSnapModal();
      } catch (e) { toast(`清空失败: ${e.message}`, 4000); }
    };
  }
  try {
    const r = await api(`${HC_API}/search/snapshots`);
    const arr = r.snapshots || [];
    sumEl.textContent = `共 ${r.count || 0} 条快照 · 占用约 ${r.total_size_kb || 0} KB（保存在 NAS 数据库，可永久保留）`;
    if (!arr.length) {
      listEl.innerHTML = `<div class="muted" style="padding:18px 0;text-align:center;">暂无搜索快照，执行一次搜索后会自动保存到这里</div>`;
      return;
    }
    for (const s of arr) {
      const row = document.createElement("div");
      row.style.cssText = "display:flex;justify-content:space-between;align-items:center;gap:8px;padding:10px 12px;border:1px solid rgba(148,163,184,.18);border-radius:10px;background:rgba(15,23,42,.55);cursor:pointer;flex-wrap:wrap;";
      const d = new Date(Number(s.updated_at || 0) * 1000);
      const ts = `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
      const info = document.createElement("div");
      info.style.cssText = "flex:1 1 260px;min-width:0;";
      info.innerHTML = `<div style="font-weight:600;color:#f1f5f9;">${esc(s.keyword)} <span class="muted" style="font-weight:400;font-size:12px;">· ${esc(s.scope_label || s.scope)}</span></div>`
        + `<div class="muted" style="font-size:12px;margin-top:2px;">命中 ${s.item_count} 条${s.filtered_low ? `（过滤 ${s.filtered_low}）` : ""} · ${ts} · ${s.size_kb} KB</div>`;
      const ops = document.createElement("div");
      ops.className = "row-gap";
      ops.style.gap = "6px";
      const modeSel = document.createElement("select");
      modeSel.style.cssText = "padding:2px 6px;font-size:12px;";
      modeSel.title = "选择该快照查看时的匹配度";
      modeSel.innerHTML = `<option value="exact">仅完整匹配</option><option value="rel">隐藏低相关</option><option value="all">显示全部</option>`;
      modeSel.value = hcGetDefaultRelMode();
      modeSel.onclick = (e) => e.stopPropagation();
      modeSel.onchange = (e) => { e.stopPropagation(); hcLoadSnapshotById(s.id, modeSel.value); };
      const btnView = document.createElement("button");
      btnView.className = "btn btn-primary"; btnView.style.cssText = "padding:3px 10px;font-size:12px;"; btnView.textContent = "查看";
      btnView.onclick = (e) => { e.stopPropagation(); hcLoadSnapshotById(s.id, modeSel.value); };
      const btnRe = document.createElement("button");
      btnRe.className = "btn btn-ghost"; btnRe.style.cssText = "padding:3px 8px;font-size:12px;"; btnRe.textContent = "重搜";
      btnRe.onclick = (e) => {
        e.stopPropagation();
        close();
        if ($("hcSearchKw")) $("hcSearchKw").value = s.keyword || "";
        if ($("hcSearchScope")) $("hcSearchScope").value = s.scope || "all";
        hcSearch(modeSel.value, true);
      };
      const btnDel = document.createElement("button");
      btnDel.className = "btn btn-ghost"; btnDel.style.cssText = "padding:3px 8px;font-size:12px;color:#f87171;"; btnDel.textContent = "删除";
      btnDel.onclick = async (e) => {
        e.stopPropagation();
        try {
          await api(`${HC_API}/search/snapshots/${s.id}`, { method: "DELETE" });
          row.remove();
          toast("已删除该快照");
          hcOpenSnapModal();
        } catch (err) { toast(`删除失败: ${err.message}`, 4000); }
      };
      ops.append(modeSel, btnView, btnRe, btnDel);
      row.append(info, ops);
      row.onclick = () => hcLoadSnapshotById(s.id, modeSel.value);
      listEl.appendChild(row);
    }
  } catch (e) {
    sumEl.textContent = `加载失败: ${e.message}`;
  }
}

function hcCleanSearchTitle(raw) {
  let s = String(raw || "").trim();
  if (!s) return "";
  // 去掉括号内的营销/预售/清晰度标签
  const noParen = s.replace(/[（\(\[【][^）\)\]】]*(?:预售|火爆|抢先|完结|更新|全\d+集|高清|蓝光|4K|1080P?|HD|国语|中字|未删减|纯净|完整|合集)[^）\)\]】]*[）\)\]】]/gi, " ").trim();
  if (noParen.length >= 2) s = noParen;
  // 去掉尾部季/部后缀，保留核心剧名
  const noSeason = s
    .replace(/\s*(?:第\s*[零〇一二两三四五六七八九十百\d]+\s*[季部]|Season\s*\d+|\bS\d{1,2}\b).*$/i, "")
    .replace(/\s*(?:[1-9]|[12]\d|30)\s*[:：\-—·].*$/, "")
    .trim();
  if (noSeason.length >= 2) s = noSeason;
  // 去掉结尾多余标点
  s = s.replace(/[\s·\-_:：!！?？，,。]+$/g, "").trim();
  return s || String(raw || "").trim();
}

function hcSetSearchRunningBtns(running, paused = false) {
  const pBtn = $("hcSearchPauseBtn");
  const sBtn = $("hcSearchStopBtn");
  if (pBtn) {
    pBtn.classList.toggle("hidden", !running);
    pBtn.textContent = paused ? "继续" : "暂停";
    pBtn.title = paused ? "继续接收并展示搜索结果" : "暂停接收搜索结果";
  }
  if (sBtn) sBtn.classList.toggle("hidden", !running);
}

function hcWaitSearchResume() {
  if (!state.hc.searchPaused) return Promise.resolve();
  return new Promise((resolve) => {
    const prev = state.hc.searchPauseResolver;
    state.hc.searchPauseResolver = () => {
      if (prev) prev();
      resolve();
    };
  });
}

function hcResumeSearchWaiter() {
  state.hc.searchPaused = false;
  const r = state.hc.searchPauseResolver;
  state.hc.searchPauseResolver = null;
  if (r) r();
}

function hcTogglePauseSearch() {
  if (!state.hc.searchRunning) return;
  if (state.hc.searchPaused) {
    hcResumeSearchWaiter();
    hcSetSearchRunningBtns(true, false);
    const progEl = $("hcSearchProgText");
    if (progEl) {
      const base = String(progEl.dataset.baseText || progEl.textContent || "").replace(/\s*·\s*已暂停$/, "");
      progEl.dataset.baseText = base;
      progEl.textContent = base;
    }
    toast("已继续搜索");
  } else {
    state.hc.searchPaused = true;
    hcSetSearchRunningBtns(true, true);
    const progEl = $("hcSearchProgText");
    if (progEl) {
      const base = String(progEl.dataset.baseText || progEl.textContent || "").replace(/\s*·\s*已暂停$/, "");
      progEl.dataset.baseText = base;
      progEl.textContent = `${base} · 已暂停`;
    }
    toast("已暂停搜索，点击「继续」恢复");
  }
}

function hcStopSearch() {
  if (!state.hc.searchRunning && !state.hc.abort) return;
  state.hc.searchStoppedByUser = true;
  hcResumeSearchWaiter();
  if (state.hc.abort) state.hc.abort.abort();
}

function hcCopyTitleToSearch(rawTitle) {
  const kw = hcCleanSearchTitle(rawTitle);
  if (!kw) return toast("无法提取标题");
  const kwEl = $("hcSearchKw");
  if (kwEl) {
    kwEl.value = kw;
    if (typeof kwEl.scrollIntoView === "function") {
      kwEl.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    kwEl.focus();
  }
  toast(`已将标题填入搜索栏：${kw}`);
}

function hcQuickSearchTitle(rawTitle) {
  const kw = hcCleanSearchTitle(rawTitle);
  if (!kw) return toast("无法提取搜索关键词");
  const kwEl = $("hcSearchKw");
  const scopeEl = $("hcSearchScope");
  if (kwEl) kwEl.value = kw;
  if (scopeEl) scopeEl.value = "all";
  if (kwEl && typeof kwEl.scrollIntoView === "function") {
    kwEl.scrollIntoView({ behavior: "smooth", block: "center" });
  }
  toast(`正在全源搜索：${kw}`);
  hcSearch();
}

async function hcSearch(overrideMode, forceLive = false) {
  const kw = $("hcSearchKw").value.trim();
  if (!kw) return toast("请输入搜索关键词");
  const scope = $("hcSearchScope").value;
  let pids = [];
  if (scope === "single") { if (!state.hc.curPid) return toast("请先选择组件"); pids = [state.hc.curPid]; }
  else if (scope === "multi") { pids = Array.from(state.hc.multi); if (!pids.length) return toast("请先勾选组件"); }
  const filterEl = $("hcSearchRelFilter");
  const mode = (typeof overrideMode === "string" && (overrideMode === "exact" || overrideMode === "rel" || overrideMode === "all"))
    ? overrideMode
    : hcGetDefaultRelMode();
  hcSetDefaultRelMode(mode, false);
  // 搜索速度与匹配度无关（瓶颈在上游组件并发请求），统一按 min_score=0 拉回全量并打分保存，前端即时切换匹配度无需重搜
  const minScore = 0;
  // 非强制实时搜索时，优先命中后端已保存的同条件快照（秒开，优先完整快照）
  if (!forceLive) {
    try {
      const r = await api(`${HC_API}/search/snapshots`);
      const pKey = pids.slice().sort().join(",");
      const candidates = (r.snapshots || []).filter((s) =>
        String(s.keyword || "").trim().toLowerCase() === kw.toLowerCase()
        && s.scope === scope
        && (s.provider_ids || []).slice().sort().join(",") === pKey
      );
      const match = candidates.find((s) => Number(s.min_score ?? 40) === 0) || candidates[0];
      if (match) {
        const ok = await hcLoadSnapshotById(match.id, mode);
        if (ok) return;
      }
    } catch {}
  }
  const rb = $("hcResearchBtn");
  if (rb) rb.classList.add("hidden");
  if ($("hcBackToSearchBtn")) $("hcBackToSearchBtn").classList.add("hidden");
  state.hc.lastBgSearchDone = false;
  hcSetSnapBtnState("快照", false);
  if (state.hc.abort) {
    hcResumeSearchWaiter();
    state.hc.abort.abort();
  }
  const myAbort = new AbortController();
  state.hc.abort = myAbort;
  state.hc.searchRunning = true;
  state.hc.searchPaused = false;
  state.hc.searchPauseResolver = null;
  state.hc.searchStoppedByUser = false;
  hcSetSearchRunningBtns(true, false);
  state.hc.items = []; state.hc.searchRawItems = []; state.hc.searchFilteredLow = 0; state.hc.searchMode = true;
  state.hc.selected.clear();
  $("hcGrid").innerHTML = "";
  $("hcExitSearchBtn").classList.remove("hidden");
  $("hcRangeControls").classList.add("hidden");
  $("hcPager").classList.add("hidden");
  $("hcSearchProg").classList.remove("hidden");
  $("hcSearchProgFill").style.width = "0%";
  if (filterEl) {
    filterEl.onchange = () => {
      const next = filterEl.value;
      hcSetDefaultRelMode(next, true);
      hcApplySearchView();
    };
  }
  state.hc.lastSearchMinScore = minScore;
  let found = 0, errs = 0, filteredLow = 0, totalProvs = 0, doneProvs = 0;
  try {
    const resp = await fetch(`${HC_API}/search/stream`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ keyword: kw, scope, provider_ids: pids, page: 1, min_score: minScore }),
      signal: myAbort.signal,
    });
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "", lastRenderTs = 0, lastSaveTs = 0;
    while (true) {
      if (state.hc.searchPaused) await hcWaitSearchResume();
      if (myAbort.signal.aborted) break;
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split("\n"); buf = lines.pop() || "";
      for (const l of lines) {
        if (!l.trim()) continue;
        if (state.hc.searchPaused) await hcWaitSearchResume();
        if (myAbort.signal.aborted) break;
        // 若用户已切换至其他组件/分类：降低搜索优先级，主动让路给前台浏览/播放请求
        if (!state.hc.searchMode) {
          let waited = 0;
          while (Number(state.hc.fgBusy || 0) > 0 && waited < 4000 && !myAbort.signal.aborted) {
            await new Promise((res) => setTimeout(res, 150));
            waited += 150;
          }
          if (myAbort.signal.aborted) break;
          await new Promise((res) => setTimeout(res, 120));
        }
        const m = JSON.parse(l);
        if (m.type === "start") {
          totalProvs = m.total || 0;
          const startTxt = `并发搜索 ${m.total} 个组件...`;
          if (state.hc.searchMode) {
            $("hcSearchProgText").dataset.baseText = startTxt;
            $("hcSearchProgText").textContent = startTxt;
          } else {
            hcSetSnapBtnState(`快照 (0/${totalProvs})`, true);
            if ($("hcBackToSearchBtn")) {
              $("hcBackToSearchBtn").textContent = `返回搜索 (0/${totalProvs})`;
              $("hcBackToSearchBtn").classList.remove("hidden");
            }
          }
        } else if (m.type === "result") {
          doneProvs = Number(m.done || doneProvs);
          if (m.error) errs += 1;
          if (m.filtered_low_rel) filteredLow += Number(m.filtered_low_rel) || 0;
          if (m.items && m.items.length) {
            state.hc.searchRawItems.push(...m.items);
            found += m.items.length;
            const now = Date.now();
            if (state.hc.searchMode && now - lastRenderTs > 180) { hcApplySearchView(); lastRenderTs = now; }
            if (now - lastSaveTs > 600) {
              const fNoteS = filteredLow ? ` · 已过滤低相关 ${filteredLow} 条` : "";
              hcSaveSearchSnapshot({ keyword: kw, scope, provider_ids: pids, mode: filterEl ? filterEl.value : mode, min_score: minScore, found, filtered_low: filteredLow, total_provs: totalProvs, errs, status_text: `进度 ${m.done}/${m.total} · 命中 ${found} 条${fNoteS}` });
              lastSaveTs = now;
            }
          }
          const fNote = filteredLow ? ` · 已过滤低相关 ${filteredLow} 条` : "";
          const progTxt = `进度 ${m.done}/${m.total} · 命中 ${found} 条${fNote}` + (errs ? ` · 超时/异常 ${errs}` : "");
          if (state.hc.searchMode) {
            $("hcSearchProgFill").style.width = `${Math.round((m.done / Math.max(1, m.total)) * 100)}%`;
            $("hcSearchProgText").dataset.baseText = progTxt;
            $("hcSearchProgText").textContent = state.hc.searchPaused ? `${progTxt} · 已暂停` : progTxt;
          } else {
            hcSetSnapBtnState(`快照 (${m.done}/${m.total})`, true);
            if ($("hcBackToSearchBtn")) {
              $("hcBackToSearchBtn").textContent = `返回搜索 (${m.done}/${m.total})`;
              $("hcBackToSearchBtn").classList.remove("hidden");
            }
          }
        } else if (m.type === "done") {
          const fNote = filteredLow ? `（已过滤低相关 ${filteredLow} 条）` : "";
          const doneText = `搜索完成（${m.total} 个组件），命中 ${found} 条${fNote}`;
          if (found > 0) {
            hcSaveSearchSnapshot({ keyword: kw, scope, provider_ids: pids, mode: filterEl ? filterEl.value : mode, min_score: minScore, found, filtered_low: filteredLow, total_provs: m.total, errs, status_text: doneText });
          } else {
            hcClearSearchSnapshot();
          }
          if (state.hc.searchMode) {
            $("hcSearchProgText").dataset.baseText = doneText;
            $("hcSearchProgText").textContent = doneText;
            hcApplySearchView();
            if (rb) { rb.classList.remove("hidden"); rb.onclick = () => hcSearch(null, true); }
            if (!state.hc.items.length) $("hcGrid").innerHTML = `<div class="muted">未找到相关影片（可切换「显示全部」查看低相关结果）</div>`;
          } else {
            // 非弹窗完成提示：高亮「快照」与「返回搜索」按钮，绝不打断当前浏览
            state.hc.lastBgSearchDone = true;
            hcSetSnapBtnState(`快照 (已完成·${found})`, true);
            const sb = $("hcSnapBtn");
            if (sb) sb.title = `后台搜索「${kw}」已完成（命中 ${found} 条），点击查看快照`;
            if ($("hcBackToSearchBtn")) {
              $("hcBackToSearchBtn").textContent = `返回搜索 (${found})`;
              $("hcBackToSearchBtn").classList.remove("hidden");
            }
          }
        }
      }
    }
    if (state.hc.searchStoppedByUser && state.hc.abort === myAbort) {
      const stopTxt = `已停止（进度 ${doneProvs}/${totalProvs || "?"} · 已保留 ${found} 条）`;
      $("hcSearchProgText").dataset.baseText = stopTxt;
      $("hcSearchProgText").textContent = stopTxt;
      hcApplySearchView();
      if (rb) { rb.classList.remove("hidden"); rb.onclick = () => hcSearch(null, true); }
      if (found > 0) {
        hcSaveSearchSnapshot({ keyword: kw, scope, provider_ids: pids, mode: filterEl ? filterEl.value : mode, min_score: minScore, found, filtered_low: filteredLow, total_provs: totalProvs, errs, status_text: stopTxt });
      }
      toast("已停止搜索，保留已找到的结果");
    }
  } catch (e) {
    if (e.name === "AbortError") {
      if (state.hc.searchStoppedByUser && state.hc.abort === myAbort) {
        const stopTxt = `已停止（进度 ${doneProvs}/${totalProvs || "?"} · 已保留 ${found} 条）`;
        $("hcSearchProgText").dataset.baseText = stopTxt;
        $("hcSearchProgText").textContent = stopTxt;
        hcApplySearchView();
        if (rb) { rb.classList.remove("hidden"); rb.onclick = () => hcSearch(null, true); }
        if (found > 0) {
          hcSaveSearchSnapshot({ keyword: kw, scope, provider_ids: pids, mode: filterEl ? filterEl.value : mode, min_score: minScore, found, filtered_low: filteredLow, total_provs: totalProvs, errs, status_text: stopTxt });
        }
        toast("已停止搜索，保留已找到的结果");
      }
    } else {
      if (state.hc.searchRawItems && state.hc.searchRawItems.length) {
        const msg = `连接中断（已保留已搜到的 ${state.hc.searchRawItems.length} 条结果）`;
        $("hcSearchProgText").textContent = msg;
        hcApplySearchView();
        hcSaveSearchSnapshot({ keyword: kw, scope, provider_ids: pids, mode: filterEl ? filterEl.value : mode, min_score: minScore, found, filtered_low: filteredLow, total_provs: totalProvs, errs, status_text: msg });
      } else {
        $("hcSearchProgText").textContent = `搜索失败: ${e.message}`;
      }
    }
  } finally {
    if (state.hc.abort === myAbort) {
      state.hc.searchRunning = false;
      state.hc.searchPaused = false;
      state.hc.searchPauseResolver = null;
      hcSetSearchRunningBtns(false);
    }
  }
}

// ---------- Gallery-DL ----------
async function gdlLoadState() {
  try {
    const s = await api(`${GDL_API}/state`);
    $("gdlCookieMsg").textContent = s.cookie.ok ? "就绪" : "异常";
    $("gdlCookieMsg").style.color = s.cookie.ok ? "var(--ok)" : "var(--err)";
    $("gdlCookieMsg").title = s.cookie.message;
    $("gdlStorage").textContent = `${s.storage.file_count} 个文件 / ${s.storage.size_text}`;
    $("gdlVersions").textContent = `gallery-dl ${s.versions.gallery_dl} · yt-dlp ${s.versions.yt_dlp}`;
    $("gdlInitCount").textContent = String(s.initialized_count);
    $("gdlLastSync").textContent = `上次: ${s.last_sync_at}`;
    $("gdlNextSync").textContent = s.next_sync_at;

    const subBox = $("gdlSubsList");
    subBox.innerHTML = s.subscriptions.length ? "" : `<div class="muted">暂无订阅监控源</div>`;
    for (const sub of s.subscriptions) {
      const row = document.createElement("div");
      row.className = "mini-row";
      row.innerHTML = `<div><strong>${esc(sub.label)}</strong> <span class="muted">${esc(sub.enabled ? "启用" : "暂停")} ${sub.last_member_count != null ? `· ${sub.last_member_count}位成员` : ""}</span><div class="muted">${esc(sub.url)}</div></div>`;
      const acts = document.createElement("div");
      acts.className = "row-gap";
      const tgl = document.createElement("button"); tgl.className = "btn btn-sm btn-ghost"; tgl.textContent = sub.enabled ? "暂停" : "启用";
      tgl.onclick = async () => { await api(`${GDL_API}/subscriptions/toggle`, { method: "POST", body: JSON.stringify({ id: sub.id }) }); gdlLoadState(); };
      const del = document.createElement("button"); del.className = "btn btn-sm btn-ghost"; del.textContent = "删除";
      del.onclick = async () => { await api(`${GDL_API}/subscriptions/delete`, { method: "POST", body: JSON.stringify({ id: sub.id }) }); gdlLoadState(); };
      acts.append(tgl, del); row.appendChild(acts); subBox.appendChild(row);
    }

    const qBox = $("gdlQueueView");
    qBox.innerHTML = "";
    if (s.current) {
      qBox.insertAdjacentHTML("beforeend", `<div class="mini-row" style="border:1px solid var(--primary)"><div><span class="status-tag st-downloading">执行中</span> <strong>${esc(s.current.label)}</strong> <span class="muted">${esc(s.current.url)}</span></div><button class="btn btn-sm btn-ghost" onclick="gdlCancel('${esc(s.current.id)}')">中止</button></div>`);
    }
    for (const p of s.pending) {
      qBox.insertAdjacentHTML("beforeend", `<div class="mini-row"><div><span class="status-tag st-queued">排队中</span> ${esc(p.label)} <span class="muted">${esc(p.url)}</span></div><button class="btn btn-sm btn-ghost" onclick="gdlCancel('${esc(p.id)}')">移出</button></div>`);
    }
    for (const h of s.history.slice(0, 15)) {
      const cls = h.status === "done" ? "st-completed" : h.status === "failed" ? "st-failed" : "st-canceled";
      qBox.insertAdjacentHTML("beforeend", `<div class="mini-row"><div><span class="status-tag ${cls}">${ST_LABEL[h.status] || h.status}</span> ${esc(h.label)} <span class="muted">${esc(h.note || "")}</span></div><span class="muted">${esc(h.finished_at || "")}</span></div>`);
    }
    if (!qBox.innerHTML) qBox.innerHTML = `<div class="muted">暂无任务</div>`;

    const lg = await api(`${GDL_API}/logs`);
    $("gdlLogs").textContent = formatLogsNewestFirst(lg.logs);
  } catch (e) { console.error(e); }
}

window.gdlCancel = async (id) => {
  await api(`${GDL_API}/queue/cancel`, { method: "POST", body: JSON.stringify({ id }) });
  gdlLoadState();
};

// ---------- Douyin / TikTok ----------
async function dyLoadState() {
  try {
    const s = await api(`${DY_API}/state`);
    $("dyCookieMsg").textContent = s.cookie.ok ? "已配置" : "未配置";
    $("dyCookieMsg").style.color = s.cookie.ok ? "var(--ok)" : "var(--warn)";
    $("dyCookieMsg").title = s.cookie.message;
    $("dyStorage").textContent = `${s.storage.file_count} 个文件 / ${s.storage.size_text}`;
    $("dyBackendMsg").textContent = s.backend.ok ? "TikTokDownloader 在线" : `后端异常: ${s.backend.message}`;
    $("dyInitCount").textContent = `${s.initialized_count} 位 · 已下 ${s.downloaded_total || 0}`;
    $("dyLastSync").textContent = `上次: ${s.last_sync_at}`;
    $("dyNextSync").textContent = s.next_sync_at;

    const subBox = $("dySubsList");
    subBox.innerHTML = s.subscriptions.length ? "" : `<div class="muted">暂无订阅监控博主</div>`;
    for (const sub of s.subscriptions) {
      const row = document.createElement("div");
      row.className = "mini-row";
      row.innerHTML = `<div><strong>${esc(sub.label)}</strong> <span class="muted">${esc(sub.enabled ? "启用" : "暂停")} ${sub.last_count != null ? `· ${sub.last_count}部作品` : ""}</span><div class="muted">${esc(sub.url)}</div></div>`;
      const acts = document.createElement("div");
      acts.className = "row-gap";
      const tgl = document.createElement("button"); tgl.className = "btn btn-sm btn-ghost"; tgl.textContent = sub.enabled ? "暂停" : "启用";
      tgl.onclick = async () => { await api(`${DY_API}/subscriptions/toggle`, { method: "POST", body: JSON.stringify({ id: sub.id }) }); dyLoadState(); };
      const del = document.createElement("button"); del.className = "btn btn-sm btn-ghost"; del.textContent = "删除";
      del.onclick = async () => { await api(`${DY_API}/subscriptions/delete`, { method: "POST", body: JSON.stringify({ id: sub.id }) }); dyLoadState(); };
      acts.append(tgl, del); row.appendChild(acts); subBox.appendChild(row);
    }

    const qBox = $("dyQueueView");
    qBox.innerHTML = "";
    if (s.current) {
      qBox.insertAdjacentHTML("beforeend", `<div class="mini-row" style="border:1px solid var(--primary)"><div><span class="status-tag st-downloading">执行中 ${Number(s.current.progress || 0).toFixed(0)}%</span> <strong>${esc(s.current.label)}</strong> <span class="muted">${esc(s.current.note || s.current.url)}</span></div><button class="btn btn-sm btn-ghost" onclick="dyCancel('${esc(s.current.id)}')">中止</button></div>`);
    }
    for (const p of s.pending) {
      qBox.insertAdjacentHTML("beforeend", `<div class="mini-row"><div><span class="status-tag st-queued">排队中</span> ${esc(p.label)} <span class="muted">${esc(p.url)}</span></div><button class="btn btn-sm btn-ghost" onclick="dyCancel('${esc(p.id)}')">移出</button></div>`);
    }
    for (const h of s.history.slice(0, 15)) {
      const cls = h.status === "done" ? "st-completed" : h.status === "failed" ? "st-failed" : "st-canceled";
      qBox.insertAdjacentHTML("beforeend", `<div class="mini-row"><div><span class="status-tag ${cls}">${ST_LABEL[h.status] || h.status}</span> ${esc(h.label)} <span class="muted">${esc(h.note || "")}</span></div><span class="muted">${esc(h.finished_at || "")}</span></div>`);
    }
    if (!qBox.innerHTML) qBox.innerHTML = `<div class="muted">暂无任务</div>`;

    const lg = await api(`${DY_API}/logs`);
    $("dyLogs").textContent = formatLogsNewestFirst(lg.logs);
  } catch (e) { console.error(e); }
}

window.dyCancel = async (id) => {
  await api(`${DY_API}/queue/cancel`, { method: "POST", body: JSON.stringify({ id }) });
  dyLoadState();
};

// ---------- Generic ----------
async function genLoadTasks() {
  const d = await api(`${GEN_API}/tasks`);
  const box = $("genTaskList");
  if (!d.tasks.length) { box.innerHTML = `<div class="muted">暂无测试任务</div>`; return; }
  box.innerHTML = "";
  for (const t of d.tasks) {
    const pct = Math.max(0, Math.min(100, Number(t.progress || 0)));
    const card = document.createElement("div");
    card.className = "task-card";
    card.innerHTML = `
      <div class="row-between"><strong>[${esc(t.engine_used || t.mode)}] ${esc(t.title)}</strong><span class="status-tag st-${t.status}">${ST_LABEL[t.status] || t.status} ${pct.toFixed(1)}%</span></div>
      <div class="task-bar"><div class="task-bar-fill ${t.status === "completed" ? "done" : t.status === "failed" ? "fail" : ""}" style="width:${pct}%"></div></div>
      <div class="row-between muted"><span>${esc(t.speed || "")} ${fmtSize(t.file_size)} ${esc(t.file_path || "")}</span><div class="row-gap"></div></div>
      ${t.error_msg ? `<div class="task-err">${esc(t.error_msg)}</div>` : ""}
      ${t.log_tail && t.status !== "completed" ? `<div class="task-log">${esc(t.log_tail)}</div>` : ""}`;
    const acts = card.querySelector(".row-gap");
    if (t.status === "queued" || t.status === "downloading") {
      const b = document.createElement("button"); b.className = "btn btn-sm btn-ghost"; b.textContent = "取消";
      b.onclick = async () => { await api(`${GEN_API}/tasks/${t.id}/cancel`, { method: "POST" }); genLoadTasks(); };
      acts.appendChild(b);
    }
    if (t.status === "failed" || t.status === "canceled") {
      const b = document.createElement("button"); b.className = "btn btn-sm btn-secondary"; b.textContent = "重试";
      b.onclick = async () => { await api(`${GEN_API}/tasks/${t.id}/retry`, { method: "POST" }); genLoadTasks(); };
      acts.appendChild(b);
    }
    const del = document.createElement("button"); del.className = "btn btn-sm btn-ghost"; del.textContent = "移除";
    del.onclick = async () => { await api(`${GEN_API}/tasks/${t.id}`, { method: "DELETE" }); genLoadTasks(); };
    acts.appendChild(del);
    box.appendChild(card);
  }
}

// ---------- Unified Queue ----------
function fmtUnixTime(ts) {
  const n = Number(ts || 0);
  if (!n || Number.isNaN(n)) return "";
  const d = new Date(n > 1e11 ? n : n * 1000);
  if (Number.isNaN(d.getTime())) return "";
  const pad = (v) => String(v).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

async function uqLoad() {
  const d = await api(`/api/tasks/unified?engine=${$("uqEngine").value}&status=${$("uqStatus").value}`);
  const box = $("uqList");
  if (!d.tasks.length) { box.innerHTML = `<div class="muted">暂无任务</div>`; return; }
  box.innerHTML = "";
  for (const t of d.tasks) {
    const pct = Math.max(0, Math.min(100, Number(t.progress || 0)));
    const addedStr = fmtUnixTime(t.created_at || t.updated_at);
    const timeTag = addedStr ? `<span class="muted" style="font-size:12px;margin-right:8px;">添加: ${esc(addedStr)}</span>` : "";
    const hasPlay = t.status === "completed" && Boolean(t.file_path);
    const card = document.createElement("div");
    card.className = "task-card";
    card.innerHTML = `
      <div class="row-between"><div><span class="tag-mini tag-proxy" style="margin:0 6px 0 0">${esc(t.engine_title)}</span><strong>${esc(t.title)}</strong></div><div style="white-space:nowrap;display:inline-flex;align-items:center;gap:6px;">${timeTag}<span class="status-tag st-${t.status}">${ST_LABEL[t.status] || t.status} ${pct.toFixed(1)}%</span></div></div>
      <div class="task-bar"><div class="task-bar-fill ${t.status === "completed" ? "done" : t.status === "failed" ? "fail" : ""}" style="width:${pct}%"></div></div>
      <div class="row-between muted"><span>${esc(t.speed || "")}</span><span style="word-break:break-all;">${esc(t.file_path || "")}</span></div>
      ${t.error_msg ? `<div class="task-err">${esc(t.error_msg)}</div>` : ""}`;
    if (hasPlay || t.engine_id === "happy_capy") {
      const badgeWrap = card.querySelector(".row-between > div:last-child");
      if (badgeWrap) {
        if (hasPlay) {
          const pb = document.createElement("button");
          pb.type = "button";
          pb.className = "btn btn-primary btn-sm";
          pb.style.padding = "3px 9px";
          pb.textContent = "播放";
          pb.onclick = () => mvOpenByAbsPath(t.file_path, t.title);
          badgeWrap.appendChild(pb);
        }
        if (t.engine_id === "happy_capy" && (t.status === "failed" || t.status === "canceled")) {
          const rb = document.createElement("button");
          rb.type = "button";
          rb.className = "btn btn-secondary btn-sm";
          rb.style.padding = "3px 9px";
          rb.textContent = "重试";
          rb.title = "重新入队下载（自动跳过已下载集）";
          rb.onclick = async () => {
            rb.disabled = true;
            try {
              await api(`${HC_API}/tasks/${t.task_id}/retry`, { method: "POST" });
              toast("已重新加入下载队列（将自动跳过已下载集）");
              uqLoad();
              refreshHealth();
            } catch (e) {
              toast(`重试失败: ${e.message}`, 4000);
              rb.disabled = false;
            }
          };
          badgeWrap.appendChild(rb);

          const sb = document.createElement("button");
          sb.type = "button";
          sb.className = "btn btn-warn btn-sm";
          sb.style.padding = "3px 9px";
          sb.textContent = "换源";
          sb.title = "在其他组件搜索同名剧并换源重试";
          sb.onclick = () => uqOpenSourcesModal(t, false);
          badgeWrap.appendChild(sb);
        }
        if (t.engine_id === "happy_capy") {
          const db = document.createElement("button");
          db.type = "button";
          db.className = "btn btn-ghost btn-sm";
          db.style.cssText = "padding:3px 9px;color:#f87171;";
          db.textContent = "删除";
          db.title = "删除任务记录（可选同时删除文件夹）";
          db.onclick = () => uqOpenDeleteModal(t);
          badgeWrap.appendChild(db);
        }
      }
    }
    box.appendChild(card);
  }
}

async function uqOpenSourcesModal(task, force = false) {
  const modal = $("uqSourcesModal");
  const titleEl = $("uqSrcTitle");
  const metaEl = $("uqSrcMeta");
  const listEl = $("uqSrcList");
  const refBtn = $("uqSrcRefreshBtn");
  if (!modal || !listEl) return;

  modal.classList.remove("hidden");
  titleEl.textContent = `换源：${task.title || ""}`;
  metaEl.textContent = force ? "强制重新搜索中..." : "正在检索其他组件同名源...";
  listEl.innerHTML = `<div class="muted" style="padding:18px 8px;text-align:center;">正在并发搜索其他健康组件，请稍候...</div>`;
  const close = () => modal.classList.add("hidden");
  if ($("uqSrcCloseBtn")) $("uqSrcCloseBtn").onclick = close;
  modal.onclick = (e) => { if (e.target === modal) close(); };
  if (refBtn) {
    refBtn.disabled = true;
    refBtn.onclick = () => uqOpenSourcesModal(task, true);
  }

  try {
    const r = await api(`${HC_API}/tasks/${task.task_id}/sources?force=${force ? "true" : "false"}`);
    const sources = Array.isArray(r.sources) ? r.sources : [];
    metaEl.textContent = `找到 ${sources.length} 个候选源${r.cached ? "（缓存）" : ""}`;
    if (!sources.length) {
      listEl.innerHTML = `<div class="muted" style="padding:20px 8px;text-align:center;">暂未在其他组件中找到同名剧，可点击「刷新源」重试</div>`;
      return;
    }
    listEl.innerHTML = sources.map((s, i) => {
      const cover = s.poster_url
        ? `${HC_API}/cover?pid=${encodeURIComponent(s.provider_id)}&url=${encodeURIComponent(s.poster_url)}`
        : "";
      const imgHtml = cover
        ? `<img class="uq-src-cover" src="${esc(cover)}" loading="lazy" alt="" style="width:68px;height:90px;object-fit:cover;border-radius:6px;flex:0 0 auto;background:#0b0f16;" onerror="this.style.display='none'" />`
        : `<div class="uq-src-cover" style="width:68px;height:90px;border-radius:6px;flex:0 0 auto;background:#0f172a;display:flex;align-items:center;justify-content:center;color:#64748b;font-size:11px;">无封面</div>`;
      const desc = s.description ? `<div class="muted" style="font-size:12px;line-height:1.4;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;">${esc(s.description)}</div>` : "";
      return `
        <div class="uq-src-card" style="display:flex;align-items:center;gap:12px;padding:8px 10px;border-radius:10px;background:rgba(30,41,59,.55);border:1px solid rgba(148,163,184,.18);">
          ${imgHtml}
          <div style="flex:1;min-width:0;display:flex;flex-direction:column;gap:4px;">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
              <span class="tag-mini tag-proxy" style="margin:0;">${esc(s.provider_title || s.provider_id)}</span>
              ${s.remark ? `<span class="muted" style="font-size:11.5px;">${esc(s.remark)}</span>` : ""}
            </div>
            <strong style="font-size:13.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc(s.title)}">${esc(s.title)}</strong>
            ${desc}
          </div>
          <button type="button" class="btn btn-primary btn-sm" data-uq-sw="${i}" style="flex:0 0 auto;white-space:nowrap;">用此源重试</button>
        </div>
      `;
    }).join("");

    listEl.querySelectorAll("[data-uq-sw]").forEach((btn) => {
      btn.onclick = async () => {
        const s = sources[Number(btn.dataset.uqSw)];
        if (!s) return;
        btn.disabled = true;
        btn.textContent = "入队中...";
        try {
          await api(`${HC_API}/tasks/${task.task_id}/switch_source`, {
            method: "POST",
            body: JSON.stringify({
              provider_id: s.provider_id,
              provider_title: s.provider_title || s.provider_id,
              item_id: s.item_id,
              title: s.title,
              poster_url: s.poster_url || "",
              remark: s.remark || "",
            }),
          });
          toast(`已使用「${s.provider_title}」重新入队下载`);
          close();
          uqLoad();
          refreshHealth();
        } catch (e) {
          toast(`换源失败: ${e.message}`, 4000);
          btn.disabled = false;
          btn.textContent = "用此源重试";
        }
      };
    });
  } catch (e) {
    metaEl.textContent = "检索失败";
    listEl.innerHTML = `<div class="muted" style="padding:18px 8px;text-align:center;color:#f87171;">获取候选源失败：${esc(e.message || e)}</div>`;
  } finally {
    if (refBtn) refBtn.disabled = false;
  }
}

function uqOpenDeleteModal(task) {
  const modal = $("uqDeleteModal");
  const desc = $("uqDelDesc");
  const recBtn = $("uqDelRecordBtn");
  const fileBtn = $("uqDelFilesBtn");
  if (!modal) return;
  modal.classList.remove("hidden");
  const fp = task.file_path ? `<div style="margin-top:6px;word-break:break-all;font-size:12px;color:#94a3b8;">目录：${esc(task.file_path)}</div>` : "";
  desc.innerHTML = `确定删除任务 <strong>${esc(task.title || "")}</strong> 吗？${fp}`;
  const close = () => modal.classList.add("hidden");
  if ($("uqDelCloseBtn")) $("uqDelCloseBtn").onclick = close;
  if ($("uqDelCancelBtn")) $("uqDelCancelBtn").onclick = close;
  modal.onclick = (e) => { if (e.target === modal) close(); };
  if (fileBtn) fileBtn.style.display = task.file_path ? "" : "none";

  const doDel = async (delFiles) => {
    if (recBtn) recBtn.disabled = true;
    if (fileBtn) fileBtn.disabled = true;
    try {
      const r = await api(`${HC_API}/tasks/${task.task_id}?delete_files=${delFiles ? "true" : "false"}`, { method: "DELETE" });
      if (delFiles) {
        toast(r.deleted_files ? "已删除记录与对应文件夹" : `记录已删（文件夹未删：${r.reason || "不存在或受保护"}）`, 3800);
      } else {
        toast("已删除任务记录");
      }
      close();
      uqLoad();
      refreshHealth();
    } catch (e) {
      toast(`删除失败: ${e.message}`, 4000);
    } finally {
      if (recBtn) recBtn.disabled = false;
      if (fileBtn) fileBtn.disabled = false;
    }
  };
  if (recBtn) recBtn.onclick = () => doDel(false);
  if (fileBtn) fileBtn.onclick = () => doDel(true);
}

// ---------- Settings & Health ----------
async function refreshHealth() {
  try {
    const h = await api("/api/health");
    $("diskInfo").textContent = h.disk_redline_paused
      ? `Movie3 剩余: ${h.free_gb} GB（低于红线 ${h.global_min_free_gb}G 已暂停）`
      : `Movie3 剩余: ${h.free_gb} GB`;
    $("diskInfo").style.color = h.disk_redline_paused ? "var(--warn)" : "";
    $("globalBadge").textContent = String(h.active_total || 0);
    if (h.version && $("appVersion")) $("appVersion").textContent = `v${h.version}`;
  } catch {}
}

async function loadSettings() {
  const s = await api("/api/settings");
  state.settings = s;
  $("hcWidgetsUrl").value = s.hc_widgets_url;
  $("setProxyUrl").value = s.proxy_url;
  $("setHcWidgets").value = s.hc_widgets_url;
  $("setHcConc").value = s.hc_max_concurrent;
  $("setHcThreads").value = s.hc_segment_threads;
  $("setHcSearchConc").value = s.hc_search_concurrency;
  $("setHcSearchTimeout").value = s.hc_search_timeout_sec;
  $("setHcBatchLimit").value = s.hc_batch_soft_limit;
  if ($("setGlobalMinFreeGb")) {
    $("setGlobalMinFreeGb").value = s.global_min_free_gb !== undefined ? s.global_min_free_gb : (s.hc_min_free_gb !== undefined ? s.hc_min_free_gb : 100);
  }
  $("setHcFolder").value = s.hc_folder_template;
  if ($("setHcPcTranscodeEnabled")) $("setHcPcTranscodeEnabled").checked = s.hc_pc_transcode_enabled !== false;
  if ($("setHcPcTranscodeUrl")) $("setHcPcTranscodeUrl").value = s.hc_pc_transcode_url || "";
  if ($("setHcPcTranscodeToken")) $("setHcPcTranscodeToken").value = s.hc_pc_transcode_token || "";
  if ($("setHcPcWolMac")) $("setHcPcWolMac").value = s.hc_pc_wol_mac || "";
  if ($("setHcPcWolBroadcast")) $("setHcPcWolBroadcast").value = s.hc_pc_wol_broadcast || "255.255.255.255";
  $("setGenConc").value = s.generic_max_concurrent;
  $("setGenSubdir").value = s.generic_subdir;
  $("genSubdir").value = s.generic_subdir;
  $("genProxy").checked = Boolean(s.generic_default_proxy);
  $("setCookieCloudUrl").value = s.cookiecloud_url || "";
  $("setCookieCloudUuid").value = s.cookiecloud_uuid || "";
  $("setCookieCloudAutoSync").checked = Boolean(s.cookiecloud_auto_sync !== false);
  $("setCookieCloudPassword").value = "";
  $("setCookieCloudPassword").placeholder = s.cookiecloud_has_password
    ? "已加密保存（留空则保持原密码，输入新值可覆盖）"
    : "输入端对端加密密码（保存后脱敏隐藏）";
  $("cookieCloudPwdStatus").textContent = s.cookiecloud_has_password
    ? "密码已配置（界面不回显明文）"
    : "尚未配置端对端加密密码";
  $("setEmbyNfo").checked = Boolean(s.emby_nfo_enabled);
  $("setIngestToken").value = s.ingest_token || "";
  $("setPodcastOutputMode").value = s.podcast_output_mode || "audiobooks";
  $("setTgApiId").value = s.tg_api_id || "";
  $("setTgApiHash").value = "";
  $("setTgApiHash").placeholder = s.tg_has_api_hash
    ? "已保存（留空则保持原值，输入新值可覆盖）"
    : "输入 api_hash（保存后脱敏隐藏）";
  $("tgHashStatus").textContent = s.tg_has_api_hash ? "API Hash 已配置（脱敏）" : "尚未配置 API Hash";
}

function renderSubsAndQueue(apiBase, subBoxId, qBoxId, logBoxId, subCountId, lastSyncId, nextSyncId, cancelFnName, s, logsText) {
  $(subCountId).textContent = String((s.subscriptions || []).length);
  $(lastSyncId).textContent = `上次: ${s.last_sync_at || "--"}`;
  $(nextSyncId).textContent = s.next_sync_at || "--";

  const subBox = $(subBoxId);
  subBox.innerHTML = s.subscriptions && s.subscriptions.length ? "" : `<div class="muted">暂无订阅源</div>`;
  for (const sub of (s.subscriptions || [])) {
    const row = document.createElement("div");
    row.className = "mini-row";
    const tag = sub.media_filter ? ` · ${sub.media_filter}` : (sub.platform ? ` · ${sub.platform}` : "");
    row.innerHTML = `<div><strong>${esc(sub.label)}</strong> <span class="muted">${sub.enabled ? "启用" : "暂停"}${esc(tag)}</span><div class="muted">${esc(sub.url)}</div></div>`;
    const acts = document.createElement("div");
    acts.className = "row-gap";
    const tgl = document.createElement("button"); tgl.className = "btn btn-sm btn-ghost"; tgl.textContent = sub.enabled ? "暂停" : "启用";
    tgl.onclick = async () => { await api(`${apiBase}/subscriptions/toggle`, { method: "POST", body: JSON.stringify({ id: sub.id }) }); loadSimpleTab(apiBase); };
    const del = document.createElement("button"); del.className = "btn btn-sm btn-ghost"; del.textContent = "删除";
    del.onclick = async () => { await api(`${apiBase}/subscriptions/delete`, { method: "POST", body: JSON.stringify({ id: sub.id }) }); loadSimpleTab(apiBase); };
    acts.append(tgl, del); row.appendChild(acts); subBox.appendChild(row);
  }

  const qBox = $(qBoxId);
  qBox.innerHTML = "";
  if (s.current) {
    qBox.insertAdjacentHTML("beforeend", `<div class="mini-row" style="border:1px solid var(--primary)"><div><span class="status-tag st-downloading">执行中 ${Number(s.current.progress || 0).toFixed(0)}%</span> <strong>${esc(s.current.label)}</strong> <span class="muted">${esc(s.current.note || s.current.url)}</span></div><button class="btn btn-sm btn-ghost" onclick="${cancelFnName}('${esc(s.current.id)}')">中止</button></div>`);
  }
  for (const p of (s.pending || [])) {
    qBox.insertAdjacentHTML("beforeend", `<div class="mini-row"><div><span class="status-tag st-queued">排队中</span> ${esc(p.label)} <span class="muted">${esc(p.note || p.url)}</span></div><button class="btn btn-sm btn-ghost" onclick="${cancelFnName}('${esc(p.id)}')">移出</button></div>`);
  }
  for (const h of (s.history || []).slice(0, 15)) {
    const cls = h.status === "done" ? "st-completed" : h.status === "failed" ? "st-failed" : "st-canceled";
    qBox.insertAdjacentHTML("beforeend", `<div class="mini-row"><div><span class="status-tag ${cls}">${ST_LABEL[h.status] || h.status}</span> ${esc(h.label)} <span class="muted">${esc(h.note || "")}</span></div><span class="muted">${esc(h.finished_at || "")}</span></div>`);
  }
  if (!qBox.innerHTML) qBox.innerHTML = `<div class="muted">暂无任务</div>`;
  $(logBoxId).textContent = formatLogsNewestFirst(logsText);
}

async function vsLoadState() {
  try {
    const [s, lg] = await Promise.all([api(`${VS_API}/state`), api(`${VS_API}/logs`)]);
    $("vsCookieMsg").textContent = s.cookie.message || "--";
    $("vsCookieMsg").style.color = s.cookie.ok ? "var(--ok)" : "var(--warn)";
    $("vsStorage").textContent = `${s.storage.file_count} 个文件 / ${s.storage.size_text}`;
    renderSubsAndQueue(VS_API, "vsSubsList", "vsQueueView", "vsLogs", "vsSubCount", "vsLastSync", "vsNextSync", "vsCancel", s, lg.logs);
  } catch (e) { console.error(e); }
}

const vsSearchState = {
  items: [],
  filter: "all",
  page: 1,
  hasMore: false,
  loading: false,
  query: "",
  history: [],
  errors: {},
};
const VS_HIST_KEY = "md_vs_search_hist_v1";

function vsLoadSearchHistory() {
  try {
    const raw = JSON.parse(localStorage.getItem(VS_HIST_KEY) || "[]");
    if (Array.isArray(raw)) {
      vsSearchState.history = raw.map((x) => String(x || "").trim()).filter(Boolean).slice(0, 12);
    }
  } catch {}
  vsRenderSearchHistory();
}

function vsPushSearchHistory(kw) {
  const s = String(kw || "").trim();
  if (!s) return;
  vsSearchState.history = [s, ...vsSearchState.history.filter((x) => x !== s)].slice(0, 12);
  try { localStorage.setItem(VS_HIST_KEY, JSON.stringify(vsSearchState.history)); } catch {}
  vsRenderSearchHistory();
  scheduleSyncUiPrefsToServer({ fields: { vsSearchHistory: JSON.stringify(vsSearchState.history) } });
}

function vsRenderSearchHistory() {
  const box = $("vsSearchHistory");
  if (!box) return;
  const list = vsSearchState.history || [];
  if (!list.length) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  box.classList.remove("hidden");
  box.innerHTML = `<span class="muted">历史:</span>` + list.map(
    (kw) => `<button type="button" class="vs-history-chip" data-kw="${esc(kw)}" title="点击搜索">${esc(kw)}</button>`
  ).join("") + `<button type="button" class="link-btn" id="vsHistClearBtn" style="font-size:11.5px;margin-left:4px">清除</button>`;
  box.querySelectorAll(".vs-history-chip").forEach((btn) => {
    btn.onclick = () => {
      if ($("vsSearchKw")) $("vsSearchKw").value = btn.dataset.kw || "";
      vsRunSearch(1, false);
    };
  });
  const clr = $("vsHistClearBtn");
  if (clr) {
    clr.onclick = () => {
      vsSearchState.history = [];
      try { localStorage.removeItem(VS_HIST_KEY); } catch {}
      vsRenderSearchHistory();
      scheduleSyncUiPrefsToServer({ fields: { vsSearchHistory: "[]" } });
    };
  }
}

function vsCurrentOpts() {
  const pm = $("vsProxyMode") ? $("vsProxyMode").value : "auto";
  return {
    quality: $("vsQuality") ? $("vsQuality").value : "best",
    subtitles: $("vsSubs") ? Boolean($("vsSubs").checked) : true,
    limit: Number(($("vsLimit") && $("vsLimit").value) || 20),
    use_proxy: pm === "auto" ? null : (pm === "true"),
  };
}

function vsRenderSearchResults() {
  const panel = $("vsSearchPanel");
  const tabsEl = $("vsSearchTabs");
  const errEl = $("vsSearchErrors");
  const grid = $("vsSearchGrid");
  const moreWrap = $("vsSearchMoreWrap");
  const statusEl = $("vsSearchStatus");
  if (!panel || !grid) return;

  panel.classList.remove("hidden");
  const all = vsSearchState.items || [];
  const biliCnt = all.filter((x) => x.platform === "bilibili").length;
  const ytCnt = all.filter((x) => x.platform === "youtube").length;

  tabsEl.innerHTML = [
    ["all", `全部 (${all.length})`],
    ["bilibili", `B站 (${biliCnt})`],
    ["youtube", `YouTube (${ytCnt})`],
  ].map(([k, label]) =>
    `<button type="button" class="vs-filter-tab ${vsSearchState.filter === k ? "active" : ""}" data-pf="${k}">${label}</button>`
  ).join("");
  tabsEl.querySelectorAll(".vs-filter-tab").forEach((b) => {
    b.onclick = () => { vsSearchState.filter = b.dataset.pf || "all"; vsRenderSearchResults(); };
  });

  const errs = Object.entries(vsSearchState.errors || {}).filter(([, v]) => v);
  if (errs.length) {
    errEl.classList.remove("hidden");
    errEl.textContent = errs.map(([k, v]) => `${k === "bilibili" ? "B站" : "YouTube"}: ${v}`).join(" ｜ ");
  } else {
    errEl.classList.add("hidden");
    errEl.textContent = "";
  }

  const shown = vsSearchState.filter === "all" ? all : all.filter((x) => x.platform === vsSearchState.filter);
  statusEl.textContent = vsSearchState.loading ? "搜索中..." : `关键词「${vsSearchState.query}」共 ${shown.length} 条`;

  if (!shown.length) {
    grid.innerHTML = vsSearchState.loading
      ? `<div class="muted">正在搜索 B站 / YouTube...</div>`
      : `<div class="muted">未找到相关结果</div>`;
  } else {
    grid.innerHTML = shown.map((it) => {
      const idx = all.indexOf(it);
      const isCh = it.kind === "channel";
      const platCls = it.platform === "bilibili" ? "bili" : "yt";
      const platText = it.platform === "bilibili" ? "B站" : "YT";
      const metaParts = [it.author, it.views, it.meta_extra, it.published_at].filter(Boolean);
      const coverHtml = it.cover
        ? `<img class="vs-thumb" src="${esc(it.cover)}" loading="lazy" referrerpolicy="no-referrer" alt="" onerror="this.style.display='none'" />`
        : "";
      let actHtml = "";
      if (isCh) {
        const subLbl = it.is_subscribed ? "已追更" : "追更";
        actHtml = `<button type="button" class="btn ${it.is_subscribed ? "btn-ghost" : "btn-primary"} btn-sm" data-vs-act="sub" data-idx="${idx}" ${it.is_subscribed ? "disabled" : ""}>${subLbl}</button>`
          + `<button type="button" class="btn btn-secondary btn-sm" data-vs-act="dl" data-idx="${idx}">下最新N条</button>`;
      } else {
        const qLbl = it.queue_status === "queued" ? "已入队" : (it.queue_status === "done" ? "已下载" : "下载");
        actHtml = `<button type="button" class="btn ${it.queue_status === "queued" ? "btn-ghost" : "btn-primary"} btn-sm" data-vs-act="dl" data-idx="${idx}">${qLbl}</button>`
          + `<button type="button" class="btn btn-secondary btn-sm" data-vs-act="pl" data-idx="${idx}" title="查看分P / 合集 / 播放列表并勾选下载">选集</button>`;
      }
      return `<div class="vs-card">
        <a class="vs-thumb-wrap ${isCh ? "is-channel" : ""}" href="${esc(it.url)}" target="_blank" rel="noopener">
          ${coverHtml}
          <span class="vs-badge-plat ${platCls}">${platText}</span>
          ${it.duration ? `<span class="vs-badge-dur">${esc(it.duration)}</span>` : ""}
        </a>
        <div class="vs-card-body">
          <a class="vs-card-title" href="${esc(it.url)}" target="_blank" rel="noopener" title="${esc(it.title)}">${esc(it.title)}</a>
          <div class="vs-card-meta" title="${esc(metaParts.join(" · "))}">${esc(metaParts.join(" · ") || (isCh ? "频道" : "视频"))}</div>
          <div class="vs-card-actions">${actHtml}</div>
        </div>
      </div>`;
    }).join("");

    grid.querySelectorAll("[data-vs-act]").forEach((btn) => {
      btn.onclick = async () => {
        const act = btn.dataset.vsAct;
        const it = vsSearchState.items[Number(btn.dataset.idx)];
        if (!it) return;
        const opts = vsCurrentOpts();
        btn.disabled = true;
        try {
          if (act === "sub") {
            const r = await api(`${VS_API}/subscriptions/add`, {
              method: "POST",
              body: JSON.stringify({ url: it.url, label: it.title, ...opts, include_playlist: false, run_now: true }),
            });
            it.is_subscribed = true;
            toast(`已添加追更「${it.title}」（入队 ${r.added}）`);
            vsRenderSearchResults();
            vsLoadState();
          } else if (act === "pl") {
            btn.disabled = false;
            vsOpenPlaylistModal(it);
          } else {
            const r = await api(`${VS_API}/queue/add`, {
              method: "POST",
              body: JSON.stringify({
                urls: it.url,
                mode: "auto",
                ...opts,
                include_playlist: false,
              }),
            });
            it.queue_status = "queued";
            toast(`已入队「${it.title}」(${r.added} 项)`);
            vsRenderSearchResults();
            vsLoadState();
            refreshHealth();
          }
        } catch (e) {
          toast(e.message, 4000);
          btn.disabled = false;
        }
      };
    });
  }

  if (vsSearchState.hasMore && !vsSearchState.loading) {
    moreWrap.classList.remove("hidden");
  } else {
    moreWrap.classList.add("hidden");
  }
}

async function vsOpenPlaylistModal(item) {
  const modal = $("vsPlaylistModal");
  const listEl = $("vsPlList");
  const titleEl = $("vsPlTitle");
  const metaEl = $("vsPlMeta");
  const countEl = $("vsPlCount");
  const enqBtn = $("vsPlEnqueueBtn");
  if (!modal || !listEl) return;

  modal.classList.remove("hidden");
  titleEl.textContent = item.title || "选集预览";
  metaEl.textContent = "正在读取分P / 合集列表...";
  countEl.textContent = "已选 0 项";
  enqBtn.disabled = true;
  enqBtn.textContent = "下载已选 (0)";
  listEl.innerHTML = `<div class="muted" style="padding:18px 8px;text-align:center;">正在探测分P / 合集 / 播放列表，请稍候...</div>`;

  const closeModal = () => modal.classList.add("hidden");
  if ($("vsPlCloseBtn")) $("vsPlCloseBtn").onclick = closeModal;
  if ($("vsPlCancelBtn")) $("vsPlCancelBtn").onclick = closeModal;
  modal.onclick = (e) => { if (e.target === modal) closeModal(); };

  const fmtDur = (sec) => {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    if (!s) return "";
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    return h > 0
      ? `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`
      : `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
  };

  let entries = [];
  const updateCount = () => {
    const checked = listEl.querySelectorAll("input.vs-pl-chk:checked").length;
    countEl.textContent = `已选 ${checked} / ${entries.length} 项`;
    enqBtn.disabled = checked === 0;
    enqBtn.textContent = `下载已选 (${checked})`;
  };

  try {
    const r = await api(`${VS_API}/playlist_preview?url=${encodeURIComponent(item.url)}`);
    entries = Array.isArray(r.entries) ? r.entries : [];
    const typeLabel = { season: "合集", multipart: "多P视频", playlist: "播放列表", single: "单集视频" }[r.collection_type] || "列表";
    titleEl.textContent = r.title || item.title || "选集预览";
    metaEl.textContent = `${typeLabel} · 共 ${entries.length} 项${r.is_single ? "（无更多分集）" : ""}`;

    if (!entries.length) {
      listEl.innerHTML = `<div class="muted" style="padding:18px 8px;text-align:center;">未获取到可勾选条目</div>`;
      return;
    }

    listEl.innerHTML = entries.map((ep, i) => `
      <label class="row-between" style="gap:10px;padding:8px 10px;border-radius:8px;background:rgba(30,41,59,.55);border:1px solid rgba(148,163,184,.16);cursor:pointer;">
        <span style="display:flex;align-items:center;gap:8px;min-width:0;flex:1;">
          <input type="checkbox" class="vs-pl-chk" data-url="${esc(ep.url)}" data-idx="${i}" checked style="flex:0 0 auto;width:16px;height:16px;" />
          <span class="muted" style="flex:0 0 auto;min-width:26px;font-variant-numeric:tabular-nums;">#${ep.index || i + 1}</span>
          <span style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:13px;" title="${esc(ep.title)}">${esc(ep.title || `第 ${i + 1} 项`)}</span>
        </span>
        <span class="muted" style="flex:0 0 auto;font-size:12px;font-variant-numeric:tabular-nums;">${fmtDur(ep.duration)}</span>
      </label>
    `).join("");

    listEl.querySelectorAll("input.vs-pl-chk").forEach((chk) => {
      chk.onchange = updateCount;
    });
    if ($("vsPlSelAllBtn")) $("vsPlSelAllBtn").onclick = () => {
      listEl.querySelectorAll("input.vs-pl-chk").forEach((c) => { c.checked = true; });
      updateCount();
    };
    if ($("vsPlSelNoneBtn")) $("vsPlSelNoneBtn").onclick = () => {
      listEl.querySelectorAll("input.vs-pl-chk").forEach((c) => { c.checked = false; });
      updateCount();
    };
    if ($("vsPlSelInvBtn")) $("vsPlSelInvBtn").onclick = () => {
      listEl.querySelectorAll("input.vs-pl-chk").forEach((c) => { c.checked = !c.checked; });
      updateCount();
    };
    enqBtn.onclick = async () => {
      const urls = Array.from(listEl.querySelectorAll("input.vs-pl-chk:checked"))
        .map((c) => c.dataset.url || "")
        .filter(Boolean);
      if (!urls.length) return;
      enqBtn.disabled = true;
      enqBtn.textContent = "提交中...";
      try {
        const opts = vsCurrentOpts();
        const res = await api(`${VS_API}/queue/add`, {
          method: "POST",
          body: JSON.stringify({
            urls: urls.join("\n"),
            mode: "auto",
            ...opts,
            include_playlist: false,
          }),
        });
        item.queue_status = "queued";
        toast(`已入队 ${res.added} 项（跳过重复 ${res.skipped} 项）`);
        closeModal();
        vsRenderSearchResults();
        vsLoadState();
        refreshHealth();
      } catch (e) {
        toast(`入队失败: ${e.message}`, 4000);
        updateCount();
      }
    };
    updateCount();
  } catch (e) {
    metaEl.textContent = "读取失败";
    listEl.innerHTML = `<div class="muted" style="padding:18px 8px;text-align:center;color:#f87171;">获取选集列表失败：${esc(e.message || e)}</div>`;
  }
}

async function vsRunSearch(page = 1, append = false) {
  const kwEl = $("vsSearchKw");
  const kw = String((kwEl && kwEl.value) || "").trim();
  if (!kw) {
    toast("请输入搜索关键词");
    return;
  }
  const plat = $("vsSearchPlatform") ? $("vsSearchPlatform").value : "all";
  const kind = $("vsSearchKind") ? $("vsSearchKind").value : "video";
  const sort = $("vsSearchSort") ? $("vsSearchSort").value : "default";

  if (!append) {
    vsSearchState.items = [];
    vsSearchState.filter = "all";
    vsSearchState.errors = {};
    vsPushSearchHistory(kw);
  }
  vsSearchState.query = kw;
  vsSearchState.page = page;
  vsSearchState.loading = true;
  if ($("vsSearchBtn")) $("vsSearchBtn").disabled = true;
  if ($("vsSearchMoreBtn")) $("vsSearchMoreBtn").disabled = true;
  vsRenderSearchResults();

  try {
    const qs = new URLSearchParams({ q: kw, platform: plat, kind, sort, page: String(page), limit: "12" });
    const r = await api(`${VS_API}/search?${qs.toString()}`);
    const newItems = Array.isArray(r.items) ? r.items : [];
    if (append) {
      const seen = new Set(vsSearchState.items.map((x) => `${x.platform}:${x.id}`));
      for (const it of newItems) {
        const k = `${it.platform}:${it.id}`;
        if (!seen.has(k)) { seen.add(k); vsSearchState.items.push(it); }
      }
    } else {
      vsSearchState.items = newItems;
    }
    vsSearchState.hasMore = Boolean(r.has_more);
    vsSearchState.errors = r.errors || {};
  } catch (e) {
    vsSearchState.errors = { search: e.message || "搜索请求失败" };
    toast(e.message || "搜索失败", 4000);
  } finally {
    vsSearchState.loading = false;
    if ($("vsSearchBtn")) $("vsSearchBtn").disabled = false;
    if ($("vsSearchMoreBtn")) $("vsSearchMoreBtn").disabled = false;
    vsRenderSearchResults();
  }
}

async function podLoadState() {
  try {
    const [s, lg] = await Promise.all([api(`${POD_API}/state`), api(`${POD_API}/logs`)]);
    $("podTargetDir").textContent = s.storage.target_dir || "--";
    $("podStorage").textContent = `${s.storage.file_count} 个文件 / ${s.storage.size_text}`;
    if ($("podPauseBtn")) {
      $("podPauseBtn").textContent = s.paused ? "继续" : "暂停";
      $("podPauseBtn").dataset.paused = s.paused ? "1" : "0";
    }
    if ($("podLowPriorityBox")) $("podLowPriorityBox").checked = Boolean(s.low_priority !== false);
    const yt = $("podYieldTag");
    if (yt) {
      if (s.yield_reason) {
        yt.textContent = s.yield_reason;
        yt.className = "status-tag st-queued";
        yt.classList.remove("hidden");
      } else {
        yt.classList.add("hidden");
      }
    }
    renderSubsAndQueue(POD_API, "podSubsList", "podQueueView", "podLogs", "podSubCount", "podLastSync", "podNextSync", "podCancel", s, lg.logs);
  } catch (e) { console.error(e); }
}

function _toSmbPath(absPath) {
  const s = String(absPath || "").trim();
  if (!s) return "";
  const host = (location && location.hostname) || "YOUR_NAS_IP";
  if (s.startsWith("/downloads/")) return `\\\\${host}\\downloads\\` + s.slice("/downloads/".length).replace(/\//g, "\\");
  if (s.startsWith("/audiobooks/")) return `\\\\${host}\\audiobooks\\` + s.slice("/audiobooks/".length).replace(/\//g, "\\");
  return s.replace(/\//g, "\\");
}

async function _copyTextSafe(text, okMsg = "已复制") {
  try {
    await navigator.clipboard.writeText(text);
    toast(okMsg, 2800);
  } catch {
    prompt("请手动复制：", text);
  }
}

function _pauseAllWebPlayers() {
  for (const id of ["hcpVideo", "mvVideo", "mvAudio"]) {
    const el = $(id);
    if (el && !el.paused) {
      try { el.pause(); } catch {}
    }
  }
  try { _hcpSaveProgress(true); } catch {}
}

function _launchExternalPlayer(player, url, absPath = "", seekSec = 0) {
  if (!url && !absPath) { toast("暂无可用播放地址"); return; }
  const full = url ? (/^https?:\/\//i.test(url) ? url : (location.origin + url)) : "";
  if (player === "copy") { _copyTextSafe(full, "已复制播放直链"); return; }
  // 启用外部播放时自动暂停网页端播放并保存当前进度
  _pauseAllWebPlayers();
  const s = Math.max(0, Math.floor(Number(seekSec) || 0));
  const seekSuffix = s > 2 ? `#t=${s}` : "";
  // 自动同步复制直链到剪贴板，便于兜底（在 PotPlayer 内按 Ctrl+U 粘贴即可秒播）
  if (full && navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(full).catch(() => {});
  }
  let href = "";
  if (player === "potplayer") {
    // 局域网文件优先尝试 SMB 本地路径直开（最稳无编码问题）；在线流用标准 http 直链
    const smb = absPath ? _toSmbPath(absPath) : "";
    const target = smb || full;
    href = `potplayer://${target}${seekSuffix}`;
  } else if (player === "vlc") {
    href = `vlc://${full}${seekSuffix}`;
  } else if (player === "infuse") {
    href = `infuse://x-callback-url/play?url=${encodeURIComponent(full)}`;
  } else if (player === "nplayer") {
    href = full.replace(/^https?:\/\//i, (m) => m.toLowerCase().startsWith("https") ? "nplayer-https://" : "nplayer-http://");
  } else if (player === "mx") {
    href = `intent://${full.replace(/^https?:\/\//i, "")}#Intent;scheme=${full.startsWith("https") ? "https" : "http"};type=video/*;end`;
  }
  if (href) {
    const a = document.createElement("a");
    a.href = href;
    document.body.appendChild(a);
    a.click();
    a.remove();
    const hint = s > 2 ? `（已带进度 ${_hcpFmtSec(s)} 续播，网页已暂停）` : "（网页已暂停）";
    toast(`已唤起 ${player}${hint}`, 4200);
  }
}

async function wbLoadState() {
  try {
    const [s, lg] = await Promise.all([api(`${WB_API}/state`), api(`${WB_API}/logs`)]);
    $("wbCookieMsg").textContent = s.cookie.ok ? "已配置" : "未配置";
    $("wbCookieMsg").style.color = s.cookie.ok ? "var(--ok)" : "var(--warn)";
    $("wbCookieMsg").title = s.cookie.message;
    $("wbStorage").textContent = `${s.storage.file_count} 个文件 / ${s.storage.size_text}`;
    renderSubsAndQueue(WB_API, "wbSubsList", "wbQueueView", "wbLogs", "wbSubCount", "wbLastSync", "wbNextSync", "wbCancel", s, lg.logs);
  } catch (e) { console.error(e); }
}

async function tgLoadState() {
  try {
    const [s, lg] = await Promise.all([api(`${TG_API}/state`), api(`${TG_API}/logs`)]);
    $("tgAuthMsg").textContent = s.auth.message || "--";
    $("tgAuthMsg").style.color = s.auth.authorized ? "var(--ok)" : "var(--warn)";
    if ($("tgSettingsAuthStatus")) {
      $("tgSettingsAuthStatus").textContent = s.auth.message || "--";
      $("tgSettingsAuthStatus").style.color = s.auth.authorized ? "var(--ok)" : "var(--warn)";
    }
    if ($("tgAuthDetails") && !s.auth.authorized && !$("tgAuthDetails").dataset.userToggled) {
      $("tgAuthDetails").open = true;
    }
    if ($("tgAuthHint") && s.auth.status === "code_sent") $("tgAuthHint").textContent = s.auth.message;
    $("tgProxyInfo").textContent = s.auth.proxy ? `代理: ${s.auth.proxy}` : "直连模式";
    $("tgStorage").textContent = `${s.storage.file_count} 个文件 / ${s.storage.size_text}`;
    renderSubsAndQueue(TG_API, "tgSubsList", "tgQueueView", "tgLogs", "tgSubCount", "tgLastSync", "tgNextSync", "tgCancel", s, lg.logs);
  } catch (e) { console.error(e); }
}

function loadSimpleTab(apiBase) {
  if (apiBase === VS_API) return vsLoadState();
  if (apiBase === POD_API) return podLoadState();
  if (apiBase === WB_API) return wbLoadState();
  if (apiBase === TG_API) return tgLoadState();
}

window.vsCancel = async (id) => { await api(`${VS_API}/queue/cancel`, { method: "POST", body: JSON.stringify({ id }) }); vsLoadState(); };
window.podCancel = async (id) => { await api(`${POD_API}/queue/cancel`, { method: "POST", body: JSON.stringify({ id }) }); podLoadState(); };
window.wbCancel = async (id) => { await api(`${WB_API}/queue/cancel`, { method: "POST", body: JSON.stringify({ id }) }); wbLoadState(); };
window.tgCancel = async (id) => { await api(`${TG_API}/queue/cancel`, { method: "POST", body: JSON.stringify({ id }) }); tgLoadState(); };

function bindEvents() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.onclick = () => activateTab(btn.dataset.tab, false);
  });
  for (const id of PERSIST_FIELD_IDS) {
    const el = $(id);
    if (!el) continue;
    el.addEventListener("change", saveUiState);
    if (el.tagName === "TEXTAREA" || el.type === "text" || el.type === "number") {
      el.addEventListener("input", saveUiState);
    }
  }
  for (const id of PERSIST_DETAILS_IDS) {
    const el = $(id);
    if (el) el.addEventListener("toggle", saveUiState);
  }
  window.addEventListener("beforeunload", saveUiState);

  // HC
  $("hcSyncBtn").onclick = async () => {
    $("hcSyncBtn").disabled = true;
    try {
      const r = await api(`${HC_API}/providers/sync`, { method: "POST", body: JSON.stringify({ widgets_url: $("hcWidgetsUrl").value.trim() || null }) });
      state.hc.providers = r.providers || [];
      hcRenderProviders();
      if (!state.hc.curPid && state.hc.providers.length) hcSelectProvider((state.hc.providers.find((x) => !x.is_live) || state.hc.providers[0]).id);
      toast(`已同步 ${r.count} 个组件`);
    } catch (e) { toast(`同步失败: ${e.message}`, 4000); }
    finally { $("hcSyncBtn").disabled = false; }
  };
  if ($("hcExportBackupBtn")) {
    $("hcExportBackupBtn").onclick = () => {
      const btn = $("hcExportBackupBtn");
      const wu = ($("hcWidgetsUrl") && $("hcWidgetsUrl").value.trim()) || "";
      const qs = wu ? `?widgets_url=${encodeURIComponent(wu)}` : "";
      btn.disabled = true;
      toast("正在生成 CapyPlayer 全量加密备份，生成后将自动下载...", 5000);
      const a = document.createElement("a");
      a.href = `${HC_API}/capyplayer/backup/export${qs}`;
      a.download = "";
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => { btn.disabled = false; }, 4000);
    };
  }
  $("hcProviderFilter").oninput = hcRenderProviders;
  $("hcHideBad").onchange = hcRenderProviders;
  $("hcClearMulti").onclick = () => { state.hc.multi.clear(); $("hcSearchScope").querySelector('option[value="multi"]').textContent = "多选组件 (0)"; hcRenderProviders(); };
  $("hcHealthBtn").onclick = async () => {
    $("hcHealthBtn").disabled = true; toast("正在并发检测全部组件，约 15~30 秒...");
    try {
      const r = await api(`${HC_API}/providers/health_check`, { method: "POST" });
      state.hc.providers = r.providers || []; hcRenderProviders();
      toast(`检测完成：正常 ${r.ok}，空 ${r.empty}，异常 ${r.error}`, 5000);
    } catch (e) { toast(`检测失败: ${e.message}`); }
    finally { $("hcHealthBtn").disabled = false; }
  };
  $("hcProxyBox").onchange = async () => {
    const p = hcCur(); if (!p) return;
    const v = $("hcProxyBox").checked;
    try {
      await api(`${HC_API}/providers/${encodeURIComponent(p.id)}/proxy`, { method: "POST", body: JSON.stringify({ use_proxy: v }) });
      p.use_proxy = v; hcRenderProviders(); toast(`${p.title} 已${v ? "开启" : "关闭"}代理`); hcLoadBrowse(true);
    } catch (e) { $("hcProxyBox").checked = !v; toast(e.message); }
  };
  if ($("hcCheckUpdatesScope") && $("hcCheckUpdatesBtn")) {
    $("hcCheckUpdatesScope").onchange = () => {
      const isAll = $("hcCheckUpdatesScope").value === "all";
      $("hcCheckUpdatesBtn").title = isAll
        ? "检查全部组件已下载剧集是否有新集"
        : "检查当前组件已下载剧集是否有新集";
      scheduleSyncUiPrefsToServer();
    };
  }
  if ($("hcCheckUpdatesBtn")) {
    $("hcCheckUpdatesBtn").onclick = async () => {
      const p = hcCur();
      const scope = $("hcCheckUpdatesScope") ? $("hcCheckUpdatesScope").value : "current";
      const isAll = scope === "all";
      if (!isAll && !p) {
        toast("请先选择一个组件，或切换为“全部组件”", 3500);
        return;
      }
      const btn = $("hcCheckUpdatesBtn");
      const scopeSel = $("hcCheckUpdatesScope");
      btn.disabled = true;
      if (scopeSel) scopeSel.disabled = true;
      btn.textContent = isAll ? "全部检查中..." : "检查中...";
      try {
        const r = await api(`${HC_API}/updates/check`, {
          method: "POST",
          body: JSON.stringify({ provider_id: isAll ? "" : p.id, check_seasons: true }),
        });
        // 清理受影响的会话内存缓存，确保新发现的追更角标即时刷新展示
        if (isAll) {
          _hcMemCache.clear();
        } else if (p) {
          const prefix = `${p.id}::`;
          for (const k of Array.from(_hcMemCache.keys())) {
            if (k.startsWith(prefix)) _hcMemCache.delete(k);
          }
        }
        const totalTxt = (r.total && r.total > r.checked) ? `（共 ${r.total} 部，本次抽检前 ${r.checked} 部）` : "";
        const scopeTxt = isAll
          ? `【全部组件 · ${r.provider_count || 0} 个】`
          : `【${p ? p.title : "当前组件"}】`;
        const newSCnt = Number(r.new_season_count || 0);
        const missSCnt = Number(r.missing_season_count || 0);
        const sParts = [];
        if (newSCnt > 0) sParts.push(`新季 ${newSCnt}`);
        if (missSCnt > 0) sParts.push(`缺季 ${missSCnt}`);
        const seasonTxt = sParts.length ? `，发现${sParts.join("、")}` : "";
        const checkedSeriesTxt = r.checked_series ? `（已巡检 ${r.checked_series} 个多季系列）` : "";
        const msg = `${scopeTxt}已检查 ${r.checked} 部${totalTxt}${checkedSeriesTxt}，${r.updated_count} 部有新集${seasonTxt}`;
        toast(msg, (r.updated_count > 0 || newSCnt > 0 || missSCnt > 0) ? 5500 : 4500);
        if (p) await hcLoadBrowse(false);
        if ((r.updated_items && r.updated_items.length) || (r.missing_seasons && r.missing_seasons.length)) {
          huOpenUpdatesModal(r);
        }
      } catch (err) {
        toast(`检查追更失败: ${err.message}`, 4000);
      } finally {
        btn.disabled = false;
        if (scopeSel) scopeSel.disabled = false;
        btn.textContent = "检查追更";
      }
    };
  }
  if ($("hcForceRefreshBtn")) {
    $("hcForceRefreshBtn").onclick = () => hcLoadBrowse(true);
  }
  if ($("hcCacheMaxCats")) {
    const _renderCacheStatus = (cfg) => {
      if (!cfg) return;
      if ($("hcCacheStatusText")) {
        const lastDate = cfg.last_daily_refresh_date || "尚未执行";
        $("hcCacheStatusText").textContent = `已缓存 ${cfg.cached_providers || 0} 个组件 / ${cfg.cached_entries || 0} 类（${cfg.disk_size_kb || 0} KB）· 上次每日刷新：${lastDate}`;
      }
      if ($("hcCacheRefreshHint")) {
        const pinCnt = Array.isArray(cfg.pinned_providers) ? cfg.pinned_providers.length : 0;
        $("hcCacheRefreshHint").textContent = `当前已置顶 ${pinCnt} 个组件（置顶全类 / 其他前 ${cfg.non_pinned_refresh_cats || 5} 类）`;
      }
    };
    api(`${HC_API}/cache/config`).then((cfg) => {
      if (!cfg) return;
      if (cfg.max_cats_per_provider) $("hcCacheMaxCats").value = cfg.max_cats_per_provider;
      if (cfg.non_pinned_refresh_cats && $("hcNonPinnedCats")) $("hcNonPinnedCats").value = cfg.non_pinned_refresh_cats;
      if ($("hcDailyRefreshBox")) $("hcDailyRefreshBox").checked = Boolean(cfg.daily_refresh_enabled);
      if ($("hcDailyRefreshHour") && cfg.daily_refresh_hour !== undefined) $("hcDailyRefreshHour").value = cfg.daily_refresh_hour;
      if (Array.isArray(cfg.pinned_providers)) {
        _hcPinned = new Set(cfg.pinned_providers.map(String));
        if (state.hc.providers && state.hc.providers.length) hcRenderProviders();
      }
      _renderCacheStatus(cfg);
    }).catch(() => {});
    $("hcCacheMaxCats").onchange = async (e) => {
      const val = Math.max(1, Math.min(50, Number(e.target.value || 10)));
      e.target.value = val;
      try {
        const cfg = await api(`${HC_API}/cache/config`, {
          method: "POST",
          body: JSON.stringify({ max_cats_per_provider: val }),
        });
        _renderCacheStatus(cfg);
        toast(`已保存：非置顶组件最多缓存 ${cfg.max_cats_per_provider} 类（当前占用 ${cfg.disk_size_kb} KB）`);
      } catch (err) { toast(err.message, 4000); }
    };
  }
  if ($("hcNonPinnedCats")) {
    $("hcNonPinnedCats").onchange = async (e) => {
      const val = Math.max(1, Math.min(50, Number(e.target.value || 5)));
      e.target.value = val;
      try {
        const cfg = await api(`${HC_API}/cache/config`, {
          method: "POST",
          body: JSON.stringify({ non_pinned_refresh_cats: val }),
        });
        if ($("hcCacheRefreshHint")) {
          const pinCnt = Array.isArray(cfg.pinned_providers) ? cfg.pinned_providers.length : 0;
          $("hcCacheRefreshHint").textContent = `当前已置顶 ${pinCnt} 个组件（置顶全类 / 其他前 ${cfg.non_pinned_refresh_cats || 5} 类）`;
        }
        toast(`已保存：非置顶组件每日/全部刷新前 ${cfg.non_pinned_refresh_cats} 类`);
      } catch (err) { toast(err.message, 4000); }
    };
  }
  const _saveDailyCfg = async () => {
    const enabled = $("hcDailyRefreshBox") ? $("hcDailyRefreshBox").checked : true;
    const hourEl = $("hcDailyRefreshHour");
    const hour = hourEl ? Math.max(0, Math.min(23, Number(hourEl.value || 0))) : 4;
    if (hourEl) hourEl.value = hour;
    try {
      const cfg = await api(`${HC_API}/cache/config`, {
        method: "POST",
        body: JSON.stringify({ daily_refresh_enabled: enabled, daily_refresh_hour: hour }),
      });
      toast(cfg.daily_refresh_enabled ? `已开启：每日 ${cfg.daily_refresh_hour}:00 自动按规则刷新缓存` : "已关闭每日自动刷新缓存");
    } catch (err) { toast(err.message, 4000); }
  };
  if ($("hcDailyRefreshBox")) $("hcDailyRefreshBox").onchange = _saveDailyCfg;
  if ($("hcDailyRefreshHour")) $("hcDailyRefreshHour").onchange = _saveDailyCfg;

  const _hcSetRefreshUiRunning = (st) => {
    const btn = $("hcRefreshCacheBtn");
    const sel = $("hcRefreshCacheScope");
    if (!btn) return;
    if (st && st.running) {
      btn.disabled = true;
      if (sel) sel.disabled = true;
      const prog = st.total_cats > 0 ? ` ${st.done_cats}/${st.total_cats}` : "";
      btn.textContent = `刷新中${prog}...`;
      btn.title = st.current ? `正在刷新：${st.current}` : "正在刷新缓存...";
    } else {
      btn.disabled = false;
      if (sel) sel.disabled = false;
      btn.textContent = "立即刷新缓存";
      const isSingle = sel && sel.value === "single";
      btn.title = isSingle
        ? "立即刷新当前组件全部分类的缓存"
        : "立即按规则刷新全部组件缓存（置顶组件全部类，非置顶前 N 类）";
    }
  };

  const _hcPollCacheRefresh = (wasManual = false) => {
    if (_hcCachePollTimer) clearInterval(_hcCachePollTimer);
    let activeSeen = wasManual;
    _hcCachePollTimer = setInterval(async () => {
      try {
        const st = await api(`${HC_API}/cache/refresh/status`);
        if (st && st.running) {
          activeSeen = true;
          _hcSetRefreshUiRunning(st);
          return;
        }
        clearInterval(_hcCachePollTimer);
        _hcCachePollTimer = null;
        _hcSetRefreshUiRunning(st);
        if (activeSeen && st && st.last_refresh_summary) {
          const s = st.last_refresh_summary;
          if (s.scope === "single" && s.target_provider_id) {
            const prefix = `${s.target_provider_id}::`;
            for (const k of Array.from(_hcMemCache.keys())) {
              if (k.startsWith(prefix)) _hcMemCache.delete(k);
            }
          } else {
            _hcMemCache.clear();
          }
          const scopeLabel = s.scope === "single"
            ? `【${s.target_provider_title || "当前组件"}全类】`
            : s.scope === "daily" ? "【每日自动刷新】" : "【全部组件】";
          toast(`${scopeLabel}缓存与组件状态刷新完成：${s.total_providers} 个组件 · 成功 ${s.ok_cats}/${s.total_cats} 类（耗时 ${s.duration_sec}s）`, 5500);
          try { await hcLoadProviders(); } catch {}
          if (hcCur()) hcLoadBrowse(false);
        }
      } catch {
        clearInterval(_hcCachePollTimer);
        _hcCachePollTimer = null;
        _hcSetRefreshUiRunning(null);
      }
    }, 2000);
  };

  if ($("hcRefreshCacheScope")) {
    $("hcRefreshCacheScope").onchange = () => {
      _hcSetRefreshUiRunning(null);
      scheduleSyncUiPrefsToServer();
    };
  }
  if ($("hcRefreshCacheBtn")) {
    // 初始检查是否已有后台刷新任务在跑（例如每日定时任务触发中）
    api(`${HC_API}/cache/refresh/status`).then((st) => {
      if (st && st.running) {
        _hcSetRefreshUiRunning(st);
        _hcPollCacheRefresh(false);
      }
    }).catch(() => {});

    $("hcRefreshCacheBtn").onclick = async () => {
      const p = hcCur();
      const scope = $("hcRefreshCacheScope") ? $("hcRefreshCacheScope").value : "all";
      if (scope === "single" && !p) {
        toast("请先选择一个组件，或切换为“全部”", 3500);
        return;
      }
      const btn = $("hcRefreshCacheBtn");
      btn.disabled = true;
      btn.textContent = "启动中...";
      try {
        const r = await api(`${HC_API}/cache/refresh`, {
          method: "POST",
          body: JSON.stringify({ scope, provider_id: scope === "single" && p ? p.id : "" }),
        });
        if (r && r.already_running) {
          toast("已有缓存刷新任务正在进行，已切换为跟踪进度", 3500);
        } else if (scope === "single" && p) {
          toast(`已开始刷新【${p.title}】全部分类缓存...`, 3500);
        } else {
          toast(`已开始按规则刷新全部组件缓存（置顶全类 / 非置顶前 ${$("hcNonPinnedCats") ? $("hcNonPinnedCats").value : 5} 类）`, 4000);
        }
        _hcSetRefreshUiRunning(r ? r.status : { running: true, done_cats: 0, total_cats: 0 });
        _hcPollCacheRefresh(true);
      } catch (err) {
        toast(`启动缓存刷新失败: ${err.message}`, 4000);
        _hcSetRefreshUiRunning(null);
      }
    };
  }
  if ($("hcSearchPauseBtn")) $("hcSearchPauseBtn").onclick = hcTogglePauseSearch;
  if ($("hcSearchStopBtn")) $("hcSearchStopBtn").onclick = hcStopSearch;
  $("hcSearchBtn").onclick = () => hcSearch();
  if ($("hcSearchRelDefault")) {
    $("hcSearchRelDefault").value = hcGetDefaultRelMode();
    $("hcSearchRelDefault").onchange = () => {
      const next = hcSetDefaultRelMode($("hcSearchRelDefault").value, true);
      toast(`默认匹配度已设为：${next === "exact" ? "仅完整匹配" : next === "rel" ? "隐藏低相关" : "显示全部"}`);
      if (state.hc.searchMode) {
        hcSyncRelFilterNotice(next);
        hcApplySearchView();
      }
    };
  }
  $("hcSearchKw").onkeydown = (e) => { if (e.key === "Enter") hcSearch(); };
  if ($("hcSnapBtn")) $("hcSnapBtn").onclick = () => hcOpenSnapModal();
  if ($("hcPcWorkerBtn")) {
    $("hcPcWorkerBtn").onclick = () => hcHandlePcWorkerClick();
    hcRefreshPcWorkerStatus(false);
  }
  if ($("hcBackToSearchBtn")) $("hcBackToSearchBtn").onclick = () => hcReturnToSearchView();
  $("hcExitSearchBtn").onclick = () => {
    if (state.hc.abort) state.hc.abort.abort();
    hcClearSearchSnapshot();
    state.hc.searchMode = false;
    if ($("hcResearchBtn")) $("hcResearchBtn").classList.add("hidden");
    $("hcExitSearchBtn").classList.add("hidden"); $("hcSearchProg").classList.add("hidden");
    $("hcRangeControls").classList.remove("hidden"); $("hcPager").classList.remove("hidden");
    hcLoadBrowse();
  };
  $("hcSelectAll").onchange = (e) => {
    if (e.target.checked) state.hc.items.forEach((it) => state.hc.selected.add(hcKey(it))); else state.hc.selected.clear();
    $("hcEnqueueSel").textContent = `下载已选 (${state.hc.selected.size})`; hcRenderItems();
  };
  _hcInitQuickMergeControls();
  $("hcEnqueueSel").onclick = () => hcEnqueue(state.hc.items.filter((it) => state.hc.selected.has(hcKey(it))));
  $("hcEnqueueCount").onclick = async () => {
    const p = hcCur(); if (!p) return;
    const n = Math.max(1, parseInt($("hcRangeCount").value, 10) || 20);
    const qm = _hcGetQuickMergePrefs();
    const r = await api(`${HC_API}/tasks/enqueue_range`, {
      method: "POST",
      body: JSON.stringify({
        provider_id: p.id,
        provider_title: p.title,
        category_id: state.hc.curCatId,
        category_title: state.hc.curCatTitle,
        mode: "count",
        limit: n,
        start_page: state.hc.page,
        skip_downloaded: true,
        merge_enabled: qm.mergeEnabled,
        merge_mode: qm.mergeEnabled ? qm.mergeMode : "duration",
        merge_value: qm.mergeValue,
        max_file_mb: qm.maxFileMb,
      }),
    });
    toast(`已入队 ${r.enqueued} 条，跳过 ${r.skipped} 条`); refreshHealth();
  };
  $("hcEnqueueAll").onclick = () => hbOpenBatchModal();
  const _hcGoPage = (targetPg) => {
    const p = Math.max(1, Math.min(state.hc.pageCount || 1, Math.floor(Number(targetPg) || 1)));
    if (p === state.hc.page) return;
    state.hc.page = p;
    hcLoadBrowse();
  };
  for (const sfx of ["", "Top"]) {
    if ($("hcFirstPage" + sfx)) $("hcFirstPage" + sfx).onclick = () => _hcGoPage(1);
    if ($("hcPrevPage" + sfx)) $("hcPrevPage" + sfx).onclick = () => _hcGoPage(state.hc.page - 1);
    if ($("hcNextPage" + sfx)) $("hcNextPage" + sfx).onclick = () => _hcGoPage(state.hc.page + 1);
    if ($("hcLastPage" + sfx)) $("hcLastPage" + sfx).onclick = () => _hcGoPage(state.hc.pageCount);
    if ($("hcPageSelect" + sfx)) $("hcPageSelect" + sfx).onchange = () => _hcGoPage($("hcPageSelect" + sfx).value);
    if ($("hcJumpPage" + sfx)) $("hcJumpPage" + sfx).onclick = () => _hcGoPage($("hcPageInput" + sfx) && $("hcPageInput" + sfx).value);
    if ($("hcPageInput" + sfx)) $("hcPageInput" + sfx).addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); _hcGoPage($("hcPageInput" + sfx).value); } });
  }

  // Gallery-DL
  $("gdlAddBtn").onclick = async () => {
    try {
      const r = await api(`${GDL_API}/queue/add`, { method: "POST", body: JSON.stringify({ urls: $("gdlUrls").value, mode: $("gdlMode").value, use_proxy: $("gdlUseProxy").checked }) });
      $("gdlUrls").value = ""; toast(`已入队 ${r.added} 项，跳过重复 ${r.skipped} 项`); gdlLoadState(); refreshHealth();
    } catch (e) { toast(e.message, 4000); }
  };
  $("gdlSubAddBtn").onclick = async () => {
    try {
      const r = await api(`${GDL_API}/subscriptions/add`, { method: "POST", body: JSON.stringify({ url: $("gdlSubUrl").value, label: $("gdlSubLabel").value, run_now: true }) });
      $("gdlSubUrl").value = ""; $("gdlSubLabel").value = ""; toast(`已添加 ${r.added} 个订阅`); gdlLoadState();
    } catch (e) { toast(e.message, 4000); }
  };
  $("gdlSyncNowBtn").onclick = async () => { const r = await api(`${GDL_API}/subscriptions/sync-now`, { method: "POST" }); toast(`已触发追更，入队 ${r.enqueued} 项`); gdlLoadState(); };
  $("gdlClearPendingBtn").onclick = async () => { await api(`${GDL_API}/queue/clear`, { method: "POST" }); gdlLoadState(); };
  $("gdlRefreshBtn").onclick = gdlLoadState;
  $("gdlClearLogsBtn").onclick = async () => { await api(`${GDL_API}/logs/clear`, { method: "POST" }); gdlLoadState(); };
  $("gdlCookieBtn").onclick = () => $("cookieModal").classList.remove("hidden");
  $("gdlCookieCloudBtn").onclick = async () => {
    const btn = $("gdlCookieCloudBtn");
    btn.disabled = true;
    try {
      toast("正在从 CookieCloud 同步 X Cookie...");
      const r = await api("/api/cookiecloud/sync", { method: "POST", body: JSON.stringify({ targets: ["gallery_dl"] }) });
      toast(r.message || "X Cookie 同步完成", 4500);
      gdlLoadState();
    } catch (e) { toast(e.message, 4500); }
    finally { btn.disabled = false; }
  };
  $("closeCookieModal").onclick = () => $("cookieModal").classList.add("hidden");
  $("saveCookieBtn").onclick = async () => {
    try {
      const r = await api(`${GDL_API}/cookies/update`, { method: "POST", body: JSON.stringify({ content: $("cookieTextInput").value }) });
      $("cookieTextInput").value = ""; $("cookieModal").classList.add("hidden");
      toast(r.cookie.message); gdlLoadState();
    } catch (e) { toast(e.message, 4000); }
  };

  // Douyin / TikTok
  $("dyAddBtn").onclick = async () => {
    const btn = $("dyAddBtn");
    btn.disabled = true;
    try {
      const r = await api(`${DY_API}/queue/add`, { method: "POST", body: JSON.stringify({ urls: $("dyUrls").value, mode: $("dyMode").value, tab: $("dyTab").value }) });
      $("dyUrls").value = ""; toast(`已入队 ${r.added} 项，跳过 ${r.skipped} 项`); dyLoadState(); refreshHealth();
    } catch (e) { toast(e.message, 4000); }
    finally { btn.disabled = false; }
  };
  $("dySubAddBtn").onclick = async () => {
    try {
      const r = await api(`${DY_API}/subscriptions/add`, { method: "POST", body: JSON.stringify({ url: $("dySubUrl").value, label: $("dySubLabel").value, run_now: true }) });
      $("dySubUrl").value = ""; $("dySubLabel").value = ""; toast(`已添加 ${r.added} 个关注博主`); dyLoadState();
    } catch (e) { toast(e.message, 4000); }
  };
  $("dySyncNowBtn").onclick = async () => { const r = await api(`${DY_API}/subscriptions/sync-now`, { method: "POST" }); toast(`已触发追更，入队 ${r.enqueued} 项`); dyLoadState(); };
  $("dyClearPendingBtn").onclick = async () => { await api(`${DY_API}/queue/clear`, { method: "POST" }); dyLoadState(); };
  $("dyRefreshBtn").onclick = dyLoadState;
  $("dyClearLogsBtn").onclick = async () => { await api(`${DY_API}/logs/clear`, { method: "POST" }); dyLoadState(); };
  $("dyCookieBtn").onclick = () => $("dyCookieModal").classList.remove("hidden");
  $("dyCookieCloudBtn").onclick = async () => {
    const btn = $("dyCookieCloudBtn");
    btn.disabled = true;
    try {
      toast("正在从 CookieCloud 同步抖音 Cookie...");
      const r = await api("/api/cookiecloud/sync", { method: "POST", body: JSON.stringify({ targets: ["douyin"] }) });
      toast(r.message || "抖音 Cookie 同步完成", 4500);
      dyLoadState();
    } catch (e) { toast(e.message, 4500); }
    finally { btn.disabled = false; }
  };
  $("closeDyCookieModal").onclick = () => $("dyCookieModal").classList.add("hidden");
  $("saveDyCookieBtn").onclick = async () => {
    try {
      const r = await api(`${DY_API}/cookies/update`, { method: "POST", body: JSON.stringify({ dy_cookie: $("dyCookieInput").value, tt_cookie: $("ttCookieInput").value }) });
      $("dyCookieInput").value = ""; $("ttCookieInput").value = ""; $("dyCookieModal").classList.add("hidden");
      toast(r.cookie.message); dyLoadState();
    } catch (e) { toast(e.message, 4000); }
  };

  // B站 / YouTube
  vsLoadSearchHistory();
  if ($("vsSearchBtn")) $("vsSearchBtn").onclick = () => vsRunSearch(1, false);
  if ($("vsSearchKw")) {
    $("vsSearchKw").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); vsRunSearch(1, false); }
    });
  }
  if ($("vsSearchMoreBtn")) $("vsSearchMoreBtn").onclick = () => vsRunSearch(vsSearchState.page + 1, true);
  if ($("vsSearchClearBtn")) {
    $("vsSearchClearBtn").onclick = () => {
      if ($("vsSearchKw")) $("vsSearchKw").value = "";
      vsSearchState.items = [];
      vsSearchState.query = "";
      vsSearchState.hasMore = false;
      vsSearchState.errors = {};
      if ($("vsSearchPanel")) $("vsSearchPanel").classList.add("hidden");
    };
  }
  if ($("vsSearchCollapseBtn")) {
    $("vsSearchCollapseBtn").onclick = () => {
      if ($("vsSearchPanel")) $("vsSearchPanel").classList.add("hidden");
    };
  }
  if ($("vsMode") && $("vsIncludePlaylist")) {
    $("vsMode").addEventListener("change", () => {
      if ($("vsMode").value === "full") {
        $("vsIncludePlaylist").checked = true;
        saveUiState();
      }
    });
  }
  $("vsAddBtn").onclick = async () => {
    const btn = $("vsAddBtn"); btn.disabled = true;
    try {
      const pm = $("vsProxyMode").value;
      const useProxy = pm === "auto" ? null : (pm === "true");
      const includePlaylist = Boolean($("vsIncludePlaylist")?.checked) || $("vsMode").value === "full";
      const r = await api(`${VS_API}/queue/add`, {
        method: "POST",
        body: JSON.stringify({ urls: $("vsUrls").value, mode: $("vsMode").value, quality: $("vsQuality").value, subtitles: $("vsSubs").checked, limit: Number($("vsLimit").value || 20), use_proxy: useProxy, include_playlist: includePlaylist }),
      });
      $("vsUrls").value = ""; toast(`已入队 ${r.added} 项，跳过 ${r.skipped} 项`); vsLoadState(); refreshHealth();
    } catch (e) { toast(e.message, 4000); } finally { btn.disabled = false; }
  };
  $("vsSubAddBtn").onclick = async () => {
    try {
      const pm = $("vsProxyMode").value;
      const useProxy = pm === "auto" ? null : (pm === "true");
      const includePlaylist = Boolean($("vsIncludePlaylist")?.checked) || $("vsMode").value === "full";
      const r = await api(`${VS_API}/subscriptions/add`, {
        method: "POST",
        body: JSON.stringify({ url: $("vsSubUrl").value, label: $("vsSubLabel").value, quality: $("vsQuality").value, subtitles: $("vsSubs").checked, limit: Number($("vsLimit").value || 20), use_proxy: useProxy, include_playlist: includePlaylist, run_now: true }),
      });
      $("vsSubUrl").value = ""; $("vsSubLabel").value = ""; toast(`已添加 ${r.added} 个订阅源`); vsLoadState();
    } catch (e) { toast(e.message, 4000); }
  };
  $("vsSyncNowBtn").onclick = async () => { const r = await api(`${VS_API}/subscriptions/sync-now`, { method: "POST" }); toast(`已触发追更，入队 ${r.enqueued} 项`); vsLoadState(); };
  $("vsClearPendingBtn").onclick = async () => { await api(`${VS_API}/queue/clear`, { method: "POST" }); vsLoadState(); };
  $("vsRefreshBtn").onclick = vsLoadState;
  $("vsClearLogsBtn").onclick = async () => { await api(`${VS_API}/logs/clear`, { method: "POST" }); vsLoadState(); };
  $("vsCookieCloudBtn").onclick = async () => {
    const btn = $("vsCookieCloudBtn"); btn.disabled = true;
    try {
      toast("正在同步 B站 & YouTube Cookie...");
      const r = await api("/api/cookiecloud/sync", { method: "POST", body: JSON.stringify({ targets: ["bilibili", "youtube"] }) });
      toast(r.message || "Cookie 同步完成", 4500); vsLoadState();
    } catch (e) { toast(e.message, 4500); } finally { btn.disabled = false; }
  };

  // 有声书 / 播客（文件转有声书 + 多节点 TTS）
  let _podTtsCfg = { nodes: [], edge_voices: [], fallback_to_edge: true };
  let _podTtsNodeInited = false;
  const _podNodeStatus = {}; // id -> { ok, msg }

  const podPlayVoicePreview = () => {
    const vSel = $("podTtsVoice");
    const aud = $("podVoiceAudio");
    const btn = $("podVoicePreviewBtn");
    if (!vSel || !aud) return;
    const voice = vSel.value || "zh-CN-XiaoxiaoNeural";
    const rate = Number(($("podTtsRate") && $("podTtsRate").value) || 0);
    const nodeId = ($("podTtsNode") && $("podTtsNode").value) || "nas_edge";
    const qs = new URLSearchParams({ voice, rate: String(rate), node_id: nodeId });
    try { aud.pause(); } catch {}
    if (btn) btn.textContent = "试听中...";
    aud.src = `${POD_API}/tts/preview?${qs.toString()}`;
    aud.oncanplay = () => { aud.play().catch(() => {}); };
    aud.onended = () => { if (btn) btn.textContent = "试听"; };
    aud.onerror = () => {
      if (btn) btn.textContent = "试听";
      toast("音色试听失败，请检查网络或代理");
    };
    aud.load();
  };

  const podRenderNodeStatusBadge = (nodeId) => {
    const st = _podNodeStatus[nodeId];
    if (!st) return `<span class="status-tag" style="margin-left:6px;opacity:.75">未检测</span>`;
    if (st.pending) return `<span class="status-tag" style="margin-left:6px">检测中...</span>`;
    const cls = st.ok ? "st-completed" : "st-failed";
    const txt = st.ok ? `在线` : `离线`;
    return `<span class="status-tag ${cls}" style="margin-left:6px" title="${esc(st.msg || "")}">${txt}</span><span class="muted" style="font-size:11.5px;margin-left:4px">${esc(st.msg || "")}</span>`;
  };

  const podRenderTtsCfg = (cfg) => {
    _podTtsCfg = cfg || _podTtsCfg;
    const nodeSel = $("podTtsNode");
    if (nodeSel) {
      const defId = cfg.default_node_id || "nas_edge";
      const prev = _podTtsNodeInited ? (nodeSel.value || defId) : defId;
      const nasSuffix = defId === "nas_edge" ? "（默认）" : "（兜底）";
      nodeSel.innerHTML = `<option value="nas_edge">NAS 内置 edge-tts${nasSuffix}</option>` +
        (cfg.nodes || []).map((n) => `<option value="${esc(n.id)}">${esc(n.name)}${n.id === defId ? "（默认）" : ""}（${esc(n.url.replace(/^https?:\/\//, "").split("/")[0])}）</option>`).join("");
      nodeSel.value = [...nodeSel.options].some((o) => o.value === prev) ? prev : defId;
      _podTtsNodeInited = true;
    }
    const vSel = $("podTtsVoice");
    if (vSel && Array.isArray(cfg.edge_voices)) {
      const prevV = vSel.value || cfg.default_voice || "zh-CN-XiaoxiaoNeural";
      vSel.innerHTML = cfg.edge_voices.map((v) => `<option value="${esc(v.id)}">${esc(v.label)}</option>`).join("");
      vSel.value = [...vSel.options].some((o) => o.value === prevV) ? prevV : "zh-CN-XiaoxiaoNeural";
      vSel.onchange = podPlayVoicePreview;
    }
    if ($("podVoicePreviewBtn")) $("podVoicePreviewBtn").onclick = podPlayVoicePreview;
    if ($("podTtsFallback")) $("podTtsFallback").checked = Boolean(cfg.fallback_to_edge !== false);
    if ($("podFileBitrate") && cfg.default_bitrate) $("podFileBitrate").value = cfg.default_bitrate;
    const listBox = $("podNodesList");
    if (listBox) {
      const nodes = cfg.nodes || [];
      if (!nodes.length) {
        listBox.innerHTML = `<div class="muted" style="font-size:12px">暂无远程节点，默认使用 NAS 内置 edge-tts</div>`;
      } else {
        listBox.innerHTML = nodes.map((n, idx) => `<div class="mini-row" style="gap:6px;flex-wrap:wrap">
          <div style="flex:1;min-width:0"><strong>${esc(n.name)}</strong> <span class="muted">${esc(n.url)}</span>${podRenderNodeStatusBadge(n.id)}</div>
          <div class="row-gap">
            <button type="button" class="btn btn-ghost btn-sm" data-pnode-probe="${idx}">测连通</button>
            <button type="button" class="btn btn-ghost btn-sm" data-pnode-del="${idx}">删除</button>
          </div>
        </div>`).join("");
        listBox.querySelectorAll("[data-pnode-probe]").forEach((b) => {
          b.onclick = async () => {
            const n = nodes[Number(b.dataset.pnodeProbe)];
            if (!n) return;
            _podNodeStatus[n.id] = { pending: true };
            podRenderTtsCfg(_podTtsCfg);
            try {
              const r = await api(`${POD_API}/tts/probe`, { method: "POST", body: JSON.stringify({ url: n.url }) });
              _podNodeStatus[n.id] = { ok: Boolean(r.ok), msg: r.message || (r.ok ? "在线" : "不可用") };
              podRenderTtsCfg(_podTtsCfg);
              toast(`${n.name}: ${r.message}`, 3500);
            } catch (e) {
              _podNodeStatus[n.id] = { ok: false, msg: e.message || "检测失败" };
              podRenderTtsCfg(_podTtsCfg);
              toast(e.message, 4000);
            }
          };
        });
        listBox.querySelectorAll("[data-pnode-del]").forEach((b) => {
          b.onclick = async () => {
            const idx = Number(b.dataset.pnodeDel);
            const nextNodes = nodes.filter((_, i) => i !== idx);
            const saved = await api(`${POD_API}/tts/config`, { method: "POST", body: JSON.stringify({ nodes: nextNodes }) });
            podRenderTtsCfg(saved);
            toast("已删除节点");
          };
        });
      }
    }
  };
  const podLoadTtsCfg = async () => {
    try { const cfg = await api(`${POD_API}/tts/config`); podRenderTtsCfg(cfg); } catch {}
  };
  podLoadTtsCfg();

  if ($("podTtsFallback")) {
    $("podTtsFallback").onchange = async () => {
      try {
        await api(`${POD_API}/tts/config`, { method: "POST", body: JSON.stringify({ fallback_to_edge: $("podTtsFallback").checked }) });
        toast("已保存回退设置");
      } catch (e) { toast(e.message); }
    };
  }
  if ($("podNodeProbeBtn")) {
    $("podNodeProbeBtn").onclick = async () => {
      const u = $("podNodeUrl").value.trim();
      const msgEl = $("podNodeProbeMsg");
      if (!u) { toast("请先填节点地址"); return; }
      if (msgEl) { msgEl.textContent = "检测中..."; msgEl.style.color = ""; }
      try {
        const r = await api(`${POD_API}/tts/probe`, { method: "POST", body: JSON.stringify({ url: u }) });
        if (msgEl) { msgEl.textContent = r.ok ? `在线 · ${r.message}` : `离线 · ${r.message}`; msgEl.style.color = r.ok ? "var(--ok)" : "var(--danger, #f87171)"; }
        toast(r.message, 3500);
      } catch (e) {
        if (msgEl) { msgEl.textContent = `离线 · ${e.message}`; msgEl.style.color = "var(--danger, #f87171)"; }
        toast(e.message, 4000);
      }
    };
  }
  if ($("podNodeAddBtn")) {
    $("podNodeAddBtn").onclick = async () => {
      const u = $("podNodeUrl").value.trim();
      if (!u) { toast("请先填节点地址"); return; }
      const nextNodes = [...(_podTtsCfg.nodes || []), {
        id: "node_" + Date.now().toString(36),
        name: $("podNodeName").value.trim() || "PC 语音节点",
        url: u,
        model: $("podNodeModel").value.trim() || "tts-1",
        voice: $("podNodeVoice").value.trim(),
      }];
      try {
        const saved = await api(`${POD_API}/tts/config`, { method: "POST", body: JSON.stringify({ nodes: nextNodes }) });
        podRenderTtsCfg(saved);
        $("podNodeName").value = ""; $("podNodeUrl").value = ""; $("podNodeModel").value = ""; $("podNodeVoice").value = "";
        toast("已添加 TTS 节点");
      } catch (e) { toast(e.message, 4000); }
    };
  }
  if ($("podFileConvertBtn")) {
    $("podFileConvertBtn").onclick = async () => {
      const sp = $("podFilePath").value.trim();
      if (!sp) { toast("请先选择 NAS 文件或直接上传本地文件"); return; }
      const btn = $("podFileConvertBtn"); btn.disabled = true;
      try {
        const r = await api(`${POD_API}/files/convert`, {
          method: "POST",
          body: JSON.stringify({
            source_path: sp,
            book_name: $("podFileBookName").value.trim(),
            folder_mode: $("podFolderMode") ? $("podFolderMode").value : "merge_book",
            combine_single: Boolean($("podCombineSingle") && $("podCombineSingle").checked),
            max_file_mb: Number(($("podMaxFileMb") && $("podMaxFileMb").value) || 200),
            audio_format: $("podFormat").value,
            bitrate: $("podFileBitrate").value,
            node_id: $("podTtsNode").value,
            voice: $("podTtsVoice").value,
            rate: Number($("podTtsRate").value || 0),
            limit: $("podFileLimit").value === "" ? 30 : Math.max(0, Number($("podFileLimit").value)),
          }),
        });
        toast(r.mode === "batch_books" ? `已依次入队 ${r.added} 本有声书` : "已加入有声书转换队列");
        podLoadState(); refreshHealth();
      } catch (e) { toast(e.message, 4500); } finally { btn.disabled = false; }
    };
  }
  if ($("podUploadFileInput")) {
    $("podUploadFileInput").onchange = async (ev) => {
      const f = ev.target.files && ev.target.files[0];
      if (!f) return;
      const fd = new FormData();
      fd.append("file", f);
      fd.append("book_name", $("podFileBookName").value.trim());
      fd.append("audio_format", $("podFormat").value);
      fd.append("bitrate", $("podFileBitrate").value);
      fd.append("node_id", $("podTtsNode").value);
      fd.append("voice", $("podTtsVoice").value);
      fd.append("rate", String($("podTtsRate").value || 0));
      fd.append("limit", String($("podFileLimit").value === "" ? 30 : Math.max(0, Number($("podFileLimit").value))));
      fd.append("combine_single", String(Boolean($("podCombineSingle") && $("podCombineSingle").checked)));
      fd.append("max_file_mb", String(($("podMaxFileMb") && $("podMaxFileMb").value) || 200));
      toast(`正在上传 ${f.name} 并加入转换队列...`, 4000);
      try {
        const res = await fetch(`${POD_API}/files/upload`, { method: "POST", body: fd });
        const d = await res.json();
        if (!res.ok) throw new Error(d.detail || "上传失败");
        $("podFilePath").value = d.uploaded_path || "";
        toast(`已上传并入队: ${f.name}`);
        podLoadState(); refreshHealth();
      } catch (e) { toast(e.message, 4500); }
      ev.target.value = "";
    };
  }

  // NAS 文件选择弹窗（复用 /api/media/roots 与 /api/media/list）
  const _podPicker = { root: "downloads", rel: "", parent: "" };
  const podLoadPicker = async () => {
    const qs = new URLSearchParams({ root: _podPicker.root, path: _podPicker.rel });
    const d = await api(`/api/media/list?${qs.toString()}`);
    _podPicker.parent = d.parent || "";
    _podPicker.curAbs = d.abs_path || "";
    $("podPickerPath").textContent = d.abs_path || (_podPicker.rel || "/");
    const box = $("podPickerList");
    const entries = (d.entries || []).filter((e) => e.is_dir || /\.(txt|md|epub|pdf|mp4|mkv|webm|avi|mov|m4v|ts|mp3|flac|wav|m4a|ogg)$/i.test(e.name));
    if (!entries.length) { box.innerHTML = `<div class="muted">此目录无可选文件</div>`; return; }
    box.innerHTML = entries.map((e, i) => `<div class="mini-row" style="cursor:pointer" data-pk-i="${i}">
      <span>${e.is_dir ? "📁" : "📄"} ${esc(e.name)}</span>
      <span class="muted">${e.is_dir ? "进入" : fmtSize(e.size)}</span>
    </div>`).join("");
    box.querySelectorAll("[data-pk-i]").forEach((row) => {
      row.onclick = () => {
        const e = entries[Number(row.dataset.pkI)];
        if (e.is_dir) { _podPicker.rel = e.rel_path || `${_podPicker.rel}/${e.name}`.replace(/^\/+/, ""); podLoadPicker(); }
        else {
          $("podFilePath").value = e.abs_path || `${d.abs_path.replace(/\/+$/, "")}/${e.name}`;
          $("podFilePickerModal").classList.add("hidden");
          toast(`已选择: ${e.name}`);
        }
      };
    });
  };
  if ($("podPickNasFileBtn")) {
    $("podPickNasFileBtn").onclick = async () => {
      try {
        const rr = await api("/api/media/roots");
        const roots = rr.roots || [];
        const sel = $("podPickerRoot");
        sel.innerHTML = roots.map((r) => `<option value="${esc(r.id)}">${esc(r.label || r.id)}</option>`).join("");
        _podPicker.root = sel.value || "downloads";
        _podPicker.rel = "";
        sel.onchange = () => { _podPicker.root = sel.value; _podPicker.rel = ""; podLoadPicker(); };
        $("podPickerUpBtn").onclick = () => { _podPicker.rel = _podPicker.parent || ""; podLoadPicker(); };
        if ($("podPickerUseDirBtn")) {
          $("podPickerUseDirBtn").onclick = () => {
            if (_podPicker.curAbs) {
              $("podFilePath").value = _podPicker.curAbs;
              $("podFilePickerModal").classList.add("hidden");
              toast(`已选择文件夹: ${_podPicker.curAbs}`);
            }
          };
        }
        $("podPickerCloseBtn").onclick = () => $("podFilePickerModal").classList.add("hidden");
        $("podFilePickerModal").onclick = (e) => { if (e.target === $("podFilePickerModal")) $("podFilePickerModal").classList.add("hidden"); };
        $("podFilePickerModal").classList.remove("hidden");
        await podLoadPicker();
      } catch (e) { toast(e.message, 4000); }
    };
  }

  // 有声书 / 播客
  const podRunSearch = async () => {
    const kw = String(($("podSearchKw") && $("podSearchKw").value) || "").trim();
    if (!kw) { toast("请输入播客搜索关键词"); return; }
    const src = $("podSearchSource") ? $("podSearchSource").value : "all";
    const panel = $("podSearchPanel"), status = $("podSearchStatus"), errEl = $("podSearchErrors"), grid = $("podSearchGrid");
    panel.classList.remove("hidden");
    status.textContent = "搜索中...";
    errEl.classList.add("hidden");
    grid.innerHTML = `<div class="muted">正在搜索多源有声内容...</div>`;
    $("podSearchBtn").disabled = true;
    try {
      const r = await api(`${POD_API}/search?` + new URLSearchParams({ q: kw, source: src, limit: "12" }).toString());
      const items = Array.isArray(r.items) ? r.items : [];
      const srcName = { itunes: "播客RSS", bilibili: "B站", youtube: "YouTube", archive: "Archive" };
      const errs = Object.entries(r.errors || {}).filter(([, v]) => v);
      if (errs.length) {
        errEl.classList.remove("hidden");
        errEl.textContent = errs.map(([k, v]) => `${srcName[k] || k}: ${v}`).join(" ｜ ");
      }
      status.textContent = `关键词「${kw}」共 ${items.length} 条`;
      if (!items.length) { grid.innerHTML = `<div class="muted">未找到相关节目</div>`; return; }
      const badgeStyle = {
        bilibili: ["bili", "", "B站"],
        youtube: ["yt", "", "YT"],
        itunes: ["yt", "background:rgba(139,92,246,.92)", "RSS"],
        archive: ["yt", "background:rgba(16,185,129,.92)", "Archive"],
      };
      grid.innerHTML = items.map((it, idx) => {
        const [bCls, bSty, bTxt] = badgeStyle[it.source] || ["yt", "background:rgba(139,92,246,.92)", "RSS"];
        const meta = [it.author, it.meta_extra].filter(Boolean).join(" · ");
        const cover = it.cover ? `<img class="vs-thumb" src="${esc(it.cover)}" loading="lazy" referrerpolicy="no-referrer" alt="" onerror="this.style.display='none'" />` : "";
        return `<div class="vs-card">
          <a class="vs-thumb-wrap" href="${esc(it.url)}" target="_blank" rel="noopener">
            ${cover}
            <span class="vs-badge-plat ${bCls}" style="${bSty}">${bTxt}</span>
          </a>
          <div class="vs-card-body">
            <a class="vs-card-title" href="${esc(it.url)}" target="_blank" rel="noopener" title="${esc(it.title)}">${esc(it.title)}</a>
            <div class="vs-card-meta" title="${esc(meta)}">${esc(meta || bTxt)}</div>
            <div class="vs-card-actions">
              <button type="button" class="btn ${it.is_subscribed ? "btn-ghost" : "btn-primary"} btn-sm" data-pod-act="sub" data-idx="${idx}" ${it.is_subscribed ? "disabled" : ""}>${it.is_subscribed ? "已订阅" : "订阅"}</button>
              <button type="button" class="btn btn-secondary btn-sm" data-pod-act="dl" data-idx="${idx}">转换</button>
            </div>
          </div>
        </div>`;
      }).join("");
      grid.querySelectorAll("[data-pod-act]").forEach((btn) => {
        btn.onclick = async () => {
          const it = items[Number(btn.dataset.idx)];
          if (!it) return;
          btn.disabled = true;
          try {
            const fmt = $("podFormat").value;
            const lim = Number($("podLimit").value || 15);
            if (btn.dataset.podAct === "sub") {
              await api(`${POD_API}/subscriptions/add`, { method: "POST", body: JSON.stringify({ url: it.url, book_name: it.title, audio_format: fmt, limit: lim, run_now: true }) });
              btn.textContent = "已订阅";
              toast(`已订阅「${it.title}」并入队`);
            } else {
              await api(`${POD_API}/queue/add`, { method: "POST", body: JSON.stringify({ urls: it.url, book_name: it.title, audio_format: fmt, limit: lim }) });
              btn.textContent = "已入队";
              toast(`已加入转换队列「${it.title}」`);
            }
            podLoadState(); refreshHealth();
          } catch (e) { toast(e.message, 4000); btn.disabled = false; }
        };
      });
    } catch (e) {
      status.textContent = "搜索失败";
      grid.innerHTML = `<div class="muted">${esc(e.message)}</div>`;
    } finally { $("podSearchBtn").disabled = false; }
  };
  if ($("podSearchBtn")) $("podSearchBtn").onclick = podRunSearch;
  if ($("podSearchKw")) $("podSearchKw").addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); podRunSearch(); } });
  if ($("podSearchClearBtn")) $("podSearchClearBtn").onclick = () => { $("podSearchKw").value = ""; $("podSearchGrid").innerHTML = ""; $("podSearchPanel").classList.add("hidden"); };
  if ($("podSearchCollapseBtn")) $("podSearchCollapseBtn").onclick = () => $("podSearchPanel").classList.add("hidden");

  $("podAddBtn").onclick = async () => {
    const btn = $("podAddBtn"); btn.disabled = true;
    try {
      const r = await api(`${POD_API}/queue/add`, {
        method: "POST",
        body: JSON.stringify({ urls: $("podUrls").value, book_name: $("podBookName").value, audio_format: $("podFormat").value, limit: Number($("podLimit").value || 15) }),
      });
      $("podUrls").value = ""; toast(`已入队 ${r.added} 项有声转换`); podLoadState(); refreshHealth();
    } catch (e) { toast(e.message, 4000); } finally { btn.disabled = false; }
  };
  $("podSubAddBtn").onclick = async () => {
    try {
      const r = await api(`${POD_API}/subscriptions/add`, {
        method: "POST",
        body: JSON.stringify({ url: $("podSubUrl").value, book_name: $("podSubBook").value, audio_format: $("podFormat").value, limit: Number($("podLimit").value || 15), run_now: true }),
      });
      $("podSubUrl").value = ""; $("podSubBook").value = ""; toast(`已添加 ${r.added} 个播客订阅`); podLoadState();
    } catch (e) { toast(e.message, 4000); }
  };
  $("podSyncNowBtn").onclick = async () => { const r = await api(`${POD_API}/subscriptions/sync-now`, { method: "POST" }); toast(`已触发同步，入队 ${r.enqueued} 项`); podLoadState(); };
  if ($("podPauseBtn")) {
    $("podPauseBtn").onclick = async () => {
      const curPaused = $("podPauseBtn").dataset.paused === "1";
      await api(`${POD_API}/queue/pause`, { method: "POST", body: JSON.stringify({ paused: !curPaused }) });
      toast(!curPaused ? "已暂停有声书队列" : "已恢复有声书队列");
      podLoadState();
    };
  }
  if ($("podLowPriorityBox")) {
    $("podLowPriorityBox").onchange = async () => {
      await api(`${POD_API}/queue/priority`, { method: "POST", body: JSON.stringify({ low_priority: $("podLowPriorityBox").checked }) });
      toast($("podLowPriorityBox").checked ? "已开启其他下载优先" : "已关闭其他下载优先");
      podLoadState();
    };
  }
  $("podClearPendingBtn").onclick = async () => { await api(`${POD_API}/queue/clear`, { method: "POST" }); podLoadState(); };
  $("podRefreshBtn").onclick = podLoadState;
  $("podClearLogsBtn").onclick = async () => { await api(`${POD_API}/logs/clear`, { method: "POST" }); podLoadState(); };
  if ($("setPodcastOutputMode")) {
    $("setPodcastOutputMode").onchange = async () => {
      try {
        const mode = $("setPodcastOutputMode").value;
        const saved = await api("/api/settings", { method: "POST", body: JSON.stringify({ podcast_output_mode: mode }) });
        state.settings = saved;
        toast("有声书落盘目录已保存");
        await podLoadState();
      } catch (e) { toast(`保存失败: ${e.message}`, 4000); }
    };
  }

  // 微博
  $("wbAddBtn").onclick = async () => {
    const btn = $("wbAddBtn"); btn.disabled = true;
    try {
      const r = await api(`${WB_API}/queue/add`, {
        method: "POST",
        body: JSON.stringify({ urls: $("wbUrls").value, media_filter: $("wbFilter").value, mode: $("wbMode").value, limit: Number($("wbLimit").value || 40) }),
      });
      $("wbUrls").value = ""; toast(`已入队 ${r.added} 项微博任务`); wbLoadState(); refreshHealth();
    } catch (e) { toast(e.message, 4000); } finally { btn.disabled = false; }
  };
  $("wbSubAddBtn").onclick = async () => {
    try {
      const r = await api(`${WB_API}/subscriptions/add`, {
        method: "POST",
        body: JSON.stringify({ url: $("wbSubUrl").value, label: $("wbSubLabel").value, media_filter: $("wbSubFilter").value, limit: Number($("wbLimit").value || 40), run_now: true }),
      });
      $("wbSubUrl").value = ""; $("wbSubLabel").value = ""; toast(`已添加 ${r.added} 个微博博主`); wbLoadState();
    } catch (e) { toast(e.message, 4000); }
  };
  $("wbSyncNowBtn").onclick = async () => { const r = await api(`${WB_API}/subscriptions/sync-now`, { method: "POST" }); toast(`已触发追更，入队 ${r.enqueued} 项`); wbLoadState(); };
  $("wbClearPendingBtn").onclick = async () => { await api(`${WB_API}/queue/clear`, { method: "POST" }); wbLoadState(); };
  $("wbRefreshBtn").onclick = wbLoadState;
  $("wbClearLogsBtn").onclick = async () => { await api(`${WB_API}/logs/clear`, { method: "POST" }); wbLoadState(); };
  $("wbCookieCloudBtn").onclick = async () => {
    const btn = $("wbCookieCloudBtn"); btn.disabled = true;
    try {
      toast("正在从 CookieCloud 同步微博 Cookie...");
      const r = await api("/api/cookiecloud/sync", { method: "POST", body: JSON.stringify({ targets: ["weibo"] }) });
      toast(r.message || "微博 Cookie 同步完成", 4500); wbLoadState();
    } catch (e) { toast(e.message, 4500); } finally { btn.disabled = false; }
  };

  // Telegram
  $("tgGoSettingsBtn").onclick = () => {
    const btn = document.querySelector('.nav-tab[data-tab="settings"]');
    if (btn) btn.click();
    if ($("tgAuthDetails")) $("tgAuthDetails").open = true;
  };
  if ($("tgAuthDetails")) {
    $("tgAuthDetails").addEventListener("toggle", () => { $("tgAuthDetails").dataset.userToggled = "1"; });
  }
  $("tgSendCodeBtn").onclick = async () => {
    const btn = $("tgSendCodeBtn"); btn.disabled = true;
    $("tgAuthHint").textContent = "正在连接 Telegram 发送验证码...";
    try {
      const r = await api(`${TG_API}/auth/send_code`, {
        method: "POST",
        body: JSON.stringify({ phone: $("tgPhoneInput").value, api_id: $("setTgApiId").value, api_hash: $("setTgApiHash").value, proxy_override: $("tgProxyOverride").value }),
      });
      $("tgAuthHint").textContent = r.message || "验证码已发送";
      toast(r.message || "验证码已发送", 6000); loadSettings(); tgLoadState();
    } catch (e) {
      $("tgAuthHint").textContent = `发送失败: ${e.message}`;
      toast(e.message, 5000);
    } finally { btn.disabled = false; }
  };
  $("tgResendCodeBtn").onclick = async () => {
    const btn = $("tgResendCodeBtn"); btn.disabled = true;
    try {
      const r = await api(`${TG_API}/auth/resend_code`, { method: "POST" });
      $("tgAuthHint").textContent = r.message || "已尝试重发";
      toast(r.message || "已尝试重发", 6000); tgLoadState();
    } catch (e) {
      $("tgAuthHint").textContent = `重发失败: ${e.message}`;
      toast(e.message, 5000);
    } finally { btn.disabled = false; }
  };
  $("tgVerifyBtn").onclick = async () => {
    const btn = $("tgVerifyBtn"); btn.disabled = true;
    try {
      const r = await api(`${TG_API}/auth/verify`, { method: "POST", body: JSON.stringify({ code: $("tgCodeInput").value, password: $("tg2faInput").value }) });
      $("tgCodeInput").value = ""; $("tg2faInput").value = "";
      $("tgAuthHint").textContent = r.message || "验证成功";
      toast(r.message || "验证成功", 4500); tgLoadState();
    } catch (e) {
      $("tgAuthHint").textContent = `验证提示: ${e.message}`;
      toast(e.message, 5000); tgLoadState();
    } finally { btn.disabled = false; }
  };
  $("tgLogoutBtn").onclick = async () => {
    if (!confirm("确定注销当前 Telegram 会话吗？")) return;
    await api(`${TG_API}/auth/logout`, { method: "POST" }); toast("已注销会话"); tgLoadState();
  };
  if ($("tgSearchMode")) {
    $("tgSearchMode").addEventListener("change", () => {
      const isMsg = $("tgSearchMode").value === "messages";
      $("tgSearchTarget").classList.toggle("hidden", !isMsg);
      $("tgSearchKw").placeholder = isMsg ? "输入消息或文件名关键词..." : "输入频道名关键词（留空列出全部已加）...";
      if (isMsg && !$("tgSearchTarget").value && $("tgTargetInput").value) {
        $("tgSearchTarget").value = $("tgTargetInput").value;
      }
    });
  }
  const tgRunSearch = async () => {
    const mode = $("tgSearchMode") ? $("tgSearchMode").value : "dialogs";
    const kw = String(($("tgSearchKw") && $("tgSearchKw").value) || "").trim();
    const target = String(($("tgSearchTarget") && $("tgSearchTarget").value) || $("tgTargetInput").value || "").trim();
    if (mode === "messages" && !target) { toast("请先填写目标 @频道名 或先在上方选一个频道"); return; }
    if (mode === "messages" && !kw) { toast("请输入消息或文件关键词"); return; }
    const panel = $("tgSearchPanel"), status = $("tgSearchStatus"), box = $("tgSearchResults");
    panel.classList.remove("hidden");
    status.textContent = "搜索中...";
    box.innerHTML = `<div class="muted">正在查询 Telegram...</div>`;
    $("tgSearchBtn").disabled = true;
    try {
      const qs = new URLSearchParams({ mode, q: kw, target, limit: "25" });
      const r = await api(`${TG_API}/search?${qs.toString()}`);
      const items = Array.isArray(r.items) ? r.items : [];
      status.textContent = mode === "messages" ? `频道 ${target} 匹配 ${items.length} 条消息` : `匹配 ${items.length} 个已加频道/群组`;
      if (!items.length) { box.innerHTML = `<div class="muted">未找到匹配结果</div>`; return; }
      if (mode === "dialogs") {
        box.innerHTML = items.map((d, idx) => `<div class="mini-row" style="gap:8px;flex-wrap:wrap">
          <div style="min-width:0;flex:1">
            <span class="tag-mini tag-proxy" style="margin:0 6px 0 0">${d.kind === "channel" ? "频道" : "群组"}</span>
            <strong>${esc(d.title)}</strong>
            <span class="muted" style="margin-left:6px">${esc(d.target)}</span>
          </div>
          <div class="row-gap">
            <button type="button" class="btn btn-secondary btn-sm" data-tg-sact="use" data-idx="${idx}">填入/搜消息</button>
            <button type="button" class="btn ${d.is_subscribed ? "btn-ghost" : "btn-primary"} btn-sm" data-tg-sact="sub" data-idx="${idx}" ${d.is_subscribed ? "disabled" : ""}>${d.is_subscribed ? "已订阅" : "订阅"}</button>
          </div>
        </div>`).join("");
        box.querySelectorAll("[data-tg-sact]").forEach((btn) => {
          btn.onclick = async () => {
            const d = items[Number(btn.dataset.idx)];
            if (!d) return;
            if (btn.dataset.tgSact === "use") {
              $("tgTargetInput").value = d.target;
              $("tgSearchTarget").value = d.target;
              $("tgSearchMode").value = "messages";
              $("tgSearchTarget").classList.remove("hidden");
              $("tgSearchKw").value = "";
              $("tgSearchKw").placeholder = `在「${d.title}」中搜消息/文件...`;
              $("tgSearchKw").focus();
              toast(`已选中 ${d.title}`);
            } else {
              btn.disabled = true;
              try {
                await api(`${TG_API}/subscriptions/add`, { method: "POST", body: JSON.stringify({ target: d.target, label: d.title, media_filter: $("tgMediaFilter").value, limit: Number($("tgLimit").value || 100), run_now: true }) });
                btn.textContent = "已订阅";
                toast(`已订阅「${d.title}」`);
                tgLoadState();
              } catch (e) { toast(e.message, 4000); btn.disabled = false; }
            }
          };
        });
      } else {
        const typeMap = { video: "视频", photo: "图片", audio: "音频", document: "文件", text: "文本" };
        box.innerHTML = items.map((m, idx) => {
          const desc = m.filename || m.text || "(无文字内容)";
          const sz = m.size_bytes ? ` · ${fmtSize(m.size_bytes)}` : "";
          return `<div class="mini-row" style="gap:8px;flex-wrap:wrap">
            <div style="min-width:0;flex:1">
              <span class="tag-mini" style="margin:0 6px 0 0">${typeMap[m.media_type] || m.media_type}</span>
              <span>${esc(desc)}</span>
              <span class="muted" style="margin-left:6px">#${m.id} · ${esc(m.date)}${sz}</span>
            </div>
            ${m.has_media ? `<button type="button" class="btn btn-primary btn-sm" data-tg-msg-dl="${idx}">下载</button>` : `<span class="muted">无附件</span>`}
          </div>`;
        }).join("");
        box.querySelectorAll("[data-tg-msg-dl]").forEach((btn) => {
          btn.onclick = async () => {
            const m = items[Number(btn.dataset.tgMsgDl)];
            if (!m) return;
            btn.disabled = true;
            btn.textContent = "下载中...";
            try {
              const res = await api(`${TG_API}/messages/download`, { method: "POST", body: JSON.stringify({ target: m.target, message_id: m.id }) });
              btn.textContent = "已完成";
              toast(`已下载: ${res.filename}`);
              tgLoadState();
            } catch (e) { toast(e.message, 4500); btn.disabled = false; btn.textContent = "下载"; }
          };
        });
      }
    } catch (e) {
      status.textContent = "查询失败";
      box.innerHTML = `<div class="muted">${esc(e.message)}</div>`;
    } finally { $("tgSearchBtn").disabled = false; }
  };
  if ($("tgSearchBtn")) $("tgSearchBtn").onclick = tgRunSearch;
  if ($("tgSearchKw")) $("tgSearchKw").addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); tgRunSearch(); } });
  if ($("tgSearchClearBtn")) $("tgSearchClearBtn").onclick = () => { $("tgSearchKw").value = ""; $("tgSearchResults").innerHTML = ""; $("tgSearchPanel").classList.add("hidden"); };
  if ($("tgSearchCollapseBtn")) $("tgSearchCollapseBtn").onclick = () => $("tgSearchPanel").classList.add("hidden");

  $("tgLoadDialogsBtn").onclick = async () => {
    try {
      toast("正在加载已加入频道与群组...");
      const r = await api(`${TG_API}/dialogs`);
      const sel = $("tgDialogSelect");
      sel.innerHTML = `<option value="">-- 请选择已加入的频道 / 群组（共 ${(r.dialogs || []).length} 个）--</option>`;
      for (const d of (r.dialogs || [])) {
        const opt = document.createElement("option");
        opt.value = d.target;
        opt.dataset.title = d.title;
        opt.textContent = `[${d.kind === "channel" ? "频道" : "群组"}] ${d.title} (${d.target})`;
        sel.appendChild(opt);
      }
      toast(`已加载 ${(r.dialogs || []).length} 个频道/群组`);
    } catch (e) { toast(e.message, 4500); }
  };
  $("tgDialogSelect").onchange = () => {
    const sel = $("tgDialogSelect");
    if (sel.value) {
      $("tgTargetInput").value = sel.value;
      $("tgSubTarget").value = sel.value;
      const opt = sel.options[sel.selectedIndex];
      if (opt && opt.dataset.title) $("tgSubLabel").value = opt.dataset.title;
    }
  };
  $("tgAddBtn").onclick = async () => {
    const btn = $("tgAddBtn"); btn.disabled = true;
    try {
      const sel = $("tgDialogSelect");
      const opt = sel.selectedIndex >= 0 ? sel.options[sel.selectedIndex] : null;
      const lbl = (opt && opt.value === $("tgTargetInput").value.trim() && opt.dataset.title) ? opt.dataset.title : "";
      await api(`${TG_API}/queue/add`, { method: "POST", body: JSON.stringify({ target: $("tgTargetInput").value, label: lbl, media_filter: $("tgMediaFilter").value, limit: Number($("tgLimit").value || 50) }) });
      toast("已加入 Telegram 归档队列"); tgLoadState(); refreshHealth();
    } catch (e) { toast(e.message, 4000); } finally { btn.disabled = false; }
  };
  $("tgSubAddBtn").onclick = async () => {
    try {
      await api(`${TG_API}/subscriptions/add`, { method: "POST", body: JSON.stringify({ target: $("tgSubTarget").value, label: $("tgSubLabel").value, media_filter: $("tgSubFilter").value, limit: Number($("tgLimit").value || 100), run_now: true }) });
      $("tgSubTarget").value = ""; $("tgSubLabel").value = ""; toast("已添加 Telegram 订阅监控"); tgLoadState();
    } catch (e) { toast(e.message, 4000); }
  };
  $("tgSyncNowBtn").onclick = async () => { const r = await api(`${TG_API}/subscriptions/sync-now`, { method: "POST" }); toast(`已触发归档，入队 ${r.enqueued} 个频道`); tgLoadState(); };
  $("tgClearPendingBtn").onclick = async () => { await api(`${TG_API}/queue/clear`, { method: "POST" }); tgLoadState(); };
  $("tgRefreshBtn").onclick = tgLoadState;
  $("tgClearLogsBtn").onclick = async () => { await api(`${TG_API}/logs/clear`, { method: "POST" }); tgLoadState(); };

  // 智能快捷投递 & iOS 快捷指令指引
  $("ingestSubmitBtn").onclick = async () => {
    const btn = $("ingestSubmitBtn"); btn.disabled = true;
    try {
      const r = await api("/api/ingest", {
        method: "POST",
        body: JSON.stringify({ text: $("ingestTextInput").value, target: $("ingestTargetHint").value, media_filter: $("ingestWbFilter").value }),
      });
      $("ingestTextInput").value = ""; toast(r.message || "已分流投递", 4500); genLoadTasks(); refreshHealth();
    } catch (e) { toast(e.message, 4500); } finally { btn.disabled = false; }
  };
  $("copyIngestGuideBtn").onclick = async () => {
    const tok = $("setIngestToken").value.trim();
    const guide = `URL: ${location.origin}/api/ingest\n方法: POST (JSON)\n请求体: {"text": "<剪贴板或分享链接>"${tok ? `, "token": "${tok}"` : ""}}`;
    try { await navigator.clipboard.writeText(guide); toast("已复制 iOS 快捷指令配置参数到剪贴板", 4000); }
    catch { prompt("请复制下方快捷指令配置参数：", guide); }
  };

  // Generic
  $("genAddBtn").onclick = async () => {
    try {
      await api(`${GEN_API}/tasks/add`, { method: "POST", body: JSON.stringify({ url: $("genUrl").value, mode: $("genMode").value, title: $("genTitle").value, subdir: $("genSubdir").value, use_proxy: $("genProxy").checked, no_playlist: $("genNoPlaylist").checked, referer: $("genReferer").value }) });
      $("genUrl").value = ""; $("genTitle").value = ""; toast("已提交通用测试任务"); genLoadTasks(); refreshHealth();
    } catch (e) { toast(e.message, 4000); }
  };
  $("genRefreshBtn").onclick = genLoadTasks;

  // Unified Queue
  $("uqEngine").onchange = uqLoad;
  $("uqStatus").onchange = uqLoad;
  $("uqRefreshBtn").onclick = uqLoad;
  $("uqClearHcBtn").onclick = async () => { const r = await api(`${HC_API}/tasks/clear_finished`, { method: "POST" }); toast(`已清理 ${r.removed} 条`); uqLoad(); };
  if ($("uqClearQueuedBtn")) {
    $("uqClearQueuedBtn").onclick = async () => {
      if (!confirm("确定清空 Happy Capy 所有排队中的任务吗？（已完成与正在下载的任务不受影响）")) return;
      const r = await api(`${HC_API}/tasks/clear_queued`, { method: "POST" });
      toast(`已清空排队中任务 ${r.removed} 条`);
      uqLoad();
      refreshHealth();
    };
  }
  mfBindEvents();
  hsBindEvents();
  huBindEvents();
  hbBindEvents();

  // Settings
  async function persistSettingsFromForm() {
    const payload = {
      proxy_url: $("setProxyUrl").value.trim(),
      hc_widgets_url: $("setHcWidgets").value.trim(),
      hc_max_concurrent: Number($("setHcConc").value),
      hc_segment_threads: Number($("setHcThreads").value),
      hc_search_concurrency: Number($("setHcSearchConc").value),
      hc_search_timeout_sec: Number($("setHcSearchTimeout").value),
      hc_batch_soft_limit: Number($("setHcBatchLimit").value),
      global_min_free_gb: $("setGlobalMinFreeGb") ? Math.max(0, Number($("setGlobalMinFreeGb").value || 0)) : 100,
      hc_min_free_gb: $("setGlobalMinFreeGb") ? Math.max(0, Number($("setGlobalMinFreeGb").value || 0)) : 100,
      hc_folder_template: $("setHcFolder").value,
      hc_pc_transcode_enabled: $("setHcPcTranscodeEnabled") ? $("setHcPcTranscodeEnabled").checked : true,
      hc_pc_transcode_url: $("setHcPcTranscodeUrl") ? $("setHcPcTranscodeUrl").value.trim() : "",
      hc_pc_transcode_token: $("setHcPcTranscodeToken") ? $("setHcPcTranscodeToken").value.trim() : "",
      hc_pc_wol_mac: $("setHcPcWolMac") ? $("setHcPcWolMac").value.trim() : "",
      hc_pc_wol_broadcast: $("setHcPcWolBroadcast") ? ($("setHcPcWolBroadcast").value.trim() || "255.255.255.255") : "255.255.255.255",
      generic_max_concurrent: Number($("setGenConc").value),
      generic_subdir: $("setGenSubdir").value.trim() || "通用",
      cookiecloud_url: $("setCookieCloudUrl").value.trim(),
      cookiecloud_uuid: $("setCookieCloudUuid").value.trim(),
      cookiecloud_auto_sync: $("setCookieCloudAutoSync").checked,
      emby_nfo_enabled: $("setEmbyNfo").checked,
      ingest_token: $("setIngestToken").value.trim(),
      podcast_output_mode: $("setPodcastOutputMode").value,
      tg_api_id: $("setTgApiId").value.trim(),
    };
    const pwdVal = $("setCookieCloudPassword").value.trim();
    if (pwdVal) payload.cookiecloud_password = pwdVal;
    const tgHashVal = $("setTgApiHash").value.trim();
    if (tgHashVal) payload.tg_api_hash = tgHashVal;
    const saved = await api("/api/settings", { method: "POST", body: JSON.stringify(payload) });
    state.settings = saved;
    await loadSettings();
    hcRenderHeader();
    return saved;
  }

  $("saveSettingsBtn").onclick = async () => {
    const btn = $("saveSettingsBtn");
    btn.disabled = true;
    try {
      await persistSettingsFromForm();
      $("cookieCloudSyncMsg").textContent = "设置已保存";
      toast("设置已保存");
    } catch (e) {
      $("cookieCloudSyncMsg").textContent = `保存失败: ${e.message}`;
      toast(e.message, 4000);
    } finally { btn.disabled = false; }
  };

  $("syncCookieCloudSettingsBtn").onclick = async () => {
    const btn = $("syncCookieCloudSettingsBtn");
    btn.disabled = true;
    $("cookieCloudSyncMsg").textContent = "正在连接 CookieCloud 并同步抖音与 X Cookie...";
    try {
      await persistSettingsFromForm();
      toast("正在连接 CookieCloud 并同步抖音与 X Cookie...");
      const r = await api("/api/cookiecloud/sync", { method: "POST", body: JSON.stringify({}) });
      const msg = r.message || "CookieCloud 同步完成";
      $("cookieCloudSyncMsg").textContent = msg;
      toast(msg, 5000);
      await Promise.allSettled([dyLoadState(), gdlLoadState(), vsLoadState(), wbLoadState()]);
    } catch (e) {
      $("cookieCloudSyncMsg").textContent = `同步失败: ${e.message}`;
      toast(e.message, 5000);
    } finally { btn.disabled = false; }
  };
}

async function init() {
  init._done = false;
  if ($("ingestEndpointUrl")) $("ingestEndpointUrl").textContent = `POST ${location.origin}/api/ingest`;
  bindEvents();
  const savedUi = restoreUiStateFields();
  init._done = true;
  const targetTab = savedUi.tab && $("tab-" + savedUi.tab) ? savedUi.tab : "generic";
  activateTab(targetTab, true);

  // 并发拉取首屏基础数据，彻底消除串行等待
  const tasks = [
    loadSettings().catch((e) => console.error("loadSettings failed", e)),
    refreshHealth().catch(() => {}),
    api("/api/ui-prefs").then((prefs) => {
      _uiPrefsLoaded = true;
      if (!prefs) return;
      // 同步组件排序：服务端有值则覆盖本地；服务端为空且本地已有则自动上报初始化
      const srvOrder = Array.isArray(prefs.hc_provider_order) ? prefs.hc_provider_order.map(String) : [];
      const locOrder = hcLoadSavedOrder();
      if (srvOrder.length) {
        try { localStorage.setItem(HC_ORDER_KEY, JSON.stringify(srvOrder)); } catch {}
      } else if (locOrder.length) {
        scheduleSyncUiPrefsToServer({ hc_provider_order: locOrder });
      }
      // 同步偏好类表单字段（不影响各端独立输入框与滚动位置）
      const srvFields = prefs.fields || {};
      for (const id of SYNC_PREF_FIELD_IDS) {
        if (!(id in srvFields)) continue;
        const el = $(id);
        if (!el) continue;
        if (el.type === "checkbox") el.checked = Boolean(srvFields[id]);
        else el.value = String(srvFields[id]);
      }
      if (state.hc.providers && state.hc.providers.length) hcRenderProviders();
      if (srvFields.vsSearchHistory) {
        try {
          const parsedHist = JSON.parse(String(srvFields.vsSearchHistory));
          if (Array.isArray(parsedHist)) {
            vsSearchState.history = parsedHist.map((x) => String(x || "").trim()).filter(Boolean).slice(0, 12);
            vsRenderSearchHistory();
          }
        } catch {}
      }
      if (srvFields.hcWatchHistory) {
        try {
          const parsedWh = JSON.parse(String(srvFields.hcWatchHistory));
          if (parsedWh && typeof parsedWh === "object") {
            hcpMergeWatchHistory(parsedWh);
          }
        } catch {}
      }
      if (srvFields.playerPrefs) {
        try {
          const pp = JSON.parse(String(srvFields.playerPrefs));
          if (pp && typeof pp === "object") _playerApplyPrefs(pp, false);
        } catch {}
      }
      if (srvFields.hcCatPages) {
        try {
          const mp = JSON.parse(String(srvFields.hcCatPages));
          if (mp && typeof mp === "object") _hcMergeCatPages(mp);
        } catch {}
      }
    }).catch(() => { _uiPrefsLoaded = true; }),
    api(`${HC_API}/providers`).then((p) => {
      state.hc.providers = p.providers || [];
      if (!state.hc.providers.length) return;
      hcRenderProviders();
      const savedPid = savedUi.hc && savedUi.hc.curPid;
      const matched = savedPid ? state.hc.providers.find((x) => x.id === savedPid) : null;
      const target = matched || state.hc.providers.find((x) => !x.is_live) || state.hc.providers[0];
      if (!target) return;
      state.hc.curPid = target.id;
      state.hc.curCatId = (matched && savedUi.hc && savedUi.hc.curCatId) || "__home__";
      state.hc.curCatTitle = (matched && savedUi.hc && savedUi.hc.curCatTitle) || "推荐/最新";
      state.hc.page = (matched && savedUi.hc && Math.max(1, Number(savedUi.hc.page || 1))) || 1;
      hcRenderProviders();
      hcRenderHeader();
      hcRenderCats();
      // 仅在当前停留在 Happy Capy 页签时才立刻请求组件首页（避免拖慢其他页签首屏）
      if (state.tab === "hc") hcLoadBrowse();
    }).catch((e) => console.error("providers init failed", e)),
  ];
  if (targetTab === "generic") {
    tasks.push(genLoadTasks().catch((e) => console.error("genLoadTasks failed", e)));
  }
  await Promise.allSettled(tasks);

  let _polling = false;
  setInterval(async () => {
    if (_polling) return;
    _polling = true;
    try {
      const jobs = [refreshHealth()];
      if (state.tab === "gdl") jobs.push(gdlLoadState());
      if (state.tab === "dy") jobs.push(dyLoadState());
      if (state.tab === "vs") jobs.push(vsLoadState());
      if (state.tab === "pod") jobs.push(podLoadState());
      if (state.tab === "wb") jobs.push(wbLoadState());
      if (state.tab === "tg") jobs.push(tgLoadState());
      if (state.tab === "generic") jobs.push(genLoadTasks());
      if (state.tab === "queue") jobs.push(uqLoad());
      await Promise.allSettled(jobs);
    } finally {
      _polling = false;
    }
  }, 4000);
}

// ---------- NAS 多格式文件浏览与统一播放/阅读弹窗 ----------
const mfState = {
  root: "downloads",
  path: "",
  filter: "all",
  sort: "mtime",
  q: "",
};
const mvState = {
  items: [],
  idx: 0,
  title: "",
  currentUrl: "",
};

const MF_ICON = {
  dir: "📁",
  video: "🎬",
  audio: "🎵",
  pdf: "📕",
  text: "📄",
  ebook: "📘",
};
const MF_KIND_LABEL = {
  dir: "文件夹",
  video: "视频",
  audio: "音频",
  pdf: "PDF",
  text: "文本",
  ebook: "电子书",
};

function _mfStreamUrl(it, isDownload = false) {
  const p = new URLSearchParams();
  if (it.abs_path) p.set("abs_path", it.abs_path);
  else {
    p.set("root", it.root || mfState.root);
    p.set("path", it.path || "");
  }
  if (isDownload) p.set("download", "true");
  return `/api/media/stream?${p.toString()}`;
}

function _mfFmtTime(ts) {
  if (!ts) return "";
  const d = new Date(Number(ts) * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

async function mfLoadDir() {
  const listEl = $("mfList");
  const crumbEl = $("mfBreadcrumbs");
  if (!listEl || !crumbEl) return;
  listEl.innerHTML = `<div class="muted" style="padding:12px 4px;">加载目录中...</div>`;
  try {
    const qs = new URLSearchParams({
      root: mfState.root,
      path: mfState.path,
      filter: mfState.filter,
      sort: mfState.sort,
      q: mfState.q,
    });
    const d = await api(`/api/media/list?${qs}`);
    mfState.path = d.path || "";
    if ($("mfUpBtn")) $("mfUpBtn").disabled = !mfState.path;

    // 渲染面包屑
    crumbEl.innerHTML = "";
    const rootTitle = mfState.root === "audiobooks" ? "有声书 / 音频" : "下载目录";
    const mkCrumb = (label, targetPath, isCur) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "mf-crumb" + (isCur ? " current" : "");
      b.textContent = label;
      if (!isCur) {
        b.onclick = () => { mfState.path = targetPath; mfLoadDir(); };
      }
      return b;
    };
    const crumbs = d.breadcrumbs || [];
    crumbEl.appendChild(mkCrumb(rootTitle, "", crumbs.length === 0));
    crumbs.forEach((c, i) => {
      const sep = document.createElement("span");
      sep.textContent = "/";
      crumbEl.appendChild(sep);
      crumbEl.appendChild(mkCrumb(c.name, c.path, i === crumbs.length - 1));
    });

    const entries = d.entries || [];
    if (!d.exists) {
      listEl.innerHTML = `<div class="muted" style="padding:12px 4px;">该目录在容器内尚不存在</div>`;
      return;
    }
    if (!entries.length) {
      listEl.innerHTML = `<div class="muted" style="padding:12px 4px;">当前目录暂无匹配的视频 / 音乐 / 文档文件</div>`;
      return;
    }

    listEl.innerHTML = "";
    const playableSiblings = entries.filter((e) => !e.is_dir && (e.kind === "video" || e.kind === "audio"));

    for (const en of entries) {
      const row = document.createElement("div");
      row.className = "mf-row";
      const icon = document.createElement("div");
      icon.className = `mf-icon kind-${en.kind}`;
      icon.textContent = MF_ICON[en.kind] || "📦";

      const info = document.createElement("div");
      info.className = "mf-info";
      const metaParts = [MF_KIND_LABEL[en.kind] || en.ext || "文件"];
      if (!en.is_dir && en.size > 0) metaParts.push(fmtSize(en.size));
      if (en.mtime) metaParts.push(_mfFmtTime(en.mtime));
      info.innerHTML = `<div class="mf-name" title="${esc(en.name)}">${esc(en.name)}</div><div class="mf-sub">${esc(metaParts.join(" · "))}</div>`;

      const acts = document.createElement("div");
      acts.className = "mf-actions";

      if (en.is_dir) {
        const playAllBtn = document.createElement("button");
        playAllBtn.type = "button";
        playAllBtn.className = "btn btn-primary btn-sm";
        playAllBtn.textContent = "连播";
        playAllBtn.title = "直接展开并播放此文件夹内的音视频/文档";
        playAllBtn.onclick = (ev) => {
          ev.stopPropagation();
          mvOpenByRel(en.root, en.path, en.name);
        };
        acts.appendChild(playAllBtn);
        row.onclick = () => { mfState.path = en.path; mfLoadDir(); };
      } else {
        const openBtn = document.createElement("button");
        openBtn.type = "button";
        openBtn.className = "btn btn-secondary btn-sm";
        openBtn.textContent = (en.kind === "video" || en.kind === "audio") ? "播放" : "打开";
        openBtn.onclick = (ev) => {
          ev.stopPropagation();
          _mfOpenFileEntry(en, playableSiblings);
        };
        acts.appendChild(openBtn);
        row.onclick = () => _mfOpenFileEntry(en, playableSiblings);
      }

      row.append(icon, info, acts);
      listEl.appendChild(row);
    }

    if (d.truncated) {
      const tip = document.createElement("div");
      tip.className = "muted";
      tip.style.padding = "6px 4px";
      tip.textContent = "目录条目超过 1000 项，仅显示前 1000 项，可用上方筛选框缩小范围。";
      listEl.appendChild(tip);
    }
  } catch (err) {
    listEl.innerHTML = `<div class="task-err" style="padding:10px;">目录加载失败：${esc(err.message)}</div>`;
  }
}

function _mfOpenFileEntry(en, siblings) {
  if ((en.kind === "video" || en.kind === "audio") && siblings && siblings.length > 1) {
    const idx = Math.max(0, siblings.findIndex((s) => s.path === en.path));
    mvOpenPlaylist(siblings, idx, en.name);
  } else {
    mvOpenPlaylist([en], 0, en.name);
  }
}

function _mvResetStage() {
  const v = $("mvVideo");
  const a = $("mvAudio");
  const aw = $("mvAudioWrap");
  const p = $("mvPdf");
  const t = $("mvText");
  const fb = $("mvFallback");
  if (v) { try { v.pause(); } catch {} v.removeAttribute("src"); try { v.load(); } catch {} v.classList.add("hidden"); }
  if (a) { try { a.pause(); } catch {} a.removeAttribute("src"); try { a.load(); } catch {} }
  if (aw) aw.classList.add("hidden");
  if (p) { p.src = "about:blank"; p.classList.add("hidden"); }
  if (t) { t.textContent = ""; t.classList.add("hidden"); }
  if (fb) { fb.innerHTML = ""; fb.classList.add("hidden"); }
}

function mvClose() {
  _mvResetStage();
  const modal = $("mediaViewerModal");
  if (modal) modal.classList.add("hidden");
  mvState.items = [];
  mvState.idx = 0;
  mvState.currentUrl = "";
}

function _mvShowFallback(msg) {
  const fb = $("mvFallback");
  if (!fb) return;
  fb.innerHTML = `${esc(msg)}<div style="margin-top:10px;"><a class="btn btn-primary btn-sm" href="${esc(mvState.currentUrl)}" target="_blank" rel="noopener">新窗口打开 / 下载</a></div>`;
  fb.classList.remove("hidden");
}

async function _mvRenderCurrent() {
  const it = mvState.items[mvState.idx];
  if (!it) return;
  _mvResetStage();

  const streamUrl = _mfStreamUrl(it, false);
  const dlUrl = _mfStreamUrl(it, true);
  mvState.currentUrl = window.location.origin + streamUrl;

  if ($("mvTitle")) $("mvTitle").textContent = it.name || mvState.title || "播放预览";
  const metaParts = [MF_KIND_LABEL[it.kind] || it.ext || ""];
  if (it.size > 0) metaParts.push(fmtSize(it.size));
  if (mvState.items.length > 1) metaParts.push(`第 ${mvState.idx + 1} / ${mvState.items.length} 项`);
  if ($("mvMeta")) $("mvMeta").textContent = metaParts.filter(Boolean).join(" · ");
  if ($("mvDownloadBtn")) $("mvDownloadBtn").href = dlUrl;

  // 渲染播放列表
  const plWrap = $("mvPlaylistBar");
  const plBox = $("mvPlaylist");
  if (mvState.items.length > 1 && plWrap && plBox) {
    plWrap.classList.remove("hidden");
    if ($("mvPlaylistCount")) $("mvPlaylistCount").textContent = `共 ${mvState.items.length} 项`;
    if ($("mvPrevBtn")) $("mvPrevBtn").disabled = mvState.idx <= 0;
    if ($("mvNextBtn")) $("mvNextBtn").disabled = mvState.idx >= mvState.items.length - 1;
    plBox.innerHTML = "";
    mvState.items.forEach((row, i) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "mv-ep-btn" + (i === mvState.idx ? " active" : "");
      b.textContent = row.name;
      b.title = row.name;
      b.onclick = () => { mvState.idx = i; _mvRenderCurrent(); };
      plBox.appendChild(b);
    });
  } else if (plWrap) {
    plWrap.classList.add("hidden");
  }

  // 根据格式选择播放器/阅读器（异常隔离，绝不卡死页面）
  if (it.kind === "video") {
    const v = $("mvVideo");
    v.classList.remove("hidden");
    v.src = streamUrl;
    v.play().catch(() => {});
  } else if (it.kind === "audio") {
    const aw = $("mvAudioWrap");
    const a = $("mvAudio");
    $("mvAudioName").textContent = it.name || "";
    aw.classList.remove("hidden");
    a.src = streamUrl;
    a.play().catch(() => {});
  } else if (it.kind === "pdf") {
    const p = $("mvPdf");
    p.classList.remove("hidden");
    p.src = streamUrl;
  } else if (it.kind === "text") {
    const t = $("mvText");
    t.classList.remove("hidden");
    t.textContent = "加载文本中...";
    try {
      const qs = new URLSearchParams();
      if (it.abs_path) qs.set("abs_path", it.abs_path);
      else {
        qs.set("root", it.root || mfState.root);
        qs.set("path", it.path || "");
      }
      const res = await api(`/api/media/text?${qs.toString()}`);
      t.textContent = res.content || "(空文件)";
      if (res.truncated) {
        toast("文本超过 2MB，已自动截断预览，可点击右上角下载查看全文", 5000);
      }
    } catch (err) {
      t.classList.add("hidden");
      _mvShowFallback(`文本加载失败：${err.message}`);
    }
  } else {
    _mvShowFallback(`当前格式（${it.ext || "电子书"}）暂不支持浏览器内直接排版预览，请点击下方下载或使用外部阅读器打开。`);
  }
}

function mvOpenPlaylist(items, startIndex = 0, title = "") {
  if (!items || !items.length) { toast("没有可播放或预览的文件", 3000); return; }
  const idx = Math.max(0, Math.min(startIndex, items.length - 1));
  const cur = items[idx];
  // 统一播放器：所有视频文件一律走 mpv 风格 #hcPlayerModal，确保与 Happy Capy 界面完全一致
  if (cur && cur.kind === "video" && typeof hcOpenLocalPlaylist === "function") {
    hcOpenLocalPlaylist(items, idx, title);
    return;
  }
  mvState.items = items;
  mvState.idx = idx;
  mvState.title = title;
  $("mediaViewerModal").classList.remove("hidden");
  _mvRenderCurrent();
}

async function mvOpenByAbsPath(absPath, title = "") {
  if (!absPath) { toast("缺少文件路径", 3000); return; }
  try {
    const d = await api(`/api/media/playlist?abs_path=${encodeURIComponent(absPath)}`);
    if (!d.items || !d.items.length) { toast("未在路径下找到可播放的媒体文件", 3500); return; }
    mvOpenPlaylist(d.items, 0, title || d.title);
  } catch (err) {
    toast(`无法打开文件：${err.message}`, 4000);
  }
}

async function mvOpenByRel(root, path, title = "") {
  try {
    const qs = new URLSearchParams({ root, path });
    const d = await api(`/api/media/playlist?${qs.toString()}`);
    if (!d.items || !d.items.length) { toast("该文件夹内暂无可播放的视频/音频/文档", 3500); return; }
    mvOpenPlaylist(d.items, 0, title || d.title);
  } catch (err) {
    toast(`无法打开文件夹：${err.message}`, 4000);
  }
}

function mfBindEvents() {
  if ($("mfRootSel")) {
    $("mfRootSel").onchange = () => { mfState.root = $("mfRootSel").value; mfState.path = ""; mfLoadDir(); };
  }
  if ($("mfSortSel")) {
    $("mfSortSel").onchange = () => { mfState.sort = $("mfSortSel").value; mfLoadDir(); };
  }
  if ($("mfSearchKw")) {
    let timer = null;
    $("mfSearchKw").oninput = () => {
      clearTimeout(timer);
      timer = setTimeout(() => { mfState.q = $("mfSearchKw").value.trim(); mfLoadDir(); }, 250);
    };
  }
  if ($("mfUpBtn")) {
    $("mfUpBtn").onclick = () => {
      if (!mfState.path) return;
      const parts = mfState.path.split("/").filter(Boolean);
      parts.pop();
      mfState.path = parts.join("/");
      mfLoadDir();
    };
  }
  if ($("mfRefreshBtn")) $("mfRefreshBtn").onclick = () => mfLoadDir();
  document.querySelectorAll("#mfFilterBar .cat-chip").forEach((chip) => {
    chip.onclick = () => {
      document.querySelectorAll("#mfFilterBar .cat-chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      mfState.filter = chip.dataset.filter || "all";
      mfLoadDir();
    };
  });

  // 播放器弹窗事件与异常隔离
  if ($("mvCloseBtn")) $("mvCloseBtn").onclick = mvClose;
  if ($("mediaViewerModal")) {
    $("mediaViewerModal").addEventListener("click", (e) => {
      if (e.target === $("mediaViewerModal")) mvClose();
    });
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && $("mediaViewerModal") && !$("mediaViewerModal").classList.contains("hidden")) {
      mvClose();
    }
  });
  if ($("mvCopyUrlBtn")) {
    $("mvCopyUrlBtn").onclick = async () => {
      if (!mvState.currentUrl) return;
      _copyTextSafe(mvState.currentUrl, "已复制直链，可粘贴至外部播放器打开");
    };
  }
  if ($("mvCopySmbBtn")) {
    $("mvCopySmbBtn").onclick = () => {
      const cur = (mvState.items || [])[mvState.idx];
      const abs = (cur && cur.abs_path) || "";
      if (!abs) { toast("当前文件无 SMB 路径"); return; }
      _copyTextSafe(_toSmbPath(abs), "已复制 SMB 路径，可贴入资源管理器直接用本地软件打开");
    };
  }
  if ($("mvExtPlayerSel")) {
    $("mvExtPlayerSel").onchange = () => {
      const p = $("mvExtPlayerSel").value;
      $("mvExtPlayerSel").value = "";
      const cur = (mvState.items || [])[mvState.idx];
      const abs = (cur && cur.abs_path) || "";
      const mvEl = ($("mvVideo") && !$("mvVideo").classList.contains("hidden")) ? $("mvVideo") : $("mvAudio");
      const sec = mvEl ? Math.floor(Number(mvEl.currentTime || 0)) : 0;
      if (p && (mvState.currentUrl || abs)) _launchExternalPlayer(p, mvState.currentUrl, abs, sec);
    };
  }
  if ($("mvPrevBtn")) {
    $("mvPrevBtn").onclick = () => {
      if (mvState.idx > 0) { mvState.idx -= 1; _mvRenderCurrent(); }
    };
  }
  if ($("mvNextBtn")) {
    $("mvNextBtn").onclick = () => {
      if (mvState.idx < mvState.items.length - 1) { mvState.idx += 1; _mvRenderCurrent(); }
    };
  }
  const _handleMediaEnded = () => {
    const auto = $("mvAutoNextBox") ? $("mvAutoNextBox").checked : true;
    if (auto && mvState.idx < mvState.items.length - 1) {
      mvState.idx += 1;
      _mvRenderCurrent();
    }
  };
  if ($("mvVideo")) {
    _playerBindPersist($("mvVideo"));
    $("mvVideo").addEventListener("ended", _handleMediaEnded);
    if ($("mvAudio")) _playerBindPersist($("mvAudio"));
    if ($("mvAutoNextBox")) {
      $("mvAutoNextBox").checked = _playerReadPrefs().autoNext;
      $("mvAutoNextBox").onchange = () => _playerSavePrefs({ autoNext: $("mvAutoNextBox").checked }, true);
    }
    $("mvVideo").addEventListener("error", () => {
      const v = $("mvVideo");
      if (!v.getAttribute("src")) return;
      v.classList.add("hidden");
      _mvShowFallback("视频播放失败：可能是浏览器不支持该编码格式（如 H.265/MKV）或文件损坏，已安全释放解码器。可复制直链至外部播放器观看。");
    });
  }
  if ($("mvAudio")) {
    $("mvAudio").addEventListener("ended", _handleMediaEnded);
    $("mvAudio").addEventListener("error", () => {
      const a = $("mvAudio");
      if (!a.getAttribute("src")) return;
      $("mvAudioWrap").classList.add("hidden");
      _mvShowFallback("音频播放失败：当前浏览器可能不支持该编码格式，可点击下方下载或使用外部播放器。");
    });
  }
}

// ---------- 多季短剧全季选择与打包下载弹窗 ----------
const hsState = {
  providerId: "",
  providerTitle: "",
  originTitle: "",
  seasons: [],
  selected: new Set(),
};

function _hsUpdateCount() {
  const n = hsState.selected.size;
  if ($("hsSelectedCount")) $("hsSelectedCount").textContent = `已选 ${n} 季`;
  if ($("hsEnqueueBtn")) {
    $("hsEnqueueBtn").textContent = `下载所选季 (${n})`;
    $("hsEnqueueBtn").disabled = n === 0;
  }
}

function _hsRenderList() {
  const box = $("hsList");
  if (!box) return;
  if (!hsState.seasons.length) {
    box.innerHTML = `<div class="muted" style="padding:16px 8px;text-align:center;">未检索到同系列剧集，可尝试修改上方关键词后点「重新检索」</div>`;
    _hsUpdateCount();
    return;
  }
  box.innerHTML = "";
  for (const s of hsState.seasons) {
    const id = String(s.item_id);
    const checked = hsState.selected.has(id);
    const row = document.createElement("div");
    row.className = "hs-row" + (checked ? " selected" : "");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = checked;
    const toggle = () => {
      if (hsState.selected.has(id)) hsState.selected.delete(id);
      else hsState.selected.add(id);
      cb.checked = hsState.selected.has(id);
      row.classList.toggle("selected", cb.checked);
      _hsUpdateCount();
    };
    cb.onclick = (e) => { e.stopPropagation(); toggle(); };
    row.onclick = toggle;

    const img = document.createElement("img");
    img.className = "hs-cover";
    img.loading = "lazy";
    if (s.poster_url) img.src = s.poster_url;
    img.onerror = () => { img.style.visibility = "hidden"; };

    const info = document.createElement("div");
    info.className = "hs-info";
    const sNum = s.season_info && s.season_info.season_num ? `S${String(s.season_info.season_num).padStart(2, "0")}` : "";
    const statusHtml = s.has_update
      ? `<span class="status-tag st-resolving">有更新 (${s.downloaded_ep_count}→${s.latest_ep_count})</span>`
      : s.active
      ? `<span class="status-tag st-queued">队列中</span>`
      : s.downloaded
      ? `<span class="status-tag st-completed">已下载${s.downloaded_ep_count > 0 ? ` (${s.downloaded_ep_count}集)` : ""}</span>`
      : `<span class="status-tag st-canceled">未下载</span>`;
    const remarkTxt = s.remark || (s.latest_ep_count > 0 ? `全${s.latest_ep_count}集` : "");
    info.innerHTML = `<div class="hs-title" title="${esc(s.title)}">${sNum ? `<span class="tag-mini tag-proxy" style="margin:0 5px 0 0">${esc(sNum)}</span>` : ""}${esc(s.title)}</div>`
      + `<div class="hs-sub">${remarkTxt ? `<span>${esc(remarkTxt)}</span>` : ""}${statusHtml}</div>`;

    row.append(cb, img, info);
    box.appendChild(row);
  }
  _hsUpdateCount();
}

const _HC_SERIES_MERGE_KEY = "md_hc_series_merge_v1";

function _hsApplyMergeUi(mode, val, maxMb) {
  const m = ["none", "season", "duration", "episodes"].includes(mode) ? mode : "duration";
  if ($("hsMergeMode")) $("hsMergeMode").value = m;
  const wrap = $("hsMergeValWrap");
  const maxWrap = $("hsMergeMaxMb");
  const inp = $("hsMergeMin");
  const unit = $("hsMergeUnit");
  const tip = $("hsMergeTip");
  if (maxWrap) {
    maxWrap.classList.toggle("hidden", m === "none");
    if (maxMb !== undefined && maxMb !== null) maxWrap.value = String(maxMb);
  }
  if (m === "duration") {
    if (wrap) wrap.classList.remove("hidden");
    if (inp) { inp.max = "360"; inp.value = String(val || 60); }
    if (unit) unit.textContent = "分钟";
    if (tip) tip.textContent = "（三重校验后自动删原分集）";
  } else if (m === "episodes") {
    if (wrap) wrap.classList.remove("hidden");
    if (inp) { inp.max = "5000"; inp.value = String(val || 30); }
    if (unit) unit.textContent = "集";
    if (tip) tip.textContent = "（三重校验后自动删原分集）";
  } else if (m === "season") {
    if (wrap) wrap.classList.add("hidden");
    if (tip) tip.textContent = "（按季打包，超上限自动按集分卷并校验删原）";
  } else {
    if (wrap) wrap.classList.add("hidden");
    if (tip) tip.textContent = "（保留原始单集文件）";
  }
}

function _hsLoadSeriesMergePref(seriesKey) {
  try {
    const all = JSON.parse(localStorage.getItem(_HC_SERIES_MERGE_KEY) || "{}");
    const rec = all && seriesKey ? all[seriesKey] : null;
    if (rec && typeof rec === "object" && rec.mode) {
      _hsApplyMergeUi(rec.mode, rec.val, rec.maxMb);
      return;
    }
  } catch {}
  // 默认跟随主界面打包策略
  const qm = _hcGetQuickMergePrefs();
  const qmMax = $("hcQuickMergeMaxMb") ? Number($("hcQuickMergeMaxMb").value || 1024) : 1024;
  _hsApplyMergeUi(qm.mergeMode, qm.mergeValue, qmMax);
}

function _hsSaveSeriesMergePref() {
  if (!hsState.seriesBaseKey || !$("hsMergeMode")) return;
  try {
    const all = JSON.parse(localStorage.getItem(_HC_SERIES_MERGE_KEY) || "{}");
    const mode = $("hsMergeMode").value;
    const rawVal = $("hsMergeMin") ? Number($("hsMergeMin").value || 0) : 60;
    const val = mode === "episodes" ? Math.max(1, Math.min(5000, rawVal || 30)) : Math.max(1, Math.min(360, rawVal || 60));
    const maxMb = $("hsMergeMaxMb") ? Math.max(0, Number($("hsMergeMaxMb").value || 0)) : 1024;
    all[hsState.seriesBaseKey] = { mode, val, maxMb };
    const keys = Object.keys(all);
    if (keys.length > 200) {
      for (const k of keys.slice(0, keys.length - 200)) delete all[k];
    }
    localStorage.setItem(_HC_SERIES_MERGE_KEY, JSON.stringify(all));
  } catch {}
}

async function hsLoadSeasons(customKw = "") {
  const box = $("hsList");
  if (box) box.innerHTML = `<div class="muted" style="padding:16px 8px;text-align:center;">正在检索同系列剧集...</div>`;
  hsState.selected.clear();
  _hsUpdateCount();
  try {
    const qs = new URLSearchParams({
      provider_id: hsState.providerId,
      title: hsState.originTitle,
      keyword: customKw,
    });
    const d = await api(`${HC_API}/seasons?${qs.toString()}`);
    hsState.seasons = d.seasons || [];
    const baseName = (d.base_title || d.keyword || hsState.originTitle || "").trim();
    hsState.seriesBaseKey = `${hsState.providerId}::${baseName}`;
    if ($("hsSearchKw") && !customKw) $("hsSearchKw").value = d.base_title || d.keyword || "";
    if ($("hsMeta")) $("hsMeta").textContent = `${hsState.providerTitle} · 共找到 ${hsState.seasons.length} 部`;
    // 默认勾选所有未下载、未在队列中且非「疑似同名版」的季（只自动选推荐S01与正式季）
    for (const s of hsState.seasons) {
      if (!s.downloaded && !s.active && !s._alt_dup) hsState.selected.add(String(s.item_id));
    }
    _hsLoadSeriesMergePref(hsState.seriesBaseKey);
    _hsRenderList();
  } catch (err) {
    if (box) box.innerHTML = `<div class="task-err" style="padding:12px;">检索失败：${esc(err.message)}</div>`;
  }
}

/* ---------- Happy Capy 在线选集与多季连播播放器 ---------- */
const PLAYER_PREFS_KEY = "md_player_prefs_v1";
function _playerReadPrefs() {
  try {
    const d = JSON.parse(localStorage.getItem(PLAYER_PREFS_KEY) || "{}");
    return {
      volume: (typeof d.volume === "number" && d.volume >= 0 && d.volume <= 1) ? d.volume : 1.0,
      muted: Boolean(d.muted),
      playbackRate: (typeof d.playbackRate === "number" && d.playbackRate >= 0.25 && d.playbackRate <= 4) ? d.playbackRate : 1.0,
      autoNext: d.autoNext !== false,
    };
  } catch { return { volume: 1.0, muted: false, playbackRate: 1.0, autoNext: true }; }
}

function _playerSavePrefs(patch, syncServer = true) {
  const cur = _playerReadPrefs();
  const next = { ...cur, ...patch };
  try { localStorage.setItem(PLAYER_PREFS_KEY, JSON.stringify(next)); } catch {}
  if (syncServer) scheduleSyncUiPrefsToServer({ fields: { playerPrefs: JSON.stringify(next) } });
  return next;
}

function _playerApplyToEl(el) {
  if (!el) return;
  const p = _playerReadPrefs();
  try {
    el.volume = p.volume;
    el.muted = p.muted;
    el.playbackRate = p.playbackRate;
  } catch {}
}

function _playerApplyPrefs(obj, syncServer = false) {
  const p = _playerSavePrefs(obj, syncServer);
  for (const id of ["hcpVideo", "mvVideo", "mvAudio"]) _playerApplyToEl($(id));
  for (const cid of ["hcpAutoNext", "mvAutoNextBox"]) {
    if ($(cid)) $(cid).checked = Boolean(p.autoNext);
  }
}

function _playerBindPersist(el) {
  if (!el || el.dataset.prefsBound === "1") return;
  el.dataset.prefsBound = "1";
  let _applying = false;
  const apply = () => {
    _applying = true;
    _playerApplyToEl(el);
    setTimeout(() => { _applying = false; }, 120);
  };
  el.addEventListener("loadedmetadata", apply);
  el.addEventListener("canplay", apply);
  el.addEventListener("volumechange", () => {
    if (_applying) return;
    _playerSavePrefs({ volume: el.volume, muted: el.muted }, true);
  });
  el.addEventListener("ratechange", () => {
    if (_applying) return;
    if (el.playbackRate >= 0.25 && el.playbackRate <= 4) {
      _playerSavePrefs({ playbackRate: el.playbackRate }, true);
    }
  });
  apply();
}

const hcpState = {
  item: null,
  seasons: [],
  curSeasonIdx: 0,
  episodes: [],
  curEpIdx: 0, // 0-based in episodes
  rangeIdx: 0,
  rangeSize: 50,
  hls: null,
  prefetch: {}, // key: `${pid}|${iid}|${epNum}` -> resolve_play_url resp
  reqSeq: 0,
  pendingSeek: 0,
  saveTimer: null,
  localMode: false,
  locked: false,
  brightness: 100,
  fitMode: "contain", // contain | cover | fill
  gestureBound: false,
  gestureTimer: null,
  catQueue: null,
  catAutoTimer: null,
  preloadKey: "",
  preloadAbort: null,
  preloadDone: new Set(),
};
const _HCP_CAT_AUTONEXT_KEY = "md_hcp_cat_autonext_v1";

function _hcpIsCatAutoNextEnabled() {
  try {
    const v = localStorage.getItem(_HCP_CAT_AUTONEXT_KEY);
    if (v === "0") return false;
  } catch {}
  return true;
}

function _hcpSetCatAutoNext(on) {
  try { localStorage.setItem(_HCP_CAT_AUTONEXT_KEY, on ? "1" : "0"); } catch {}
  if ($("hcpCatAutoNext")) $("hcpCatAutoNext").checked = Boolean(on);
  if ($("hcpMenuCatAutoNextTxt")) $("hcpMenuCatAutoNextTxt").textContent = `分类连播：${on ? "开" : "关"}`;
}

function _hcpSyncCatQueueBtns() {
  const q = hcpState.catQueue;
  const hasQ = Boolean(q && Array.isArray(q.items) && q.items.length > 1 && !hcpState.localMode);
  const canPrev = hasQ && q.idx > 0;
  const canNext = hasQ && (q.idx + 1 < q.items.length || (!q.is_search && q.page < q.page_count));
  if ($("hcpPrevItemBtn")) {
    $("hcpPrevItemBtn").classList.toggle("hidden", !hasQ);
    $("hcpPrevItemBtn").disabled = !canPrev;
  }
  if ($("hcpNextItemBtn")) {
    $("hcpNextItemBtn").classList.toggle("hidden", !hasQ);
    $("hcpNextItemBtn").disabled = !canNext;
  }
  if ($("hcpTbNextItem")) {
    $("hcpTbNextItem").classList.toggle("hidden", !hasQ);
    $("hcpTbNextItem").disabled = !canNext;
  }
}

function _hcpFindNextMainEpIdx(fromIdx0) {
  const eps = hcpState.episodes || [];
  for (let i = fromIdx0 + 1; i < eps.length; i++) {
    if (eps[i] && !eps[i].is_rec) return i;
  }
  return -1;
}

function _hcpFindPrevMainEpIdx(fromIdx0) {
  const eps = hcpState.episodes || [];
  for (let i = fromIdx0 - 1; i >= 0; i--) {
    if (eps[i] && !eps[i].is_rec) return i;
  }
  return -1;
}

function _hcpGoPrevMainEp() {
  if (hcpState.localMode) {
    if (hcpState.curEpIdx > 0) _hcpPlayEpisode(hcpState.curEpIdx - 1, 0);
    return;
  }
  const prevIdx = _hcpFindPrevMainEpIdx(hcpState.curEpIdx);
  if (prevIdx >= 0) {
    _hcpPlayEpisode(prevIdx, 0);
  } else if (_hcpIsCatAutoNextEnabled() && hcpState.catQueue && hcpState.catQueue.idx > 0) {
    _hcpPlayInCategory(hcpState.catQueue.idx - 1, "已到本剧首集，切换上一部视频");
  } else {
    _hcpShowHud("已是第 1 集正片");
  }
}

function _hcpGoNextMainEp() {
  if (hcpState.localMode) {
    if (hcpState.curEpIdx + 1 < (hcpState.episodes || []).length) _hcpPlayEpisode(hcpState.curEpIdx + 1, 0);
    return;
  }
  const nextIdx = _hcpFindNextMainEpIdx(hcpState.curEpIdx);
  if (nextIdx >= 0) {
    _hcpPlayEpisode(nextIdx, 0);
  } else if (hcpState.curSeasonIdx + 1 < (hcpState.seasons || []).length) {
    toast("本季正片已结束，切换下一季");
    _hcpSwitchSeason(hcpState.curSeasonIdx + 1, true);
  } else if (_hcpIsCatAutoNextEnabled() && hcpState.catQueue) {
    _hcpPlayInCategory(hcpState.catQueue.idx + 1, "已跳过推荐，切换下一部正片");
  } else {
    _hcpShowHud("已是最后一集正片");
  }
}

async function _hcpPrefetchNextCatPage() {
  const q = hcpState.catQueue;
  if (!q || q.is_search || q.loadingMore || !q.provider_id) return false;
  if (q.page >= q.page_count) return false;
  q.loadingMore = true;
  const nextPg = q.page + 1;
  try {
    const qs = new URLSearchParams({
      provider_id: q.provider_id,
      category_id: q.category_id || "",
      category_title: q.category_title || "",
      page: String(nextPg),
      refresh: "false",
    });
    const res = await fetch(`${HC_API}/browse?${qs}`);
    if (!res.ok) return false;
    const d = await res.json();
    const newItems = Array.isArray(d.items) ? d.items : [];
    q.page = Number(d.page || nextPg);
    q.page_count = Math.max(q.page_count, Number(d.page_count || q.page));
    const seen = new Set(q.items.map((x) => `${x.provider_id}|${x.item_id}`));
    let added = 0;
    for (const it of newItems) {
      const k = `${it.provider_id}|${it.item_id}`;
      if (!seen.has(k)) {
        seen.add(k);
        q.items.push(it);
        added += 1;
      }
    }
    _hcpSyncCatQueueBtns();
    return added > 0;
  } catch {
    return false;
  } finally {
    if (hcpState.catQueue === q) q.loadingMore = false;
  }
}

async function _hcpPlayInCategory(nextIdx, reasonMsg = "") {
  const q = hcpState.catQueue;
  if (!q || !Array.isArray(q.items)) return false;
  clearTimeout(hcpState.catAutoTimer);
  if (nextIdx >= q.items.length && !q.is_search && q.page < q.page_count) {
    _hcpSetOverlay("正在加载分类下一页...");
    await _hcpPrefetchNextCatPage();
  }
  if (nextIdx < 0 || nextIdx >= q.items.length) {
    if (reasonMsg) toast("当前分类已全部播放完毕");
    _hcpSyncCatQueueBtns();
    return false;
  }
  const target = q.items[nextIdx];
  q.idx = nextIdx;
  if (reasonMsg) toast(reasonMsg, 2200);
  // 接近队尾（剩余 <= 2 部）时提前静默拉取下一页
  if (!q.is_search && q.page < q.page_count && q.items.length - q.idx <= 2) {
    _hcpPrefetchNextCatPage().catch(() => {});
  }
  hcpState.prefetch = {};
  hcpState.seasons = [{
    provider_id: target.provider_id,
    provider_title: target.provider_title,
    item_id: target.item_id,
    title: target.title,
    label: "当前季",
    raw: target,
  }];
  hcpState.curSeasonIdx = 0;
  _hcpSyncCatQueueBtns();
  await _hcpSwitchSeason(0, true, false);
  return true;
}

function _hcpScheduleFailSkip(mySeq, reasonText) {
  const q = hcpState.catQueue;
  if (!q || hcpState.localMode || !_hcpIsCatAutoNextEnabled()) return;
  if (q.idx + 1 >= q.items.length && (q.is_search || q.page >= q.page_count)) return;
  q.failStreak = Number(q.failStreak || 0) + 1;
  if (q.failStreak >= 3) {
    _hcpSetOverlay(`${reasonText}（连续 3 部播放失败，已暂停自动连播，请手动切换）`);
    return;
  }
  _hcpSetOverlay(`${reasonText} · 2秒后自动切换下一部 (${q.failStreak}/3)...`);
  clearTimeout(hcpState.catAutoTimer);
  hcpState.catAutoTimer = setTimeout(() => {
    if (mySeq !== hcpState.reqSeq) return;
    if (!hcpState.catQueue || hcpState.catQueue !== q) return;
    const modalEl = $("hcPlayerModal");
    if (!modalEl || modalEl.classList.contains("hidden")) return;
    _hcpPlayInCategory(q.idx + 1, "已跳过异常视频，切换下一部");
  }, 2000);
}
const HCP_WATCH_KEY = "md_hc_watch_hist_v1";

function _hcpReadWatchHistory() {
  try {
    const obj = JSON.parse(localStorage.getItem(HCP_WATCH_KEY) || "{}");
    return (obj && typeof obj === "object") ? obj : {};
  } catch { return {}; }
}

function hcpMergeWatchHistory(remoteObj) {
  const local = _hcpReadWatchHistory();
  const merged = { ...local };
  for (const [k, rv] of Object.entries(remoteObj || {})) {
    if (!rv || typeof rv !== "object") continue;
    const lv = local[k];
    if (!lv || Number(rv.updated_at || 0) > Number(lv.updated_at || 0)) {
      merged[k] = rv;
    }
  }
  const entries = Object.entries(merged)
    .sort((a, b) => Number((b[1] && b[1].updated_at) || 0) - Number((a[1] && a[1].updated_at) || 0))
    .slice(0, 80);
  try { localStorage.setItem(HCP_WATCH_KEY, JSON.stringify(Object.fromEntries(entries))); } catch {}
}

function _hcpFmtSec(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

function _hcpSaveProgress(syncServer = false) {
  const item = hcpState.item;
  const v = $("hcpVideo");
  if (!item || !v) return;
  const t = Number(v.currentTime || 0);
  if (!isFinite(t) || t < 1) return;
  const dur = Number(v.duration || 0);
  const ep = (hcpState.episodes || [])[hcpState.curEpIdx];
  if (!ep) return;
  const key = `${item.provider_id}|${item.item_id}`;
  const hist = _hcpReadWatchHistory();
  hist[key] = {
    ep_idx: hcpState.curEpIdx,
    ep_num: ep.episode_number || (hcpState.curEpIdx + 1),
    time_sec: Math.floor(t),
    duration: isFinite(dur) ? Math.floor(dur) : 0,
    updated_at: Date.now(),
  };
  const trimmed = Object.fromEntries(
    Object.entries(hist)
      .sort((a, b) => Number((b[1] && b[1].updated_at) || 0) - Number((a[1] && a[1].updated_at) || 0))
      .slice(0, 80)
  );
  try { localStorage.setItem(HCP_WATCH_KEY, JSON.stringify(trimmed)); } catch {}
  if (syncServer) {
    scheduleSyncUiPrefsToServer({ fields: { hcWatchHistory: JSON.stringify(trimmed) } });
  }
}

function _hcpDestroyHls() {
  if (hcpState.hls) {
    try { hcpState.hls.destroy(); } catch {}
    hcpState.hls = null;
  }
  const v = $("hcpVideo");
  if (v) {
    try { v.pause(); v.removeAttribute("src"); v.load(); } catch {}
  }
}

function _hcpSetOverlay(text) {
  const el = $("hcpOverlay");
  if (!el) return;
  if (!text) { el.classList.add("hidden"); el.textContent = ""; }
  else { el.classList.remove("hidden"); el.textContent = text; }
}

function _hcpExitForceLandscape() {
  const wrap = document.querySelector(".hcp-video-wrap");
  if (wrap) {
    wrap.classList.remove("hcp-force-landscape");
    wrap.classList.remove("hcp-fullscreen-fill");
  }
  document.documentElement.classList.remove("hcp-is-rotated");
  const ex = document.getElementById("hcpRotateExitBtn");
  if (ex) ex.remove();
  _hcpSyncTouchBar();
}

function _hcpIsRotatedOrFill() {
  const wrap = document.querySelector(".hcp-video-wrap");
  if (!wrap) return false;
  return wrap.classList.contains("hcp-force-landscape") || wrap.classList.contains("hcp-fullscreen-fill") || Boolean(document.fullscreenElement);
}

function _hcpIsPortraitVideo() {
  const v = $("hcpVideo");
  if (!v || !v.videoWidth || !v.videoHeight) return false;
  return v.videoHeight > v.videoWidth;
}

function _hcpSyncVideoOrientation() {
  const wrap = $("hcpVideoWrap");
  if (!wrap) return;
  wrap.classList.toggle("hcp-is-portrait-video", _hcpIsPortraitVideo());
  _hcpSyncTouchBar();
}

async function _hcpToggleRotate() {
  const wrap = document.querySelector(".hcp-video-wrap");
  if (!wrap) return;
  // 若已处于 CSS 旋转横屏 / 全屏铺满态，直接退出
  if (wrap.classList.contains("hcp-force-landscape") || wrap.classList.contains("hcp-fullscreen-fill")) {
    _hcpExitForceLandscape();
    return;
  }
  if (document.fullscreenElement) {
    try { if (screen.orientation && screen.orientation.unlock) screen.orientation.unlock(); } catch {}
    try { await document.exitFullscreen(); } catch {}
    _hcpSyncTouchBar();
    return;
  }
  const isLandscapeNow = window.innerWidth > window.innerHeight;
  const isPortraitVid = _hcpIsPortraitVideo();
  // 竖屏视频（如 9:16 短剧）直接竖向满屏沉浸铺满，绝不强行旋转 90° 躺倒！
  if (isPortraitVid && !isLandscapeNow) {
    document.documentElement.classList.add("hcp-is-rotated");
    wrap.classList.add("hcp-fullscreen-fill");
    if (!document.getElementById("hcpRotateExitBtn")) {
      const b = document.createElement("button");
      b.id = "hcpRotateExitBtn";
      b.type = "button";
      b.className = "hcp-rotate-exit";
      b.textContent = "退出全屏";
      b.onclick = _hcpExitForceLandscape;
      document.body.appendChild(b);
    }
    _hcpShowOsc();
    _hcpSyncTouchBar();
    return;
  }
  // 横屏视频在竖屏设备上优先尝试原生全屏 + 方向锁定（安卓 Chrome / Edge）
  if (!isLandscapeNow && wrap.requestFullscreen && screen.orientation && screen.orientation.lock) {
    try {
      await wrap.requestFullscreen();
      await screen.orientation.lock("landscape");
      _hcpSyncTouchBar();
      return;
    } catch {
      try { if (document.fullscreenElement) await document.exitFullscreen(); } catch {}
    }
  }
  // 降级/通用方案（iOS Chrome / Safari）：横屏视频在竖屏时旋转 90° 铺满；已在横屏时直接全屏铺满
  document.documentElement.classList.add("hcp-is-rotated");
  if (isLandscapeNow) {
    wrap.classList.add("hcp-fullscreen-fill");
  } else {
    wrap.classList.add("hcp-force-landscape");
  }
  if (!document.getElementById("hcpRotateExitBtn")) {
    const b = document.createElement("button");
    b.id = "hcpRotateExitBtn";
    b.type = "button";
    b.className = "hcp-rotate-exit";
    b.textContent = isLandscapeNow ? "退出铺满" : "退出横屏";
    b.onclick = _hcpExitForceLandscape;
    document.body.appendChild(b);
  }
  _hcpShowOsc();
  _hcpSyncTouchBar();
}

const _HCP_BRIGHT_KEY = "md_hcp_brightness_v1";
const _HCP_FIT_KEY = "md_hcp_fit_v1";
const _HCP_FITS = ["contain", "cover", "fill"];
const _HCP_FIT_LABEL = { contain: "适应", cover: "铺满", fill: "拉伸" };

function _hcpLoadBrightAndFit() {
  try {
    const b = Number(localStorage.getItem(_HCP_BRIGHT_KEY));
    if (Number.isFinite(b) && b >= 25 && b <= 130) hcpState.brightness = Math.round(b);
  } catch {}
  try {
    const f = localStorage.getItem(_HCP_FIT_KEY);
    if (_HCP_FITS.includes(f)) hcpState.fitMode = f;
  } catch {}
  _hcpApplyBrightness(hcpState.brightness, false);
  _hcpApplyFitMode(hcpState.fitMode, false);
}

function _hcpApplyBrightness(pct, save = true) {
  const b = Math.max(25, Math.min(130, Math.round(Number(pct) || 100)));
  hcpState.brightness = b;
  const dim = $("hcpDimLayer");
  const v = $("hcpVideo");
  if (b <= 100) {
    // 降低亮度用暗膜叠加，不偏色、性能好
    if (dim) dim.style.opacity = String(((100 - b) / 100 * 0.78).toFixed(3));
    if (v) v.style.filter = "";
  } else {
    if (dim) dim.style.opacity = "0";
    if (v) v.style.filter = `brightness(${(b / 100).toFixed(2)})`;
  }
  if ($("hcpBrightRange")) $("hcpBrightRange").value = String(b);
  if ($("hcpBrightVal")) $("hcpBrightVal").textContent = `${b}%`;
  if (save) {
    try { localStorage.setItem(_HCP_BRIGHT_KEY, String(b)); } catch {}
  }
  _hcpSyncTouchBar();
}

function _hcpApplyFitMode(mode, save = true) {
  const m = _HCP_FITS.includes(mode) ? mode : "contain";
  hcpState.fitMode = m;
  const wrap = $("hcpVideoWrap");
  if (wrap) {
    wrap.classList.toggle("hcp-fit-cover", m === "cover");
    wrap.classList.toggle("hcp-fit-fill", m === "fill");
  }
  if ($("hcpMenuFitTxt")) $("hcpMenuFitTxt").textContent = `画面填充：${_HCP_FIT_LABEL[m]}`;
  if (save) {
    try { localStorage.setItem(_HCP_FIT_KEY, m); } catch {}
  }
  _hcpSyncTouchBar();
}

function _hcpCycleFitMode() {
  const idx = _HCP_FITS.indexOf(hcpState.fitMode);
  const next = _HCP_FITS[(idx + 1) % _HCP_FITS.length];
  _hcpApplyFitMode(next, true);
  _hcpShowGestureHud(`画面：${_HCP_FIT_LABEL[next]}`);
}

function _hcpToggleLock() {
  hcpState.locked = !hcpState.locked;
  const wrap = $("hcpVideoWrap");
  const lb = $("hcpLockBtn");
  if (wrap) wrap.classList.toggle("hcp-locked", hcpState.locked);
  if (lb) lb.textContent = hcpState.locked ? "🔒" : "🔓";
  _hcpShowGestureHud(hcpState.locked ? "🔒 已锁屏防误触" : "🔓 已解锁操作");
  if (!hcpState.locked) _hcpShowOsc();
  _hcpSyncTouchBar();
}

function _hcpShowGestureHud(msg, durationMs = 900) {
  const el = $("hcpGestureHud");
  if (!el) return;
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(hcpState.gestureTimer);
  if (durationMs > 0) {
    hcpState.gestureTimer = setTimeout(() => el.classList.add("hidden"), durationMs);
  }
}

function _hcpSyncTouchBar() {
  const v = $("hcpVideo");
  const p = _hcpGetCtrlPrefs();
  if ($("hcpTbBack")) $("hcpTbBack").textContent = `« -${p.seekStep}s`;
  if ($("hcpTbFwd")) $("hcpTbFwd").textContent = `+${p.seekStep}s »`;
  if ($("hcpTbPlay")) $("hcpTbPlay").textContent = (v && !v.paused) ? "❚❚ 暂停" : "▶ 播放";
  if ($("hcpTbSpeed")) {
    const r = v ? Number(v.playbackRate || 1) : _hcpGetSavedSpeed();
    $("hcpTbSpeed").textContent = `${r.toFixed(r % 1 === 0 ? 1 : 2).replace(/(\.\d)0$/, "$1")}x`;
  }
  if ($("hcpTbBright")) $("hcpTbBright").textContent = `☀ ${hcpState.brightness}%`;
  const uiVol = _hcpGetUiVol();
  const muted = v ? (v.muted || uiVol < 0.0001) : false;
  const volShort = muted ? "静音" : (uiVol * 100 >= 1 ? `${Math.round(uiVol * 100)}%` : `${Math.max(0.01, uiVol * 100).toFixed(2)}%`);
  if ($("hcpTbVol")) $("hcpTbVol").textContent = muted ? "静音" : `音量 ${volShort}`;
  if ($("hcpTouchVolRange") && document.activeElement !== $("hcpTouchVolRange")) {
    $("hcpTouchVolRange").value = String(muted ? 0 : uiVol);
  }
  if ($("hcpTouchVolVal")) $("hcpTouchVolVal").textContent = muted ? "静音" : volShort;
  if ($("hcpTbFit")) $("hcpTbFit").textContent = _HCP_FIT_LABEL[hcpState.fitMode] || "适应";
  const drawerOpen = $("hcpDrawer") && !$("hcpDrawer").classList.contains("hidden");
  if ($("hcpTbList")) $("hcpTbList").classList.toggle("active", Boolean(drawerOpen));
  const rotated = _hcpIsRotatedOrFill();
  const isPV = _hcpIsPortraitVideo();
  if ($("hcpTbRotate")) {
    $("hcpTbRotate").textContent = rotated ? "↺ 还原" : (isPV ? "⛶ 全屏" : "↻ 横屏");
    $("hcpTbRotate").classList.toggle("active", rotated);
  }
  if ($("hcpTbLock")) $("hcpTbLock").textContent = hcpState.locked ? "🔒 已锁" : "🔓 锁屏";
}

const _HCP_SPEED_KEY = "md_hcp_speed_v1";
const _HCP_SPEEDS = [0.5, 0.75, 1, 1.25, 1.5, 2, 3];

function _hcpShowHud(msg) {
  const el = $("hcpHud");
  if (!el) return;
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(hcpState.hudTimer);
  hcpState.hudTimer = setTimeout(() => el.classList.add("hidden"), 1100);
}

function _hcpGetSavedSpeed() {
  try {
    const val = Number(localStorage.getItem(_HCP_SPEED_KEY) || "1");
    if (_HCP_SPEEDS.includes(val)) return val;
  } catch {}
  return 1;
}

function _hcpSetSpeed(rate, persist = true) {
  const r = _HCP_SPEEDS.includes(Number(rate)) ? Number(rate) : 1;
  const v = $("hcpVideo");
  if (v) v.playbackRate = r;
  if ($("hcpSpeedSel")) $("hcpSpeedSel").value = String(r);
  if (persist) {
    try { localStorage.setItem(_HCP_SPEED_KEY, String(r)); } catch {}
  }
  _hcpShowHud(`倍速 ${r.toFixed(r % 1 === 0 ? 1 : 2).replace(/(\.\d)0$/, "$1")}x`);
}

function _hcpFmtClock(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

function _hcpFmtCache(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  if (s <= 0) return "--";
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}m${String(r).padStart(2, "0")}s`;
}

function _hcpShowOsc() {
  const wrap = $("hcpVideoWrap");
  if (!wrap) return;
  wrap.classList.add("hcp-osc-visible");
  clearTimeout(hcpState.oscTimer);
  const v = $("hcpVideo");
  const menuOpen = $("hcpMpvMenu") && !$("hcpMpvMenu").classList.contains("hidden");
  if (v && !v.paused && !menuOpen) {
    hcpState.oscTimer = setTimeout(() => wrap.classList.remove("hcp-osc-visible"), 2400);
  }
}

function _hcpUpdateOsc() {
  const v = $("hcpVideo");
  if (!v) return;
  const playBtn = $("hcpPlayBtn");
  if (playBtn) playBtn.textContent = v.paused ? "▶" : "❚❚";
  const cur = Number(v.currentTime || 0);
  const dur = Number.isFinite(v.duration) ? v.duration : 0;
  if (!hcpState.seeking) {
    if ($("hcpCurTime")) $("hcpCurTime").textContent = _hcpFmtClock(cur);
    if ($("hcpRemTime")) $("hcpRemTime").textContent = dur > 0 ? `-${_hcpFmtClock(Math.max(0, dur - cur))}` : "-00:00:00";
    const pct = dur > 0 ? Math.min(100, Math.max(0, (cur / dur) * 100)) : 0;
    if ($("hcpSeekFill")) $("hcpSeekFill").style.width = `${pct.toFixed(2)}%`;
    if ($("hcpSeekKnob")) $("hcpSeekKnob").style.left = `${pct.toFixed(2)}%`;
  }
  let bufAhead = 0;
  let bufEnd = 0;
  try {
    for (let i = 0; i < v.buffered.length; i++) {
      const bs = v.buffered.start(i);
      const be = v.buffered.end(i);
      if (be > bufEnd) bufEnd = be;
      if (cur >= bs - 0.5 && cur <= be + 0.5) {
        bufAhead = Math.max(bufAhead, be - cur);
      }
    }
  } catch {}
  const bufPct = dur > 0 ? Math.min(100, Math.max(0, (bufEnd / dur) * 100)) : 0;
  if ($("hcpSeekBuf")) $("hcpSeekBuf").style.width = `${bufPct.toFixed(2)}%`;
  if ($("hcpCacheStat")) $("hcpCacheStat").textContent = `Cache: ${_hcpFmtCache(bufAhead)}`;
  if ($("hcpVolSlider") && document.activeElement !== $("hcpVolSlider")) {
    $("hcpVolSlider").value = String(v.muted ? 0 : _hcpGetUiVol());
  }
  _hcpSyncTouchBar();
}

function _hcpSyncOscTitle() {
  const item = hcpState.item;
  const eps = hcpState.episodes || [];
  const ep = eps[hcpState.curEpIdx];
  const fullTitle = item ? (item.title || "在线播放") : "在线播放";
  const tEl = $("hcpTitle");
  if (tEl) {
    tEl.textContent = fullTitle;
    tEl.title = fullTitle;
  }
  const oscEl = $("hcpOscTitle");
  if (oscEl) {
    const idxPart = eps.length ? `[${hcpState.curEpIdx + 1}/${eps.length}] ` : "";
    const epPart = ep ? ` | ${ep.title || ep.short_label || `第 ${ep.episode_number || hcpState.curEpIdx + 1} 集`}` : "";
    const txt = `${idxPart}${fullTitle}${epPart}`;
    oscEl.textContent = txt;
    oscEl.title = txt;
  }
}

function _hcpCloseMenu() {
  const m = $("hcpMpvMenu");
  if (m) m.classList.add("hidden");
  _hcpShowOsc();
}

function _hcpToggleMenu() {
  const m = $("hcpMpvMenu");
  if (!m) return;
  const willOpen = m.classList.contains("hidden");
  if (willOpen) {
    const ip = $("hcpInfoPanel");
    if (ip) ip.classList.add("hidden");
    m.classList.remove("hidden");
    const an = $("hcpAutoNext");
    if ($("hcpMenuAutoNextTxt")) $("hcpMenuAutoNextTxt").textContent = `自动连播：${an && an.checked ? "开" : "关"}`;
    if ($("hcpMenuCatAutoNextTxt")) $("hcpMenuCatAutoNextTxt").textContent = `分类连播：${_hcpIsCatAutoNextEnabled() ? "开" : "关"}`;
    const fl = $("hcpMenuFilter");
    if (fl) {
      fl.value = "";
      document.querySelectorAll("#hcpMenuList .hcp-menu-item").forEach((b) => { b.style.display = ""; });
      setTimeout(() => fl.focus(), 20);
    }
    _hcpShowOsc();
  } else {
    _hcpCloseMenu();
  }
}

const _HCP_DRAWER_KEY = "md_hcp_drawer_open_v1";

function _hcpIsDrawerSavedOpen() {
  try { return localStorage.getItem(_HCP_DRAWER_KEY) === "1"; } catch { return false; }
}

function _hcpSetDrawerOpen(open, save = true) {
  const d = $("hcpDrawer");
  const btn = $("hcpOscListBtn");
  if (d) d.classList.toggle("hidden", !open);
  if (btn) btn.classList.toggle("active", Boolean(open));
  if (save) {
    try { localStorage.setItem(_HCP_DRAWER_KEY, open ? "1" : "0"); } catch {}
  }
  if (open) _hcpRenderEpisodes();
  _hcpSyncTouchBar();
}

function _hcpToggleDrawer() {
  const d = $("hcpDrawer");
  if (!d) return;
  _hcpSetDrawerOpen(d.classList.contains("hidden"), true);
}

function _hcpOpenInfoPanel(title, html) {
  _hcpCloseMenu();
  const p = $("hcpInfoPanel");
  const t = $("hcpInfoTitle");
  const b = $("hcpInfoBody");
  if (!p || !t || !b) return;
  t.textContent = title;
  b.innerHTML = html;
  p.classList.remove("hidden");
}

function _hcpShowStatsPanel() {
  const v = $("hcpVideo");
  const item = hcpState.item || {};
  const eps = hcpState.episodes || [];
  const ep = eps[hcpState.curEpIdx] || {};
  const resTxt = (v && v.videoWidth) ? `${v.videoWidth} × ${v.videoHeight}` : "未就绪";
  const curTxt = v ? _hcpFmtClock(v.currentTime) : "00:00:00";
  const durTxt = (v && Number.isFinite(v.duration)) ? _hcpFmtClock(v.duration) : "--";
  const rateTxt = v ? `${v.playbackRate}x` : "1x";
  const volTxt = v ? `${v.muted ? "静音" : Math.round(v.volume * 100) + "%"}` : "--";
  const rows = [
    ["剧名", item.title || "--"],
    ["来源", item.provider_title || item.provider_id || "--"],
    ["当前集", eps.length ? `${hcpState.curEpIdx + 1} / ${eps.length}（${ep.title || ep.short_label || ""}）` : "--"],
    ["分辨率", resTxt],
    ["进度", `${curTxt} / ${durTxt}`],
    ["倍速 / 音量", `${rateTxt} / ${volTxt}`],
    ["缓存", ($("hcpCacheStat") && $("hcpCacheStat").textContent.replace("Cache: ", "")) || "--"],
  ];
  const html = rows.map(([k, val]) => `<div class="hcp-info-row"><span class="muted">${esc(k)}</span><span style="text-align:right;word-break:break-all">${esc(String(val))}</span></div>`).join("");
  _hcpOpenInfoPanel("媒体信息 / 统计 (I)", html);
}

const _HCP_CTRL_PREFS_KEY = "md_hcp_ctrl_prefs_v1";
const _HCP_UI_VOL_KEY = "md_hcp_ui_vol_v1";

function _hcpGetCtrlPrefs() {
  const def = { seekStep: 10, seekShiftStep: 30, volMode: "fixed", volFixed: 5, volPct: 20, volScale: 100, volCurve: "linear" };
  try {
    const raw = JSON.parse(localStorage.getItem(_HCP_CTRL_PREFS_KEY) || "{}");
    if (!raw || typeof raw !== "object") return def;
    const seekStep = Math.max(1, Math.min(300, Math.round(Number(raw.seekStep) || def.seekStep)));
    const seekShiftStep = Math.max(1, Math.min(600, Math.round(Number(raw.seekShiftStep) || def.seekShiftStep)));
    const volMode = raw.volMode === "pct" ? "pct" : "fixed";
    const volFixed = Math.max(1, Math.min(50, Math.round(Number(raw.volFixed) || def.volFixed)));
    const volPct = Math.max(1, Math.min(100, Math.round(Number(raw.volPct) || def.volPct)));
    const volScale = Math.max(10, Math.min(200, Math.round(Number(raw.volScale) || def.volScale)));
    const volCurve = raw.volCurve === "square" ? "square" : "linear";
    return { seekStep, seekShiftStep, volMode, volFixed, volPct, volScale, volCurve };
  } catch {
    return def;
  }
}

function _hcpSaveCtrlPrefs(next) {
  const cur = _hcpGetCtrlPrefs();
  const merged = {
    seekStep: Math.max(1, Math.min(300, Math.round(Number(next.seekStep ?? cur.seekStep) || 10))),
    seekShiftStep: Math.max(1, Math.min(600, Math.round(Number(next.seekShiftStep ?? cur.seekShiftStep) || 30))),
    volMode: next.volMode === "pct" ? "pct" : (next.volMode === "fixed" ? "fixed" : cur.volMode),
    volFixed: Math.max(1, Math.min(50, Math.round(Number(next.volFixed ?? cur.volFixed) || 5))),
    volPct: Math.max(1, Math.min(100, Math.round(Number(next.volPct ?? cur.volPct) || 20))),
    volScale: Math.max(10, Math.min(200, Math.round(Number(next.volScale ?? cur.volScale) || 100))),
    volCurve: next.volCurve === "square" ? "square" : (next.volCurve === "linear" ? "linear" : cur.volCurve),
  };
  try { localStorage.setItem(_HCP_CTRL_PREFS_KEY, JSON.stringify(merged)); } catch {}
  _hcpApplyCtrlPrefTooltips();
  _hcpReapplyUiVol();
  return merged;
}

const _HCP_MAX_VOL = 3.0; // 允许最高 300% 软件音量增益（Web Audio GainNode）

function _hcpEnsureGainNode(vv) {
  if (!vv) return null;
  if (hcpState.gainNode && hcpState.gainVideoEl === vv) {
    if (hcpState.audioCtx && hcpState.audioCtx.state === "suspended") {
      hcpState.audioCtx.resume().catch(() => {});
    }
    return hcpState.gainNode;
  }
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  if (!AudioCtx) return null;
  try {
    const ctx = hcpState.audioCtx || new AudioCtx();
    const src = ctx.createMediaElementSource(vv);
    const gain = ctx.createGain();
    src.connect(gain);
    gain.connect(ctx.destination);
    hcpState.audioCtx = ctx;
    hcpState.gainNode = gain;
    hcpState.gainVideoEl = vv;
    if (ctx.state === "suspended") ctx.resume().catch(() => {});
    return gain;
  } catch {
    return null;
  }
}

function _hcpApplyRealVol(vv, realGain) {
  if (!vv) return;
  const g = Math.max(0, Math.min(_HCP_MAX_VOL, Number(realGain) || 0));
  if (g < 0.0001) {
    vv.volume = 0;
    vv.muted = true;
    if (hcpState.gainNode) hcpState.gainNode.gain.value = 1;
    return;
  }
  vv.muted = false;
  if (g <= 1.0) {
    vv.volume = g;
    if (hcpState.gainNode) hcpState.gainNode.gain.value = 1;
  } else {
    vv.volume = 1.0;
    const node = _hcpEnsureGainNode(vv);
    if (node) {
      node.gain.value = g;
    }
  }
}

function _hcpToRealVol(uiVol, prefs) {
  const p = prefs || _hcpGetCtrlPrefs();
  const u = Math.max(0, Math.min(_HCP_MAX_VOL, Number(uiVol) || 0));
  const curved = (p.volCurve === "square" && u <= 1) ? (u * u) : u;
  return Math.max(0, Math.min(_HCP_MAX_VOL, curved * (p.volScale / 100)));
}

function _hcpGetUiVol() {
  if (typeof hcpState.uiVol === "number" && Number.isFinite(hcpState.uiVol)) return hcpState.uiVol;
  try {
    const s = localStorage.getItem(_HCP_UI_VOL_KEY);
    if (s !== null) {
      const n = Number(s);
      if (Number.isFinite(n) && n >= 0 && n <= _HCP_MAX_VOL) {
        hcpState.uiVol = n;
        return n;
      }
    }
  } catch {}
  const p = _hcpGetCtrlPrefs();
  const v = $("hcpVideo");
  const raw = v ? Number(v.volume || 1) : 1;
  const unscaled = Math.max(0, Math.min(_HCP_MAX_VOL, raw / Math.max(0.1, p.volScale / 100)));
  const ui = (p.volCurve === "square" && unscaled <= 1) ? Math.sqrt(unscaled) : unscaled;
  hcpState.uiVol = ui;
  return ui;
}

function _hcpSetUiVol(uiVol, save = true) {
  const vv = $("hcpVideo");
  const u = Math.max(0, Math.min(_HCP_MAX_VOL, Number(uiVol) || 0));
  hcpState.uiVol = u;
  if (save) {
    try { localStorage.setItem(_HCP_UI_VOL_KEY, String(u)); } catch {}
  }
  if (vv) {
    _hcpApplyRealVol(vv, _hcpToRealVol(u));
  }
  _hcpSyncMuteBtn();
  _hcpUpdateOsc();
}

function _hcpReapplyUiVol() {
  const vv = $("hcpVideo");
  if (!vv) return;
  if (vv.muted) return;
  _hcpApplyRealVol(vv, _hcpToRealVol(_hcpGetUiVol()));
}

function _hcpApplyCtrlPrefTooltips() {
  const p = _hcpGetCtrlPrefs();
  if ($("hcpBackBtn")) $("hcpBackBtn").title = `快退 ${p.seekStep} 秒（←）`;
  if ($("hcpFwdBtn")) $("hcpFwdBtn").title = `快进 ${p.seekStep} 秒（→）`;
}

function _hcpFmtVol(vol, muted) {
  if (muted || vol < 0.0001) return "已静音";
  const pct = vol * 100;
  if (pct >= 1) return `音量 ${Math.round(pct)}%`;
  return `音量 ${Math.max(0.01, pct).toFixed(2)}%`;
}

function _hcpAdjustVolume(dir) {
  const vv = $("hcpVideo");
  if (!vv) return;
  const p = _hcpGetCtrlPrefs();
  let nextVol = vv.muted ? 0 : _hcpGetUiVol();
  if (dir > 0) vv.muted = false;
  if (p.volMode === "pct") {
    const ratio = p.volPct / 100;
    if (dir > 0) {
      nextVol = nextVol < 0.0001 ? 0.01 : nextVol * (1 + ratio);
    } else {
      nextVol = nextVol * (1 - ratio);
    }
  } else {
    const delta = (p.volFixed / 100) * (dir > 0 ? 1 : -1);
    nextVol = nextVol + delta;
  }
  if (nextVol < 0.0001) {
    _hcpSetUiVol(0, true);
  } else {
    _hcpSetUiVol(Math.max(0.0001, Math.min(_HCP_MAX_VOL, nextVol)), true);
  }
  _hcpShowHud(_hcpFmtVol(_hcpGetUiVol(), vv.muted));
}

function _hcpShowPrefsPanel() {
  const p = _hcpGetCtrlPrefs();
  const html = `
    <div style="display:flex;flex-direction:column;gap:10px;font-size:12.5px;">
      <label class="hcp-info-row" style="align-items:center;">
        <span>快退/快进步进（← / →）</span>
        <span><input id="hcpPrefSeek" type="number" min="1" max="300" value="${p.seekStep}" style="width:68px;padding:3px 6px;text-align:right;"> 秒</span>
      </label>
      <label class="hcp-info-row" style="align-items:center;">
        <span>大步进（Shift + ← / →）</span>
        <span><input id="hcpPrefSeekShift" type="number" min="1" max="600" value="${p.seekShiftStep}" style="width:68px;padding:3px 6px;text-align:right;"> 秒</span>
      </label>
      <label class="hcp-info-row" style="align-items:center;">
        <span>音量调节模式（↑ / ↓）</span>
        <select id="hcpPrefVolMode" style="padding:3px 6px;">
          <option value="fixed" ${p.volMode === "fixed" ? "selected" : ""}>固定值（加减）</option>
          <option value="pct" ${p.volMode === "pct" ? "selected" : ""}>按百分比（增减）</option>
        </select>
      </label>
      <label class="hcp-info-row" style="align-items:center;">
        <span>固定音量步进</span>
        <span><input id="hcpPrefVolFixed" type="number" min="1" max="50" value="${p.volFixed}" style="width:68px;padding:3px 6px;text-align:right;"> %</span>
      </label>
      <label class="hcp-info-row" style="align-items:center;">
        <span>百分比增减幅度</span>
        <span><input id="hcpPrefVolPct" type="number" min="1" max="100" value="${p.volPct}" style="width:68px;padding:3px 6px;text-align:right;"> %</span>
      </label>
      <label class="hcp-info-row" style="align-items:center;" title="例如设 50%，界面 40% 实际输出 20%">
        <span>音量缩放比例</span>
        <span><input id="hcpPrefVolScale" type="number" min="10" max="200" value="${p.volScale}" style="width:68px;padding:3px 6px;text-align:right;"> %</span>
      </label>
      <label class="hcp-info-row" style="align-items:center;" title="平方曲线让低音量段更细腻，100% 仍可拉满">
        <span>音量曲线</span>
        <select id="hcpPrefVolCurve" style="padding:3px 6px;">
          <option value="linear" ${p.volCurve === "linear" ? "selected" : ""}>线性（默认）</option>
          <option value="square" ${p.volCurve === "square" ? "selected" : ""}>平方曲线（低音细腻）</option>
        </select>
      </label>
      <div style="display:flex;justify-content:flex-end;gap:8px;padding-top:4px;">
        <button type="button" id="hcpPrefResetBtn" class="btn btn-ghost btn-sm">恢复默认</button>
        <button type="button" id="hcpPrefSaveBtn" class="btn btn-primary btn-sm">保存设置</button>
      </div>
    </div>`;
  _hcpOpenInfoPanel("步进与音量设置", html);
  if ($("hcpPrefSaveBtn")) {
    $("hcpPrefSaveBtn").onclick = () => {
      const saved = _hcpSaveCtrlPrefs({
        seekStep: $("hcpPrefSeek").value,
        seekShiftStep: $("hcpPrefSeekShift").value,
        volMode: $("hcpPrefVolMode").value,
        volFixed: $("hcpPrefVolFixed").value,
        volPct: $("hcpPrefVolPct").value,
        volScale: $("hcpPrefVolScale").value,
        volCurve: $("hcpPrefVolCurve").value,
      });
      toast(`已保存：←/→ ${saved.seekStep}s，Shift ${saved.seekShiftStep}s，缩放 ${saved.volScale}%（${saved.volCurve === "square" ? "平方" : "线性"}）`);
      const ip = $("hcpInfoPanel");
      if (ip) ip.classList.add("hidden");
    };
  }
  if ($("hcpPrefResetBtn")) {
    $("hcpPrefResetBtn").onclick = () => {
      _hcpSaveCtrlPrefs({ seekStep: 10, seekShiftStep: 30, volMode: "fixed", volFixed: 5, volPct: 20, volScale: 100, volCurve: "linear" });
      toast("已恢复默认步进与音量设置");
      _hcpShowPrefsPanel();
    };
  }
}

function _hcpShowKeysPanel() {
  const p = _hcpGetCtrlPrefs();
  const volDesc = p.volMode === "pct" ? `音量按 ±${p.volPct}% 比例增减` : `音量 +${p.volFixed}% / -${p.volFixed}%`;
  const keys = [
    ["Space / K", "播放 / 暂停"],
    ["← / →", `快退 / 快进 ${p.seekStep} 秒`],
    ["Shift + ← / →", `快退 / 快进 ${p.seekShiftStep} 秒`],
    ["< / >", "上一集 / 下一集"],
    ["↑ / ↓", volDesc],
    ["M", "静音 / 取消静音"],
    ["[ / ]", "减速 / 加速倍速"],
    ["R / Backspace", "重置 1.0x 倍速"],
    ["F / 双击画面", "全屏 / 退出全屏"],
    ["P", "独立小窗（拖出浏览器）"],
    ["L", "展开 / 收起播放列表"],
    ["I", "媒体信息 / 统计"],
    ["S", "截图保存 PNG"],
    ["? / H", "打开本快捷键说明"],
    ["Esc", "关闭菜单 / 面板 / 播放器"],
  ];
  const html = keys.map(([k, desc]) => `<div class="hcp-info-row"><kbd style="background:rgba(255,255,255,.12);padding:1px 6px;border-radius:4px;font-family:ui-monospace,monospace">${esc(k)}</kbd><span>${esc(desc)}</span></div>`).join("");
  _hcpOpenInfoPanel("快捷键说明 (mpv 风格)", html);
}

function _hcpShowHistoryPanel() {
  const hist = _hcpReadWatchHistory() || {};
  const list = Object.entries(hist)
    .map(([key, rec]) => ({ key, ...rec }))
    .sort((a, b) => Number(b.updated_at || 0) - Number(a.updated_at || 0))
    .slice(0, 15);
  if (!list.length) {
    _hcpOpenInfoPanel("播放历史", `<div class="muted" style="padding:10px 0">暂无观看历史记录</div>`);
    return;
  }
  const html = list.map((r) => {
    const [pid, iid] = String(r.key || "").split("|");
    const ep = Number(r.ep_idx || 0) + 1;
    const t = _hcpFmtSec(r.time_sec || 0);
    return `<button type="button" class="hcp-hist-item" data-hp-pid="${esc(pid || "")}" data-hp-iid="${esc(iid || "")}" data-hp-title="${esc(r.title || "")}"><span>${esc(r.title || iid || "未知剧集")}</span><span class="muted">第${ep}集 ${t}</span></button>`;
  }).join("");
  _hcpOpenInfoPanel("播放历史", html);
  document.querySelectorAll("#hcpInfoBody [data-hp-pid]").forEach((btn) => {
    btn.onclick = () => {
      const p = $("hcpInfoPanel");
      if (p) p.classList.add("hidden");
      hcOpenPlayerModal({
        provider_id: btn.dataset.hpPid,
        provider_title: btn.dataset.hpPid,
        item_id: btn.dataset.hpIid,
        title: btn.dataset.hpTitle || "历史记录",
      });
    };
  });
}

function _hcpBindTouchGesturesAndBar() {
  if (hcpState.gestureBound) return;
  hcpState.gestureBound = true;
  const wrap = $("hcpVideoWrap");
  const v = $("hcpVideo");

  if ($("hcpLockBtn")) {
    $("hcpLockBtn").onclick = (e) => { e.stopPropagation(); _hcpToggleLock(); };
  }
  if ($("hcpTbBack")) $("hcpTbBack").onclick = () => _hcpSeekBy(-_hcpGetCtrlPrefs().seekStep);
  if ($("hcpTbFwd")) $("hcpTbFwd").onclick = () => _hcpSeekBy(_hcpGetCtrlPrefs().seekStep);
  if ($("hcpTbPlay")) {
    $("hcpTbPlay").onclick = () => {
      if (!v) return;
      if (v.paused) { v.play().catch(() => {}); _hcpShowGestureHud("▶ 继续播放", 700); }
      else { v.pause(); _hcpShowGestureHud("❚❚ 已暂停", 700); }
      _hcpSyncTouchBar();
    };
  }
  if ($("hcpTbSpeed")) {
    $("hcpTbSpeed").onclick = () => {
      const cur = v ? Number(v.playbackRate || 1) : _hcpGetSavedSpeed();
      const idx = _HCP_SPEEDS.indexOf(cur);
      const next = _HCP_SPEEDS[(idx + 1) % _HCP_SPEEDS.length];
      _hcpSetSpeed(next, true);
      _hcpShowGestureHud(`倍速 ${next.toFixed(next % 1 === 0 ? 1 : 2).replace(/(\.\d)0$/, "$1")}x`, 800);
      _hcpSyncTouchBar();
    };
  }
  if ($("hcpTbBright")) {
    $("hcpTbBright").onclick = () => {
      const box = $("hcpTouchSliders");
      if (box) box.classList.toggle("hidden");
    };
  }
  if ($("hcpTbVol")) {
    $("hcpTbVol").onclick = () => {
      const box = $("hcpTouchSliders");
      if (box) box.classList.toggle("hidden");
    };
  }
  if ($("hcpBrightRange")) {
    $("hcpBrightRange").oninput = () => _hcpApplyBrightness(Number($("hcpBrightRange").value), true);
  }
  if ($("hcpTouchVolRange")) {
    $("hcpTouchVolRange").oninput = () => {
      _hcpSetUiVol(Number($("hcpTouchVolRange").value), true);
      _hcpSyncTouchBar();
    };
  }
  if ($("hcpTbFit")) $("hcpTbFit").onclick = _hcpCycleFitMode;
  if ($("hcpTbList")) $("hcpTbList").onclick = _hcpToggleDrawer;
  if ($("hcpTbNextItem")) $("hcpTbNextItem").onclick = () => {
    if (hcpState.catQueue) _hcpPlayInCategory(hcpState.catQueue.idx + 1, "切换下一部视频");
  };
  if ($("hcpTbRotate")) $("hcpTbRotate").onclick = _hcpToggleRotate;
  if ($("hcpTbPrefs")) $("hcpTbPrefs").onclick = _hcpShowPrefsPanel;
  if ($("hcpTbLock")) $("hcpTbLock").onclick = _hcpToggleLock;

  if (!wrap || !v) return;

  // 触摸手势状态：单击显隐OSC、双击左/中/右、长按2x倍速、横滑进度、左竖滑亮度、右竖滑音量
  let tStartX = 0, tStartY = 0, tStartT = 0;
  let mode = ""; // "" | "seek" | "bright" | "vol" | "hold"
  let startSeekSec = 0, targetSeekSec = 0;
  let startBright = 100, startVol = 1;
  let holdTimer = null, prevRate = 1, lastTapTs = 0, singleTapTimer = null, touchActive = false;

  const isControlTarget = (el) => el && el.closest && el.closest("#hcpOsc, #hcpMpvMenu, #hcpInfoPanel, #hcpLockBtn");

  wrap.addEventListener("touchstart", (e) => {
    if (!e.touches || e.touches.length !== 1) return;
    if (isControlTarget(e.target)) return;
    touchActive = true;
    const t = e.touches[0];
    tStartX = t.clientX;
    tStartY = t.clientY;
    tStartT = Date.now();
    mode = "";
    if (hcpState.locked) return;
    startSeekSec = Number(v.currentTime || 0);
    targetSeekSec = startSeekSec;
    startBright = hcpState.brightness;
    startVol = v.muted ? 0 : _hcpGetUiVol();
    clearTimeout(holdTimer);
    holdTimer = setTimeout(() => {
      if (!touchActive || mode || hcpState.locked) return;
      if (!v.paused) {
        mode = "hold";
        prevRate = Number(v.playbackRate || 1);
        v.playbackRate = 2;
        _hcpShowGestureHud("⏩ 2.0x 倍速播放中", 0);
      }
    }, 420);
  }, { passive: true });

  wrap.addEventListener("touchmove", (e) => {
    if (!touchActive || !e.touches || e.touches.length !== 1 || hcpState.locked) return;
    if (isControlTarget(e.target)) return;
    const t = e.touches[0];
    const rawDx = t.clientX - tStartX;
    const rawDy = t.clientY - tStartY;
    // 若处于强制旋转 90° 横屏，需将屏幕坐标 delta 映射为视频自身横/纵方向
    const rotated = wrap.classList.contains("hcp-force-landscape");
    const dx = rotated ? rawDy : rawDx;
    const dy = rotated ? -rawDx : rawDy;
    if (!mode) {
      if (Math.hypot(dx, dy) < 12) return;
      clearTimeout(holdTimer);
      if (Math.abs(dx) > Math.abs(dy) * 1.2) {
        mode = "seek";
      } else {
        const rect = wrap.getBoundingClientRect();
        const relPos = rotated
          ? (tStartY - rect.top) / Math.max(1, rect.height)
          : (tStartX - rect.left) / Math.max(1, rect.width);
        mode = relPos < 0.5 ? "bright" : "vol";
      }
    }
    e.preventDefault();
    if (mode === "seek" && Number.isFinite(v.duration) && v.duration > 0) {
      const span = rotated ? wrap.offsetWidth : wrap.offsetWidth;
      const ratio = dx / Math.max(180, span);
      const deltaSec = Math.round(ratio * Math.min(180, Math.max(60, v.duration * 0.45)));
      targetSeekSec = Math.max(0, Math.min(v.duration, startSeekSec + deltaSec));
      const sign = deltaSec >= 0 ? "+" : "";
      _hcpShowGestureHud(`${_hcpFmtClock(targetSeekSec)} / ${_hcpFmtClock(v.duration)} (${sign}${deltaSec}s)`, 0);
    } else if (mode === "bright") {
      const nextB = startBright - (dy / 160) * 80;
      _hcpApplyBrightness(nextB, true);
      _hcpShowGestureHud(`☀ 亮度 ${hcpState.brightness}%`, 0);
    } else if (mode === "vol") {
      const nextV = Math.max(0, Math.min(_HCP_MAX_VOL, startVol - dy / 140));
      _hcpSetUiVol(nextV, true);
      _hcpShowGestureHud(nextV < 0.0001 ? "已静音" : _hcpFmtVol(nextV, false), 0);
    }
  }, { passive: false });

  const finishTouch = (e) => {
    if (!touchActive) return;
    touchActive = false;
    clearTimeout(holdTimer);
    if (hcpState.locked) {
      // 锁屏状态下轻点屏幕仅闪一下解锁按钮提示
      const lb = $("hcpLockBtn");
      if (lb) { lb.classList.remove("hidden"); }
      return;
    }
    if (mode === "hold") {
      v.playbackRate = prevRate;
      const g = $("hcpGestureHud");
      if (g) g.classList.add("hidden");
      mode = "";
      return;
    }
    if (mode === "seek") {
      try { if (Number.isFinite(v.duration) && v.duration > 0) v.currentTime = targetSeekSec; } catch {}
      _hcpShowGestureHud(`已跳转至 ${_hcpFmtClock(targetSeekSec)}`, 650);
      mode = "";
      return;
    }
    if (mode === "bright" || mode === "vol") {
      setTimeout(() => { const g = $("hcpGestureHud"); if (g) g.classList.add("hidden"); }, 450);
      mode = "";
      return;
    }
    // 单击 / 双击识别（仅在未触发拖动和长按时）
    if (Date.now() - tStartT < 350 && e && !isControlTarget(e.target)) {
      const now = Date.now();
      const rect = wrap.getBoundingClientRect();
      const rotated = wrap.classList.contains("hcp-force-landscape");
      const relX = rotated
        ? (tStartY - rect.top) / Math.max(1, rect.height)
        : (tStartX - rect.left) / Math.max(1, rect.width);
      if (now - lastTapTs < 280) {
        clearTimeout(singleTapTimer);
        lastTapTs = 0;
        const step = _hcpGetCtrlPrefs().seekStep;
        if (relX < 0.34) {
          _hcpSeekBy(-step);
          _hcpShowGestureHud(`« 快退 ${step}s`, 750);
        } else if (relX > 0.66) {
          _hcpSeekBy(step);
          _hcpShowGestureHud(`快进 ${step}s »`, 750);
        } else {
          if (v.paused) { v.play().catch(() => {}); _hcpShowGestureHud("▶ 继续播放", 700); }
          else { v.pause(); _hcpShowGestureHud("❚❚ 已暂停", 700); }
          _hcpSyncTouchBar();
        }
      } else {
        lastTapTs = now;
        singleTapTimer = setTimeout(() => {
          lastTapTs = 0;
          if (wrap.classList.contains("hcp-osc-visible")) {
            wrap.classList.remove("hcp-osc-visible");
          } else {
            _hcpShowOsc();
          }
        }, 280);
      }
      // 阻止随后产生的合成 mouse click，避免手机端一碰就暂停
      if (e.cancelable) e.preventDefault();
    }
  };
  wrap.addEventListener("touchend", finishTouch, { passive: false });
  wrap.addEventListener("touchcancel", finishTouch, { passive: true });
}

function _hcpBindOscAndMenu() {
  if (hcpState.oscBound) return;
  hcpState.oscBound = true;
  const wrap = $("hcpVideoWrap");
  const v = $("hcpVideo");
  _hcpLoadBrightAndFit();
  _hcpBindTouchGesturesAndBar();
  if (wrap) {
    wrap.addEventListener("mousemove", _hcpShowOsc);
    wrap.addEventListener("wheel", (e) => {
      if (e.target.closest("#hcpMpvMenu, #hcpInfoPanel")) return;
      if (!e.deltaY) return;
      e.preventDefault();
      e.stopPropagation();
      _hcpAdjustVolume(e.deltaY < 0 ? 1 : -1);
      _hcpShowOsc();
    }, { passive: false });
    wrap.addEventListener("mouseleave", () => {
      const menuOpen = $("hcpMpvMenu") && !$("hcpMpvMenu").classList.contains("hidden");
      if (v && !v.paused && !menuOpen) wrap.classList.remove("hcp-osc-visible");
    });
  }
  if (v) {
    v.addEventListener("click", (e) => {
      const menu = $("hcpMpvMenu");
      if (menu && !menu.classList.contains("hidden")) { _hcpCloseMenu(); return; }
      if (v.paused) { v.play().catch(() => {}); _hcpShowHud("继续播放"); }
      else { v.pause(); _hcpShowHud("已暂停"); }
      _hcpShowOsc();
      e.stopPropagation();
    });
    v.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const menu = $("hcpMpvMenu");
      if (menu && !menu.classList.contains("hidden")) { _hcpCloseMenu(); return; }
      if (v.paused) { v.play().catch(() => {}); _hcpShowHud("继续播放"); }
      else { v.pause(); _hcpShowHud("已暂停"); }
      _hcpShowOsc();
    });
    v.addEventListener("dblclick", (e) => { e.stopPropagation(); _hcpToggleFullscreen(); });
    ["timeupdate", "progress", "loadedmetadata", "play", "pause", "volumechange", "ratechange", "waiting", "canplay"].forEach((evName) => {
      v.addEventListener(evName, () => {
        if (evName === "loadedmetadata" || evName === "canplay") {
          _hcpSyncVideoOrientation();
          if (hcpState.catQueue) hcpState.catQueue.failStreak = 0;
          if (evName === "canplay") _hcpMaybeTriggerPreload();
        }
        _hcpUpdateOsc();
        if (evName === "play" || evName === "pause") _hcpShowOsc();
      });
    });
  }
  if ($("hcpPlayBtn")) {
    $("hcpPlayBtn").onclick = () => {
      if (!v) return;
      if (v.paused) v.play().catch(() => {});
      else v.pause();
    };
  }
  if ($("hcpBackBtn")) $("hcpBackBtn").onclick = () => _hcpSeekBy(-_hcpGetCtrlPrefs().seekStep);
  if ($("hcpFwdBtn")) $("hcpFwdBtn").onclick = () => _hcpSeekBy(_hcpGetCtrlPrefs().seekStep);
  _hcpApplyCtrlPrefTooltips();
  if ($("hcpOscListBtn")) $("hcpOscListBtn").onclick = (e) => { e.stopPropagation(); _hcpToggleDrawer(); };
  if ($("hcpOscRotateBtn")) $("hcpOscRotateBtn").onclick = (e) => { e.stopPropagation(); _hcpToggleRotate(); };
  if ($("hcpVolSlider")) {
    $("hcpVolSlider").oninput = () => {
      if (!v) return;
      _hcpSetUiVol(Number($("hcpVolSlider").value), true);
    };
  }
  // 进度条点击/拖动 seek（拖动过程仅实时预览，松手时提交一次 seek，避免频繁打爆代理/HLS流）
  const sw = $("hcpSeekWrap");
  if (sw && v) {
    let pendingRatio = null;
    const calcRatio = (clientX) => {
      const rect = sw.getBoundingClientRect();
      return Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
    };
    const previewAt = (clientX) => {
      const ratio = calcRatio(clientX);
      pendingRatio = ratio;
      const pct = ratio * 100;
      if ($("hcpSeekFill")) $("hcpSeekFill").style.width = `${pct.toFixed(2)}%`;
      if ($("hcpSeekKnob")) $("hcpSeekKnob").style.left = `${pct.toFixed(2)}%`;
      if (Number.isFinite(v.duration) && v.duration > 0) {
        const t = ratio * v.duration;
        if ($("hcpCurTime")) $("hcpCurTime").textContent = _hcpFmtClock(t);
        if ($("hcpRemTime")) $("hcpRemTime").textContent = `-${_hcpFmtClock(Math.max(0, v.duration - t))}`;
      }
    };
    const commitSeek = () => {
      if (pendingRatio !== null && Number.isFinite(v.duration) && v.duration > 0) {
        try { v.currentTime = pendingRatio * v.duration; } catch {}
      }
      pendingRatio = null;
    };
    sw.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      hcpState.seeking = true;
      previewAt(e.clientX);
      try { sw.setPointerCapture(e.pointerId); } catch {}
      e.preventDefault();
      e.stopPropagation();
    });
    sw.addEventListener("pointermove", (e) => {
      if (!hcpState.seeking) return;
      previewAt(e.clientX);
      e.preventDefault();
    });
    const endSeek = (e) => {
      if (!hcpState.seeking) return;
      hcpState.seeking = false;
      try { sw.releasePointerCapture(e.pointerId); } catch {}
      commitSeek();
      _hcpUpdateOsc();
    };
    sw.addEventListener("pointerup", endSeek);
    sw.addEventListener("pointercancel", endSeek);
  }
  if ($("hcpMenuBtn")) $("hcpMenuBtn").onclick = (e) => { e.stopPropagation(); _hcpToggleMenu(); };
  if ($("hcpInfoClose")) $("hcpInfoClose").onclick = () => { if ($("hcpInfoPanel")) $("hcpInfoPanel").classList.add("hidden"); };
  if ($("hcpMenuFilter")) {
    $("hcpMenuFilter").addEventListener("input", () => {
      const q = $("hcpMenuFilter").value.trim().toLowerCase();
      document.querySelectorAll("#hcpMenuList .hcp-menu-item").forEach((b) => {
        b.style.display = (!q || b.textContent.toLowerCase().includes(q)) ? "" : "none";
      });
    });
  }
  document.querySelectorAll("#hcpMenuList .hcp-menu-item").forEach((btn) => {
    btn.onclick = (e) => {
      e.stopPropagation();
      const act = btn.dataset.act;
      if (act === "playlist") { _hcpCloseMenu(); _hcpToggleDrawer(); }
      else if (act === "history") _hcpShowHistoryPanel();
      else if (act === "keys") _hcpShowKeysPanel();
      else if (act === "prefs") _hcpShowPrefsPanel();
      else if (act === "stats") _hcpShowStatsPanel();
      else if (act === "shot") { _hcpCloseMenu(); _hcpTakeScreenshot(); }
      else if (act === "fit") { _hcpCloseMenu(); _hcpCycleFitMode(); }
      else if (act === "rotate") { _hcpCloseMenu(); _hcpToggleRotate(); }
      else if (act === "autonext") {
        const cb = $("hcpAutoNext");
        if (cb) { cb.checked = !cb.checked; _playerSavePrefs({ autoNext: cb.checked }, true); }
        if ($("hcpMenuAutoNextTxt")) $("hcpMenuAutoNextTxt").textContent = `自动连播：${cb && cb.checked ? "开" : "关"}`;
        _hcpShowHud(`自动连播：${cb && cb.checked ? "开" : "关"}`);
      } else if (act === "catautonext") {
        const nextOn = !_hcpIsCatAutoNextEnabled();
        _hcpSetCatAutoNext(nextOn);
        _hcpShowHud(`分类连播：${nextOn ? "开" : "关"}`);
      } else if (act === "nextitem") {
        _hcpCloseMenu();
        if (hcpState.catQueue) _hcpPlayInCategory(hcpState.catQueue.idx + 1, "切换下一部视频");
        else toast("当前无分类连播列表");
      } else if (act === "restart") {
        _hcpCloseMenu();
        if (v) { v.currentTime = 0; v.play().catch(() => {}); }
        _hcpShowHud("已重头播放");
      } else if (act === "searchsame") {
        const t = (hcpState.item && hcpState.item.title) || "";
        _hcpCloseMenu();
        hcCopyTitleToSearch(t);
      } else if (act === "m3u") {
        _hcpCloseMenu();
        if ($("hcpExportM3uBtn")) $("hcpExportM3uBtn").click();
      } else if (act === "download") {
        _hcpCloseMenu();
        if ($("hcpDlBtn")) $("hcpDlBtn").click();
      }
    };
  });
}

function _hcpSyncMuteBtn() {
  const v = $("hcpVideo");
  const btn = $("hcpMuteBtn");
  if (!v || !btn) return;
  btn.textContent = (v.muted || v.volume === 0) ? "🔇" : "🔊";
}

async function _hcpToggleNativePip() {
  const v = $("hcpVideo");
  if (!v) return;
  if (hcpState.pipWin && !hcpState.pipWin.closed) _hcpClosePip();
  if (document.pictureInPictureElement) {
    try { await document.exitPictureInPicture(); } catch {}
    return;
  }
  if (typeof v.requestPictureInPicture === "function") {
    try {
      await v.requestPictureInPicture();
      _hcpShowHud("已弹出原生画中画");
    } catch (e) {
      toast(`画中画启动失败: ${e.message || e}`, 3000);
    }
  } else {
    toast("当前浏览器不支持画中画", 2500);
  }
}

function _hcpToggleFullscreen() {
  const wrap = document.querySelector(".hcp-video-wrap");
  const v = $("hcpVideo");
  if (document.fullscreenElement) {
    document.exitFullscreen().catch(() => {});
  } else if (wrap && wrap.requestFullscreen) {
    wrap.requestFullscreen().catch(() => { if (v && v.requestFullscreen) v.requestFullscreen().catch(() => {}); });
  } else if (v && v.requestFullscreen) {
    v.requestFullscreen().catch(() => {});
  }
}

function _hcpTakeScreenshot() {
  const v = $("hcpVideo");
  if (!v || !v.videoWidth || !v.videoHeight) return toast("当前没有可截取的画面");
  try {
    const c = document.createElement("canvas");
    c.width = v.videoWidth;
    c.height = v.videoHeight;
    c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
    const url = c.toDataURL("image/png");
    const a = document.createElement("a");
    const rawName = (($("hcpTitle") && $("hcpTitle").textContent) || "shot").replace(/[\\/:*?"<>|]/g, "_");
    a.href = url;
    a.download = `${rawName}_${Math.floor(v.currentTime || 0)}s.png`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    _hcpShowHud("已保存截图");
  } catch {
    toast("当前视频源跨域受限，浏览器禁止直接截图", 3000);
  }
}

function _hcpSeekBy(delta) {
  const v = $("hcpVideo");
  if (!v || !Number.isFinite(v.duration)) return;
  v.currentTime = Math.max(0, Math.min(v.duration, (v.currentTime || 0) + delta));
  _hcpShowHud(delta > 0 ? `快进 +${delta}s` : `快退 ${delta}s`);
}

function _hcpRestorePipVideo() {
  const wrap = document.querySelector(".hcp-video-wrap");
  const v = $("hcpVideo");
  if (wrap && v && v.parentElement !== wrap) {
    wrap.insertBefore(v, wrap.firstChild);
  }
  const btn = $("hcpPipBtn");
  if (btn) btn.textContent = "独立小窗";
}

function _hcpClosePip() {
  if (hcpState.pipWin && !hcpState.pipWin.closed) {
    try { hcpState.pipWin.close(); } catch {}
  }
  hcpState.pipWin = null;
  _hcpRestorePipVideo();
  try {
    if (document.pictureInPictureElement) document.exitPictureInPicture().catch(() => {});
  } catch {}
}

async function _hcpTogglePip() {
  const v = $("hcpVideo");
  if (!v) return;
  if (hcpState.pipWin && !hcpState.pipWin.closed) {
    _hcpClosePip();
    return;
  }
  if (document.pictureInPictureElement) {
    try { await document.exitPictureInPicture(); } catch {}
    const btn = $("hcpPipBtn");
    if (btn) btn.textContent = "独立小窗";
    return;
  }
  // 优先使用 Document Picture-in-Picture（可带上一集/下一集控制条弹出浏览器外）
  if (window.documentPictureInPicture && typeof window.documentPictureInPicture.requestWindow === "function") {
    try {
      const pipWin = await window.documentPictureInPicture.requestWindow({ width: 520, height: 340 });
      hcpState.pipWin = pipWin;
      const doc = pipWin.document;
      doc.title = ($("hcpTitle") && $("hcpTitle").textContent) || "独立小窗播放";
      const st = doc.createElement("style");
      st.textContent = "html,body{margin:0;padding:0;width:100%;height:100%;background:#000;color:#e2e8f0;font-family:system-ui,sans-serif;display:flex;flex-direction:column;overflow:hidden}video{flex:1;width:100%;min-height:0;background:#000;object-fit:contain}.bar{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 10px;background:#0f172a;border-top:1px solid rgba(148,163,184,.2);font-size:12px}.bar button{background:#1e293b;color:#f1f5f9;border:1px solid rgba(148,163,184,.3);border-radius:6px;padding:3px 10px;cursor:pointer;font-size:12px}.bar button:hover{background:#334155}";
      doc.head.appendChild(st);
      doc.body.appendChild(v);
      const bar = doc.createElement("div");
      bar.className = "bar";
      const prevBtn = doc.createElement("button"); prevBtn.textContent = "上一集";
      prevBtn.onclick = () => _hcpGoPrevMainEp();
      const nextBtn = doc.createElement("button"); nextBtn.textContent = "下一集";
      nextBtn.onclick = () => _hcpGoNextMainEp();
      const backBtn = doc.createElement("button"); backBtn.textContent = "回主窗";
      backBtn.onclick = () => _hcpClosePip();
      bar.append(prevBtn, nextBtn, backBtn);
      doc.body.appendChild(bar);
      pipWin.addEventListener("pagehide", () => {
        hcpState.pipWin = null;
        _hcpRestorePipVideo();
      }, { once: true });
      const btn = $("hcpPipBtn");
      if (btn) btn.textContent = "收回主窗";
      return;
    } catch { /* 自动降级至原生视频画中画 */ }
  }
  if (typeof v.requestPictureInPicture === "function") {
    try {
      await v.requestPictureInPicture();
      const btn = $("hcpPipBtn");
      if (btn) btn.textContent = "退出小窗";
      v.addEventListener("leavepictureinpicture", () => {
        const b = $("hcpPipBtn");
        if (b) b.textContent = "独立小窗";
      }, { once: true });
    } catch (e) {
      toast(`画中画启动失败: ${e.message || e}`, 3000);
    }
  } else {
    toast("当前浏览器不支持画中画，可使用「外部播放」打开 PotPlayer/VLC", 3500);
  }
}

function _hcpResetWindowPos() {
  const card = $("hcpCard");
  if (!card) return;
  card.classList.remove("hcp-dragged");
  card.style.left = "";
  card.style.top = "";
}

function _hcpBindDrag() {
  if (hcpState.dragBound) return;
  const head = $("hcpHead");
  const card = $("hcpCard");
  if (!head || !card) return;
  hcpState.dragBound = true;
  let dragging = false, startX = 0, startY = 0, origL = 0, origT = 0;
  head.addEventListener("dblclick", (e) => {
    if (e.target.closest("button,select,input,label")) return;
    _hcpResetWindowPos();
  });
  head.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || e.target.closest("button,select,input,label")) return;
    const rect = card.getBoundingClientRect();
    card.classList.add("hcp-dragged");
    card.style.left = `${rect.left}px`;
    card.style.top = `${rect.top}px`;
    dragging = true;
    startX = e.clientX;
    startY = e.clientY;
    origL = rect.left;
    origT = rect.top;
    try { head.setPointerCapture(e.pointerId); } catch {}
    e.preventDefault();
  });
  head.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    const maxL = Math.max(8, window.innerWidth - 120);
    const maxT = Math.max(8, window.innerHeight - 60);
    const nextL = Math.min(maxL, Math.max(8 - (card.offsetWidth - 120), origL + (e.clientX - startX)));
    const nextT = Math.min(maxT, Math.max(0, origT + (e.clientY - startY)));
    card.style.left = `${Math.round(nextL)}px`;
    card.style.top = `${Math.round(nextT)}px`;
  });
  const endDrag = (e) => {
    if (!dragging) return;
    dragging = false;
    try { head.releasePointerCapture(e.pointerId); } catch {}
  };
  head.addEventListener("pointerup", endDrag);
  head.addEventListener("pointercancel", endDrag);
}

function _hcpCancelPreload() {
  if (hcpState.preloadAbort) {
    try { hcpState.preloadAbort.abort(); } catch {}
    hcpState.preloadAbort = null;
  }
  hcpState.preloadKey = "";
}

async function _hcpPreloadNextStream(item, idx0) {
  if (!item || hcpState.localMode) return;
  const eps = hcpState.episodes || [];
  if (!eps.length) return;
  // 省流模式自动跳过后台分片预加载
  try {
    const conn = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
    if (conn && conn.saveData) return;
  } catch {}
  const nextIdx = _hcpFindNextMainEpIdx(idx0);
  if (nextIdx < 0) return;
  const nextEp = eps[nextIdx];
  const nextEp1 = nextEp.index || (nextIdx + 1);
  const key = `${item.provider_id}|${item.item_id}|${nextEp1}`;
  if (hcpState.preloadKey === key || (hcpState.preloadDone && hcpState.preloadDone.has(key))) return;

  _hcpCancelPreload();
  const ctrl = new AbortController();
  hcpState.preloadAbort = ctrl;
  hcpState.preloadKey = key;

  try {
    const info = await _hcpFetchPlayInfo(item, nextEp1);
    if (ctrl.signal.aborted || hcpState.preloadKey !== key) return;
    if (!info || !info.stream_url || info.is_local) return;
    const url = info.stream_url;
    if (info.is_hls || /\.m3u8(\?|$)/i.test(url)) {
      // HLS：先拉取 m3u8 列表，再静默预热前 2 个 TS 分片到浏览器 HTTP 缓存
      const mRes = await fetch(url, { signal: ctrl.signal, credentials: "same-origin" });
      if (!mRes.ok || ctrl.signal.aborted) return;
      const mText = await mRes.text();
      if (ctrl.signal.aborted) return;
      const base = new URL(url, window.location.href);
      const lines = mText.split(/\r?\n/).map((l) => l.trim()).filter((l) => l && !l.startsWith("#"));
      // 如果是主播放列表（含子 m3u8），再向下跟进一层
      let segUrls = [];
      if (lines.length && /\.m3u8(\?|$)/i.test(lines[0])) {
        const subUrl = new URL(lines[0], base).href;
        const sRes = await fetch(subUrl, { signal: ctrl.signal, credentials: "same-origin" });
        if (!sRes.ok || ctrl.signal.aborted) return;
        const sText = await sRes.text();
        const sBase = new URL(subUrl, base);
        segUrls = sText.split(/\r?\n/).map((l) => l.trim()).filter((l) => l && !l.startsWith("#")).slice(0, 2).map((l) => new URL(l, sBase).href);
      } else {
        segUrls = lines.slice(0, 2).map((l) => new URL(l, base).href);
      }
      for (const seg of segUrls) {
        if (ctrl.signal.aborted || hcpState.preloadKey !== key) return;
        await fetch(seg, { signal: ctrl.signal, credentials: "same-origin" }).then((r) => r.arrayBuffer()).catch(() => {});
      }
    } else {
      // 直链 MP4：仅预热前 2MB（不占移动端硬件解码器）
      await fetch(url, {
        signal: ctrl.signal,
        headers: { Range: "bytes=0-2097151" },
        credentials: "same-origin",
      }).then((r) => r.arrayBuffer()).catch(() => {});
    }
    if (!ctrl.signal.aborted && hcpState.preloadKey === key) {
      if (!hcpState.preloadDone) hcpState.preloadDone = new Set();
      hcpState.preloadDone.add(key);
    }
  } catch {
    // 后台预加载失败静默忽略，绝不打扰当前播放
  }
}

function _hcpMaybeTriggerPreload() {
  const v = $("hcpVideo");
  if (!v || hcpState.localMode) return;
  if (!hcpState.item || !(hcpState.episodes || []).length) return;
  // 确保当前集已就绪（readyState >= 2）且列表已加载完毕再开始预加载下一集，不与当前集抢带宽
  if (v.readyState >= 2) {
    _hcpPreloadNextStream(hcpState.item, hcpState.curEpIdx);
  }
}

function _hcpCloseModal() {
  clearTimeout(hcpState.catAutoTimer);
  _hcpCancelPreload();
  _hcpClosePip();
  _hcpExitForceLandscape();
  try { if (screen.orientation && screen.orientation.unlock) screen.orientation.unlock(); } catch {}
  try { if (document.fullscreenElement) document.exitFullscreen(); } catch {}
  _hcpSaveProgress(true);
  if (hcpState.saveTimer) { clearInterval(hcpState.saveTimer); hcpState.saveTimer = null; }
  _hcpDestroyHls();
  hcpState.reqSeq++;
  const m = $("hcPlayerModal");
  if (m) m.classList.add("hidden");
}

function _hcpRenderSeasons() {
  const bar = $("hcpSeasonsBar");
  if (!bar) return;
  const list = hcpState.seasons || [];
  if (list.length <= 1) {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }
  bar.classList.remove("hidden");
  bar.innerHTML = list.map((s, idx) =>
    `<button type="button" class="hcp-chip ${idx === hcpState.curSeasonIdx ? "active" : ""}" data-hcp-s="${idx}">${esc(s.label || s.title || `第${idx + 1}季`)}</button>`
  ).join("");
  bar.querySelectorAll("[data-hcp-s]").forEach((b) => {
    b.onclick = () => _hcpSwitchSeason(Number(b.dataset.hcpS), true);
  });
}

function _hcpRenderEpisodes() {
  const rBar = $("hcpRangesBar");
  const grid = $("hcpEpGrid");
  if (!grid || !rBar) return;
  const eps = hcpState.episodes || [];
  if (!eps.length) {
    rBar.classList.add("hidden");
    grid.innerHTML = `<div class="muted" style="grid-column:1/-1">暂无可播放分集</div>`;
    return;
  }
  const sz = hcpState.rangeSize;
  const totalRanges = Math.ceil(eps.length / sz);
  if (totalRanges > 1) {
    rBar.classList.remove("hidden");
    rBar.innerHTML = Array.from({ length: totalRanges }, (_, ri) => {
      const a = ri * sz + 1;
      const b = Math.min(eps.length, (ri + 1) * sz);
      return `<button type="button" class="hcp-chip ${ri === hcpState.rangeIdx ? "active" : ""}" data-hcp-r="${ri}">${a}-${b}</button>`;
    }).join("");
    rBar.querySelectorAll("[data-hcp-r]").forEach((btn) => {
      btn.onclick = () => { hcpState.rangeIdx = Number(btn.dataset.hcpR); _hcpRenderEpisodes(); };
    });
  } else {
    rBar.classList.add("hidden");
    rBar.innerHTML = "";
  }
  const start = hcpState.rangeIdx * sz;
  const slice = eps.slice(start, start + sz);
  grid.innerHTML = slice.map((ep, off) => {
    const idx = start + off;
    const isRec = Boolean(ep.is_rec);
    const lbl = isRec
      ? `推·${ep.short_label || ep.title || `推荐${idx}`}`
      : (ep.short_label || (ep.episode_number ? `${ep.episode_number}集` : (ep.title || `${idx + 1}`)));
    const locCls = ep.is_local ? "is-local" : "";
    const recCls = isRec ? "is-rec" : "";
    const tip = `${isRec ? "【相关推荐】" : ""}${ep.title || lbl}${ep.is_local ? "（本地已下载·秒开）" : ""}`;
    return `<button type="button" class="hcp-ep-btn ${idx === hcpState.curEpIdx ? "active" : ""} ${locCls} ${recCls}" data-hcp-ep="${idx}" title="${esc(tip)}">${esc(lbl)}</button>`;
  }).join("");
  grid.querySelectorAll("[data-hcp-ep]").forEach((btn) => {
    btn.onclick = () => _hcpPlayEpisode(Number(btn.dataset.hcpEp));
  });
}

async function _hcpFetchPlayInfo(item, epIndex1) {
  const key = `${item.provider_id}|${item.item_id}|${epIndex1}`;
  if (hcpState.prefetch[key]) return hcpState.prefetch[key];
  if (!hcpState.inflight) hcpState.inflight = {};
  if (hcpState.inflight[key]) return hcpState.inflight[key];
  const qs = new URLSearchParams({ provider_id: item.provider_id, item_id: item.item_id, ep: String(epIndex1) });
  state.hc.fgBusy = (state.hc.fgBusy || 0) + 1;
  const p = api(`${HC_API}/play_url?${qs.toString()}`).then((r) => {
    hcpState.prefetch[key] = r;
    delete hcpState.inflight[key];
    return r;
  }).catch((err) => {
    delete hcpState.inflight[key];
    throw err;
  }).finally(() => {
    state.hc.fgBusy = Math.max(0, (state.hc.fgBusy || 0) - 1);
  });
  hcpState.inflight[key] = p;
  return p;
}

function _hcpAttachStream(info, resumeSec = 0) {
  const v = $("hcpVideo");
  if (!v) return;
  _hcpDestroyHls();
  _playerBindPersist(v);
  _playerApplyToEl(v);
  const src = info.stream_url;
  const isHls = Boolean(info.is_hls);
  const applySeekAndPlay = () => {
    _playerApplyToEl(v);
    _hcpReapplyUiVol();
    if (resumeSec > 2) {
      try {
        if (!v.duration || resumeSec < v.duration - 4) v.currentTime = resumeSec;
      } catch {}
    }
    _hcpSetOverlay("");
    v.play().catch(() => {});
  };
  if (isHls && window.Hls && window.Hls.isSupported()) {
    const hls = new window.Hls({ enableWorker: true, maxBufferLength: 30 });
    hcpState.hls = hls;
    hls.loadSource(src);
    hls.attachMedia(v);
    hls.on(window.Hls.Events.MANIFEST_PARSED, () => {
      if (resumeSec > 2) {
        v.addEventListener("loadedmetadata", applySeekAndPlay, { once: true });
      } else {
        applySeekAndPlay();
      }
    });
    hls.on(window.Hls.Events.ERROR, (_, data) => {
      if (data && data.fatal) _hcpSetOverlay("播放流加载异常，可尝试切换其他集数");
    });
  } else {
    v.src = src;
    v.onloadedmetadata = applySeekAndPlay;
    v.onerror = () => { _hcpSetOverlay("播放失败，可尝试切换其他集数"); };
  }
}

async function _hcpPlayEpisode(idx0, resumeSec = 0) {
  const eps = hcpState.episodes || [];
  if (!eps.length || idx0 < 0 || idx0 >= eps.length) return;
  const item = hcpState.item;
  if (!item) return;

  if (hcpState.curEpIdx !== idx0 && !hcpState.localMode) _hcpSaveProgress(false);
  hcpState.curEpIdx = idx0;
  hcpState.rangeIdx = Math.floor(idx0 / hcpState.rangeSize);
  _hcpRenderEpisodes();

  const ep = eps[idx0];
  const epNum1 = ep.index || (idx0 + 1);
  // 每次渲染选集或切集时同步标题与 OSC 信息
  _hcpSyncOscTitle();
  _hcpUpdateOsc();
  const rBtn = $("hcpRestartBtn");
  if (rBtn) rBtn.classList.toggle("hidden", !(resumeSec > 2));
  // 本地播放模式：直接挂载本地文件流，无需向 Happy Capy 解析选集
  if (hcpState.localMode && ep.local_url) {
    const sizePart = ep.size > 0 ? ` · ${fmtSize(ep.size)}` : "";
    $("hcpSub").textContent = `本地播放 · 第 ${idx0 + 1} / ${eps.length} 项${sizePart}`;
    _hcpSetOverlay("");
    _hcpAttachStream({ stream_url: ep.local_url, is_hls: false }, resumeSec);
    return;
  }
  const locHint = ep.is_local ? " · 本地秒开" : "";
  const resumeHint = resumeSec > 2 ? ` · 续播 ${_hcpFmtSec(resumeSec)}` : "";
  const epDesc = ep.is_rec ? `推荐: ${ep.short_label || ep.title}` : (ep.short_label || `第 ${ep.episode_number || epNum1} / ${eps.length} 集`);
  $("hcpSub").textContent = `${item.provider_title || ""} · ${epDesc}${locHint}${resumeHint}`;
  _hcpSetOverlay(`正在${ep.is_local ? "加载本地" : "解析"} ${ep.is_rec ? (ep.short_label || "推荐视频") : `第 ${ep.episode_number || epNum1} 集`}...`);
  const mySeq = ++hcpState.reqSeq;

  try {
    const info = await _hcpFetchPlayInfo(item, epNum1);
    if (mySeq !== hcpState.reqSeq) return;
    if (info.is_local && !locHint) {
      $("hcpSub").textContent = `${item.provider_title || ""} · 第 ${ep.episode_number || epNum1} / ${eps.length} 集 · 本地秒开${resumeHint}`;
    }
    _hcpAttachStream(info, resumeSec);
    // 后台仅预解析下一集地址，真正分片预加载等当前集 readyState>=2 且列表就绪后触发（避免抢带宽）
    const nextMainIdx = _hcpFindNextMainEpIdx(idx0);
    if (nextMainIdx >= 0) {
      const nextEp = eps[nextMainIdx];
      _hcpFetchPlayInfo(item, nextEp.index || (nextMainIdx + 1)).catch(() => {});
    }
    _hcpMaybeTriggerPreload();
  } catch (e) {
    if (mySeq !== hcpState.reqSeq) return;
    _hcpSetOverlay(`解析失败: ${e.message}`);
    _hcpScheduleFailSkip(mySeq, `解析失败: ${e.message}`);
  }
}

async function _hcpSwitchSeason(sIdx, autoPlay = true, tryResume = false) {
  const target = (hcpState.seasons || [])[sIdx];
  if (!target) return;
  hcpState.curSeasonIdx = sIdx;
  hcpState.item = target;
  hcpState.episodes = [];
  hcpState.curEpIdx = 0;
  hcpState.rangeIdx = 0;
  $("hcpTitle").textContent = target.title || "在线播放";
  $("hcpTitle").title = target.title || "在线播放";
  $("hcpSub").textContent = `${target.provider_title || ""} · 正在秒开起播...`;
  _hcpSyncOscTitle();
  _hcpRenderSeasons();
  _hcpRenderEpisodes();
  _hcpSetOverlay("正在解析当前集播放地址...");
  const tStart = Date.now();
  const mySeq = ++hcpState.reqSeq;

  // 秒开核心：并发请求 play_url 与 episodes 列表，谁先回来先播，绝不阻塞等选集清单！
  let hintEp1 = 1;
  let hintResumeSec = 0;
  if (autoPlay && tryResume) {
    const rec0 = _hcpReadWatchHistory()[`${target.provider_id}|${target.item_id}`];
    if (rec0 && Number(rec0.ep_idx) >= 0) {
      const nearEnd0 = rec0.duration > 15 && rec0.time_sec >= rec0.duration - 8;
      hintEp1 = Number(rec0.ep_idx) + (nearEnd0 ? 2 : 1);
      hintResumeSec = nearEnd0 ? 0 : Number(rec0.time_sec || 0);
    }
  }
  let fastStarted = false;
  let fastFailed = false;
  let fastStartedEp1 = -1;
  const playPromise = autoPlay
    ? _hcpFetchPlayInfo(target, hintEp1).then((info) => {
        if (mySeq !== hcpState.reqSeq) return;
        fastStarted = true;
        fastStartedEp1 = hintEp1;
        const fastSec = ((Date.now() - tStart) / 1000).toFixed(1);
        const locTxt = info.is_local ? " · 本地秒开" : "";
        const resTxt = hintResumeSec > 2 ? ` · 续播 ${_hcpFmtSec(hintResumeSec)}` : "";
        $("hcpSub").textContent = `${target.provider_title || ""} · 第 ${hintEp1} 集${locTxt}${resTxt} · 后台加载选集中...`;
        _hcpAttachStream(info, hintResumeSec);
        if (typeof _hcpShowHud === "function") _hcpShowHud(`已起播 (${fastSec}s)`);
      }).catch(() => {
        fastFailed = true;
      })
    : Promise.resolve();

  try {
    const qs = new URLSearchParams({ provider_id: target.provider_id, title: target.title, item_id: target.item_id });
    const r = await api(`${HC_API}/episodes?${qs.toString()}`);
    if (mySeq !== hcpState.reqSeq) return;
    hcpState.episodes = Array.isArray(r.episodes) ? r.episodes : [];
    const epSec = ((Date.now() - tStart) / 1000).toFixed(1);
    _hcpRenderEpisodes();
    if (autoPlay && hcpState.episodes.length) {
      let startIdx = _hcpFindNextMainEpIdx(-1);
      if (startIdx < 0) {
        _hcpScheduleFailSkip(mySeq, "未找到正片分集（已跳过推荐）");
        return;
      }
      let startSec = 0;
      if (tryResume) {
        const rec = _hcpReadWatchHistory()[`${target.provider_id}|${target.item_id}`];
        if (rec && Number(rec.ep_idx) >= 0 && Number(rec.ep_idx) < hcpState.episodes.length && !hcpState.episodes[rec.ep_idx].is_rec) {
          const nearEnd = rec.duration > 15 && rec.time_sec >= rec.duration - 8;
          const nextMain = _hcpFindNextMainEpIdx(rec.ep_idx);
          if (nearEnd && nextMain >= 0) {
            startIdx = nextMain;
            startSec = 0;
          } else {
            startIdx = rec.ep_idx;
            startSec = nearEnd ? 0 : Number(rec.time_sec || 0);
          }
        }
      }
      const targetEp = hcpState.episodes[startIdx];
      const targetEp1 = (targetEp && targetEp.index) || (startIdx + 1);
      // 若秒开已成功挂载的就是目标正片，无需中断播放！直接同步 UI、选集高亮并预解析下一集正片
      if (fastStarted && fastStartedEp1 === targetEp1) {
        hcpState.curEpIdx = startIdx;
        hcpState.rangeIdx = Math.floor(startIdx / hcpState.rangeSize);
        _hcpRenderEpisodes();
        _hcpSyncOscTitle();
        const locHint = targetEp && targetEp.is_local ? " · 本地秒开" : "";
        const resumeHint = startSec > 2 ? ` · 续播 ${_hcpFmtSec(startSec)}` : "";
        const epDesc = targetEp.short_label || `第 ${targetEp.episode_number || targetEp1} / ${hcpState.episodes.length} 集`;
        $("hcpSub").textContent = `${target.provider_title || ""} · ${epDesc}${locHint}${resumeHint}`;
        const nextMainIdx = _hcpFindNextMainEpIdx(startIdx);
        if (nextMainIdx >= 0) {
          const ne = hcpState.episodes[nextMainIdx];
          _hcpFetchPlayInfo(target, ne.index || (nextMainIdx + 1)).catch(() => {});
        }
        _hcpMaybeTriggerPreload();
        return;
      }
      // 尚未开播或目标正片与 hint 不同（例如第1项是推荐），走标准播放流程
      if (!fastStarted && !fastFailed) {
        await Promise.race([playPromise, new Promise((res) => setTimeout(res, 150))]);
        if (mySeq !== hcpState.reqSeq) return;
        if (fastStarted && fastStartedEp1 === targetEp1) {
          hcpState.curEpIdx = startIdx;
          hcpState.rangeIdx = Math.floor(startIdx / hcpState.rangeSize);
          _hcpRenderEpisodes();
          _hcpSyncOscTitle();
          return;
        }
      }
      _hcpSetOverlay(`选集就绪 (${epSec}s)，正在解析播放地址...`);
      await _hcpPlayEpisode(startIdx, startSec);
    } else if (!hcpState.episodes.length) {
      if (!fastStarted) {
        _hcpSetOverlay("该组件暂未返回可播放选集");
        _hcpScheduleFailSkip(mySeq, "暂无可播放选集");
      }
    }
  } catch (e) {
    if (mySeq !== hcpState.reqSeq) return;
    if (fastStarted) {
      // 已秒开成功播放中，仅选集清单失败时不要打断播放
      $("hcpSub").textContent = `${target.provider_title || ""} · 第 ${hintEp1} 集（选集加载失败，当前可正常观看）`;
      return;
    }
    const msg = String(e.message || e).replace(/^获取选集失败[:：]\s*/, "");
    _hcpSetOverlay(`获取选集失败：${msg}（可点右上角「🔍 搜索栏」换其他源试试）`);
    _hcpScheduleFailSkip(mySeq, `获取选集失败`);
  }
}

function _hcpHandleEnded() {
  if (!$("hcpAutoNext") || !$("hcpAutoNext").checked) return;
  const nextMainIdx = _hcpFindNextMainEpIdx(hcpState.curEpIdx);
  if (nextMainIdx >= 0) {
    _hcpPlayEpisode(nextMainIdx);
    return;
  }
  if (hcpState.curSeasonIdx + 1 < hcpState.seasons.length) {
    toast("本季已播完，自动切换下一季");
    _hcpSwitchSeason(hcpState.curSeasonIdx + 1, true);
    return;
  }
  if (!hcpState.localMode && _hcpIsCatAutoNextEnabled() && hcpState.catQueue) {
    _hcpPlayInCategory(hcpState.catQueue.idx + 1, "本视频正片已播完，自动播放下一部");
  }
}

async function hcOpenLocalPlaylist(items, startIndex = 0, title = "") {
  const modal = $("hcPlayerModal");
  if (!modal) return;
  // 过滤掉混在目录里的 .nfo / .json 等非视频文件，保留纯净播放列表
  const rawCur = items[startIndex];
  const videoItems = items.filter((it) => it && it.kind === "video");
  if (!videoItems.length) return;
  const startIdx = Math.max(0, videoItems.findIndex((it) => it === rawCur || (rawCur && it.abs_path && it.abs_path === rawCur.abs_path) || (rawCur && it.path && it.path === rawCur.path)));
  const first = videoItems[startIdx] || videoItems[0];

  hcpState.localMode = true;
  hcpState.locked = false;
  hcpState.catQueue = null;
  clearTimeout(hcpState.catAutoTimer);
  _hcpSyncCatQueueBtns();
  modal.classList.remove("hidden");
  _hcpDestroyHls();
  _hcpBindDrag();
  _hcpBindOscAndMenu();
  if ($("hcpMpvMenu")) $("hcpMpvMenu").classList.add("hidden");
  if ($("hcpInfoPanel")) $("hcpInfoPanel").classList.add("hidden");
  if ($("hcpTouchSliders")) $("hcpTouchSliders").classList.add("hidden");
  if ($("hcpVideoWrap")) $("hcpVideoWrap").classList.remove("hcp-locked");
  if ($("hcpLockBtn")) $("hcpLockBtn").textContent = "🔓";
  if ($("hcpDlBtn")) $("hcpDlBtn").classList.add("hidden");
  if ($("hcpSearchSameBtn")) $("hcpSearchSameBtn").classList.add("hidden");
  if ($("hcpExportM3uBtn")) $("hcpExportM3uBtn").classList.add("hidden");
  _hcpSetDrawerOpen(videoItems.length > 1 && _hcpIsDrawerSavedOpen(), false);
  _hcpShowOsc();

  const localEpisodes = videoItems.map((it, i) => ({
    index: i + 1,
    episode_number: i + 1,
    title: it.name || `第 ${i + 1} 项`,
    short_label: (it.name || `第${i + 1}项`).replace(/\.[^.]+$/, ""),
    is_local: true,
    size: it.size || 0,
    abs_path: it.abs_path || "",
    local_url: _mfStreamUrl(it, false),
    dl_url: _mfStreamUrl(it, true),
  }));

  hcpState.item = {
    provider_id: "_local_",
    provider_title: "本地文件",
    item_id: first.abs_path || first.path || first.name || "local",
    title: title || first.name || "本地播放",
  };
  hcpState.seasons = [hcpState.item];
  hcpState.curSeasonIdx = 0;
  hcpState.episodes = localEpisodes;
  hcpState.curEpIdx = startIdx;
  hcpState.rangeIdx = Math.floor(startIdx / hcpState.rangeSize);
  hcpState.prefetch = {};

  $("hcpCloseBtn").onclick = _hcpCloseModal;
  if ($("hcpPipBtn")) $("hcpPipBtn").onclick = _hcpTogglePip;
  if ($("hcpNativePipBtn")) $("hcpNativePipBtn").onclick = _hcpToggleNativePip;
  if ($("hcpSpeedSel")) {
    $("hcpSpeedSel").value = String(_hcpGetSavedSpeed());
    $("hcpSpeedSel").onchange = () => _hcpSetSpeed(Number($("hcpSpeedSel").value), true);
  }
  if ($("hcpMuteBtn")) $("hcpMuteBtn").onclick = () => {
    const vv = $("hcpVideo");
    if (!vv) return;
    vv.muted = !vv.muted;
    _hcpSyncMuteBtn();
    _hcpSyncTouchBar();
    _hcpShowHud(vv.muted ? "已静音" : _hcpFmtVol(_hcpGetUiVol(), false));
  };
  if ($("hcpShotBtn")) $("hcpShotBtn").onclick = _hcpTakeScreenshot;
  if ($("hcpFullBtn")) $("hcpFullBtn").onclick = _hcpToggleFullscreen;
  if ($("hcpRotateBtn")) $("hcpRotateBtn").onclick = _hcpToggleRotate;
  $("hcpPrevBtn").onclick = _hcpGoPrevMainEp;
  $("hcpNextBtn").onclick = _hcpGoNextMainEp;
  if ($("hcpExtPlayerSel")) {
    $("hcpExtPlayerSel").onchange = () => {
      const p = $("hcpExtPlayerSel").value;
      $("hcpExtPlayerSel").value = "";
      const ep = hcpState.episodes[hcpState.curEpIdx];
      if (!p || !ep) return;
      const sec = $("hcpVideo") ? Math.floor(Number($("hcpVideo").currentTime || 0)) : 0;
      _launchExternalPlayer(p, window.location.origin + ep.local_url, ep.abs_path, sec);
    };
  }
  const v = $("hcpVideo");
  if (v) {
    _playerBindPersist(v);
    v.onended = _hcpHandleEnded;
  }
  _hcpRenderSeasons();
  _hcpRenderEpisodes();
  _hcpSyncTouchBar();
  await _hcpPlayEpisode(startIdx, 0);
}

async function hcOpenPlayerModal(item, catQueueCtx = null) {
  // 前台打开播放时提高播放优先级（后台搜索通过 fgBusy 自动让路，不再强行暂停，只有点暂停/停止才停）
  const modal = $("hcPlayerModal");
  if (!modal) return;
  clearTimeout(hcpState.catAutoTimer);
  hcpState.localMode = false;
  hcpState.locked = false;
  hcpState.catQueue = catQueueCtx ? { ...catQueueCtx, failStreak: 0, loadingMore: false } : null;
  _hcpSetCatAutoNext(_hcpIsCatAutoNextEnabled());
  if ($("hcpCatAutoNext")) {
    $("hcpCatAutoNext").onchange = () => {
      _hcpSetCatAutoNext($("hcpCatAutoNext").checked);
      toast(`分类连播：${$("hcpCatAutoNext").checked ? "已开启" : "已关闭"}`);
    };
  }
  if ($("hcpPrevItemBtn")) {
    $("hcpPrevItemBtn").onclick = () => {
      if (hcpState.catQueue) _hcpPlayInCategory(hcpState.catQueue.idx - 1, "切换上一部视频");
    };
  }
  if ($("hcpNextItemBtn")) {
    $("hcpNextItemBtn").onclick = () => {
      if (hcpState.catQueue) _hcpPlayInCategory(hcpState.catQueue.idx + 1, "切换下一部视频");
    };
  }
  _hcpSyncCatQueueBtns();
  if ($("hcpDlBtn")) $("hcpDlBtn").classList.remove("hidden");
  if ($("hcpSearchSameBtn")) $("hcpSearchSameBtn").classList.remove("hidden");
  if ($("hcpExportM3uBtn")) $("hcpExportM3uBtn").classList.remove("hidden");
  if ($("hcpTouchSliders")) $("hcpTouchSliders").classList.add("hidden");
  if ($("hcpVideoWrap")) $("hcpVideoWrap").classList.remove("hcp-locked");
  if ($("hcpLockBtn")) $("hcpLockBtn").textContent = "🔓";
  modal.classList.remove("hidden");
  _hcpDestroyHls();
  _hcpBindDrag();
  _hcpBindOscAndMenu();
  if ($("hcpMpvMenu")) $("hcpMpvMenu").classList.add("hidden");
  if ($("hcpInfoPanel")) $("hcpInfoPanel").classList.add("hidden");
  _hcpSetDrawerOpen(_hcpIsDrawerSavedOpen(), false);
  _hcpShowOsc();

  hcpState.prefetch = {};
  hcpState.inflight = {};
  _hcpCancelPreload();
  hcpState.preloadDone = new Set();
  hcpState.seasons = [{
    provider_id: item.provider_id,
    provider_title: item.provider_title,
    item_id: item.item_id,
    title: item.title,
    label: "当前季",
    raw: item,
  }];
  hcpState.curSeasonIdx = 0;

  // 绑定控制按钮
  $("hcpCloseBtn").onclick = _hcpCloseModal;
  if ($("hcpPipBtn")) $("hcpPipBtn").onclick = _hcpTogglePip;
  if ($("hcpNativePipBtn")) $("hcpNativePipBtn").onclick = _hcpToggleNativePip;
  if ($("hcpSpeedSel")) {
    $("hcpSpeedSel").value = String(_hcpGetSavedSpeed());
    $("hcpSpeedSel").onchange = () => _hcpSetSpeed(Number($("hcpSpeedSel").value), true);
  }
  if ($("hcpBack10Btn")) $("hcpBack10Btn").onclick = () => _hcpSeekBy(-10);
  if ($("hcpFwd10Btn")) $("hcpFwd10Btn").onclick = () => _hcpSeekBy(10);
  if ($("hcpMuteBtn")) $("hcpMuteBtn").onclick = () => {
    const vv = $("hcpVideo");
    if (!vv) return;
    vv.muted = !vv.muted;
    _hcpSyncMuteBtn();
    _hcpShowHud(vv.muted ? "已静音" : `音量 ${Math.round(vv.volume * 100)}%`);
  };
  if ($("hcpShotBtn")) $("hcpShotBtn").onclick = _hcpTakeScreenshot;
  if ($("hcpFullBtn")) $("hcpFullBtn").onclick = _hcpToggleFullscreen;
  if ($("hcpSearchSameBtn")) {
    $("hcpSearchSameBtn").onclick = () => {
      const t = (hcpState.item && hcpState.item.title) || item.title || "";
      hcCopyTitleToSearch(t);
    };
  }
  modal.onclick = null;
  $("hcpPrevBtn").onclick = _hcpGoPrevMainEp;
  $("hcpNextBtn").onclick = _hcpGoNextMainEp;
  if ($("hcpRotateBtn")) $("hcpRotateBtn").onclick = _hcpToggleRotate;
  if ($("hcpExtPlayerSel")) {
    $("hcpExtPlayerSel").onchange = () => {
      const p = $("hcpExtPlayerSel").value;
      $("hcpExtPlayerSel").value = "";
      if (!p) return;
      const cur = hcpState.item;
      const ep = (hcpState.episodes || [])[hcpState.curEpIdx];
      if (!cur || !ep) return;
      const epIdx = ep.index || (hcpState.curEpIdx + 1);
      const sec = $("hcpVideo") ? Math.floor(Number($("hcpVideo").currentTime || 0)) : 0;
      if (p === "copy") {
        const key = `${cur.provider_id}|${cur.item_id}|${epIdx}`;
        const info = hcpState.prefetch[key];
        const target = (info && info.stream_url) || `/api/engines/happy_capy/ep_stream?provider_id=${encodeURIComponent(cur.provider_id)}&item_id=${encodeURIComponent(cur.item_id)}&ep=${epIdx}`;
        _launchExternalPlayer("copy", target);
        return;
      }
      // 传入整季懒解析 .m3u 播放列表，PotPlayer / VLC 可直接自动连播全季！
      const qs = new URLSearchParams({
        provider_id: cur.provider_id,
        item_id: cur.item_id,
        start_ep: String(epIdx),
        title: cur.title || "playlist",
      });
      const m3uUrl = `/api/engines/happy_capy/playlist.m3u?${qs.toString()}`;
      _launchExternalPlayer(p, m3uUrl, "", sec);
    };
  }
  if ($("hcpExportM3uBtn")) {
    $("hcpExportM3uBtn").onclick = () => {
      const cur = hcpState.item;
      if (!cur) return;
      const ep = (hcpState.episodes || [])[hcpState.curEpIdx];
      const epIdx = ep ? (ep.index || (hcpState.curEpIdx + 1)) : 1;
      const qs = new URLSearchParams({
        provider_id: cur.provider_id,
        item_id: cur.item_id,
        start_ep: String(epIdx),
        title: cur.title || "playlist",
      });
      const a = document.createElement("a");
      a.href = `${HC_API}/playlist.m3u?${qs.toString()}`;
      a.download = `${(cur.title || "playlist").replace(/[\\/:*?"<>|]/g, "_")}.m3u`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      toast(`已导出全季 .m3u（从第 ${epIdx} 集开始，支持连播）`);
    };
  }
  document.onkeydown = (ev) => {
    const modalEl = $("hcPlayerModal");
    if (!modalEl || modalEl.classList.contains("hidden")) return;
    const tag = (document.activeElement && document.activeElement.tagName) || "";
    if (ev.key === "Escape") {
      if ($("hcpMpvMenu") && !$("hcpMpvMenu").classList.contains("hidden")) { _hcpCloseMenu(); return; }
      if ($("hcpInfoPanel") && !$("hcpInfoPanel").classList.contains("hidden")) { $("hcpInfoPanel").classList.add("hidden"); return; }
      _hcpCloseModal();
      return;
    }
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
    const vv = $("hcpVideo");
    const lk = String(ev.key || "").toLowerCase();
    if (ev.code === "Space" || lk === "k") {
      ev.preventDefault();
      if (vv) {
        if (vv.paused) { vv.play().catch(() => {}); _hcpShowHud("继续播放"); }
        else { vv.pause(); _hcpShowHud("已暂停"); }
      }
      _hcpShowOsc();
      return;
    }
    if (ev.key === "ArrowLeft") { ev.preventDefault(); const p = _hcpGetCtrlPrefs(); _hcpSeekBy(ev.shiftKey ? -p.seekShiftStep : -p.seekStep); return; }
    if (ev.key === "ArrowRight") { ev.preventDefault(); const p = _hcpGetCtrlPrefs(); _hcpSeekBy(ev.shiftKey ? p.seekShiftStep : p.seekStep); return; }
    if (ev.key === "<" || ev.key === "PageUp") { ev.preventDefault(); _hcpGoPrevMainEp(); return; }
    if (ev.key === ">" || ev.key === "PageDown") { ev.preventDefault(); _hcpGoNextMainEp(); return; }
    if (ev.key === "ArrowUp" && vv) { ev.preventDefault(); _hcpAdjustVolume(1); return; }
    if (ev.key === "ArrowDown" && vv) { ev.preventDefault(); _hcpAdjustVolume(-1); return; }
    if (lk === "m" && vv) { vv.muted = !vv.muted; _hcpSyncMuteBtn(); _hcpUpdateOsc(); _hcpShowHud(vv.muted ? "已静音" : `音量 ${Math.round(vv.volume * 100)}%`); }
    else if (lk === "f") _hcpToggleFullscreen();
    else if (lk === "p") _hcpTogglePip();
    else if (lk === "l") _hcpToggleDrawer();
    else if (lk === "i") _hcpShowStatsPanel();
    else if (lk === "s") _hcpTakeScreenshot();
    else if (lk === "h" || ev.key === "?") _hcpShowKeysPanel();
    else if (lk === "r" || ev.key === "Backspace") _hcpSetSpeed(1, true);
    else if (ev.key === "[" || lk === "c") {
      const idx = _HCP_SPEEDS.indexOf(_hcpGetSavedSpeed());
      _hcpSetSpeed(_HCP_SPEEDS[Math.max(0, (idx < 0 ? 2 : idx) - 1)], true);
    } else if (ev.key === "]" || lk === "x") {
      const idx = _HCP_SPEEDS.indexOf(_hcpGetSavedSpeed());
      _hcpSetSpeed(_HCP_SPEEDS[Math.min(_HCP_SPEEDS.length - 1, (idx < 0 ? 2 : idx) + 1)], true);
    }
  };
  if ($("hcpRestartBtn")) {
    $("hcpRestartBtn").onclick = () => {
      const v = $("hcpVideo");
      if (v) { v.currentTime = 0; v.play().catch(() => {}); }
      $("hcpRestartBtn").classList.add("hidden");
    };
  }
  $("hcpDlBtn").onclick = () => {
    const cur = hcpState.item;
    if (!cur) return;
    hcEnqueue([cur.raw || cur], false);
  };
  const v = $("hcpVideo");
  if (v) {
    _playerBindPersist(v);
    v.playbackRate = _hcpGetSavedSpeed();
    v.onended = _hcpHandleEnded;
    v.onpause = () => _hcpSaveProgress(true);
    v.onvolumechange = _hcpSyncMuteBtn;
    v.onratechange = () => {
      if ($("hcpSpeedSel") && _HCP_SPEEDS.includes(v.playbackRate)) {
        $("hcpSpeedSel").value = String(v.playbackRate);
      }
    };
    _hcpSyncMuteBtn();
  }
  if ($("hcpAutoNext")) {
    $("hcpAutoNext").checked = _playerReadPrefs().autoNext;
    $("hcpAutoNext").onchange = () => _playerSavePrefs({ autoNext: $("hcpAutoNext").checked }, true);
  }
  if (hcpState.saveTimer) clearInterval(hcpState.saveTimer);
  hcpState.saveTimer = setInterval(() => _hcpSaveProgress(true), 6000);

  _hcpSwitchSeason(0, true, true);

  // 异步探测多季（不阻塞首集秒开）
  try {
    const qs = new URLSearchParams({ provider_id: item.provider_id, title: item.title, item_id: item.item_id });
    const sr = await api(`${HC_API}/seasons?${qs.toString()}`);
    const list = Array.isArray(sr.seasons) ? sr.seasons : [];
    if (list.length > 1) {
      hcpState.seasons = list.map((s, idx) => ({
        provider_id: s.provider_id || item.provider_id,
        provider_title: s.provider_title || item.provider_title,
        item_id: s.item_id,
        title: s.title,
        label: s.season_num ? `第${s.season_num}季` : (s.title || `第${idx + 1}季`),
        raw: s,
      }));
      const matched = hcpState.seasons.findIndex((s) => String(s.item_id) === String(item.item_id));
      hcpState.curSeasonIdx = matched >= 0 ? matched : 0;
      _hcpRenderSeasons();
    }
  } catch {}
}

function hsOpenSeasonsModal(item) {
  hsState.providerId = item.provider_id;
  hsState.providerTitle = item.provider_title || item.provider_id;
  hsState.originTitle = item.title || "";
  if ($("hsTitle")) $("hsTitle").textContent = `全季选择 · ${hsState.originTitle}`;
  if ($("hsSearchKw")) $("hsSearchKw").value = (item.season_info && item.season_info.base_title) || "";
  $("hcSeasonsModal").classList.remove("hidden");
  hsLoadSeasons("");
}

function hsClose() {
  if ($("hcSeasonsModal")) $("hcSeasonsModal").classList.add("hidden");
}

function hsBindEvents() {
  if ($("hsCloseBtn")) $("hsCloseBtn").onclick = hsClose;
  if ($("hcSeasonsModal")) {
    $("hcSeasonsModal").addEventListener("click", (e) => {
      if (e.target === $("hcSeasonsModal")) hsClose();
    });
  }
  if ($("hsResearchBtn")) {
    $("hsResearchBtn").onclick = () => hsLoadSeasons(($("hsSearchKw") ? $("hsSearchKw").value.trim() : ""));
  }
  if ($("hsSelectAllBtn")) {
    $("hsSelectAllBtn").onclick = () => {
      hsState.seasons.forEach((s) => hsState.selected.add(String(s.item_id)));
      _hsRenderList();
    };
  }
  if ($("hsSelectInvBtn")) {
    $("hsSelectInvBtn").onclick = () => {
      const next = new Set();
      hsState.seasons.forEach((s) => {
        const id = String(s.item_id);
        if (!hsState.selected.has(id)) next.add(id);
      });
      hsState.selected = next;
      _hsRenderList();
    };
  }
  if ($("hsSelectUndoneBtn")) {
    $("hsSelectUndoneBtn").onclick = () => {
      hsState.selected.clear();
      hsState.seasons.forEach((s) => {
        if (!s.downloaded && !s.active && !s._alt_dup) hsState.selected.add(String(s.item_id));
      });
      _hsRenderList();
    };
  }
  if ($("hsMergeMode")) {
    $("hsMergeMode").onchange = () => {
      const m = $("hsMergeMode").value;
      const maxMb = $("hsMergeMaxMb") ? Number($("hsMergeMaxMb").value || 1024) : 1024;
      const defVal = m === "episodes" ? 30 : 60;
      _hsApplyMergeUi(m, defVal, maxMb);
      _hsSaveSeriesMergePref();
    };
  }
  if ($("hsMergeMin")) $("hsMergeMin").onchange = _hsSaveSeriesMergePref;
  if ($("hsMergeMaxMb")) $("hsMergeMaxMb").onchange = _hsSaveSeriesMergePref;
  if ($("hsEnqueueBtn")) {
    $("hsEnqueueBtn").onclick = async () => {
      const picked = hsState.seasons.filter((s) => hsState.selected.has(String(s.item_id)));
      if (!picked.length) return;
      const mergeMode = $("hsMergeMode") ? $("hsMergeMode").value : "duration";
      const mergeEnabled = mergeMode !== "none";
      const rawVal = $("hsMergeMin") ? Number($("hsMergeMin").value || 0) : 60;
      const mergeValue = mergeMode === "episodes"
        ? Math.max(1, Math.min(5000, rawVal || 30))
        : Math.max(1, Math.min(360, rawVal || 60));
      const maxFileMb = mergeEnabled && $("hsMergeMaxMb") ? Math.max(0, Number($("hsMergeMaxMb").value || 0)) : 0;
      const maxEpisodes = $("hsMaxEps") ? Math.max(0, Number($("hsMaxEps").value || 0)) : 0;
      const btn = $("hsEnqueueBtn");
      btn.disabled = true;
      try {
        const r = await api(`${HC_API}/tasks/enqueue`, {
          method: "POST",
          body: JSON.stringify({
            items: picked.map((it) => ({
              provider_id: it.provider_id,
              provider_title: it.provider_title,
              item_id: it.item_id,
              title: it.title,
              category_title: it.category_title || state.hc.curCatTitle || "推荐 最新",
              poster_url: it.poster_url || "",
              force: false,
              merge_enabled: mergeEnabled,
              merge_mode: mergeEnabled ? mergeMode : "duration",
              merge_value: mergeValue,
              merge_minutes: mergeMode === "duration" ? mergeValue : 60,
              max_file_mb: maxFileMb,
              max_episodes: maxEpisodes,
            })),
          }),
        });
        const sizeTip = maxFileMb > 0 ? `·限${maxFileMb}MB/卷` : "";
        const modeTxt = !mergeEnabled
          ? ""
          : mergeMode === "season"
          ? `（按季无损打包${sizeTip}）`
          : mergeMode === "episodes"
          ? `（每 ${mergeValue} 集无损打包${sizeTip}）`
          : `（${mergeValue}分钟无损打包${sizeTip}）`;
        const limTxt = maxEpisodes > 0 ? `，每季限 ${maxEpisodes} 集` : "";
        toast(`已入队 ${r.enqueued + r.requeued} 季${modeTxt}${limTxt}，跳过 ${r.skipped} 季`, 5000);
        // 清理相关组件内存缓存，同步卡片队列状态
        const prefix = `${hsState.providerId}::`;
        for (const k of Array.from(_hcMemCache.keys())) {
          if (k.startsWith(prefix)) _hcMemCache.delete(k);
        }
        hsClose();
        if (hcCur() && hcCur().id === hsState.providerId) hcLoadBrowse(false);
        refreshHealth();
      } catch (err) {
        toast(`提交失败：${err.message}`, 4000);
      } finally {
        btn.disabled = false;
      }
    };
  }
}

// ---------- 追更检查结果弹窗（新集更新 + 新季/缺季一键补下与忽略） ----------
const huState = {
  updatedItems: [],
  missingSeasons: [],
  selectedKeys: new Set(),
};

function _huKey(it) { return `${it.provider_id}::${it.item_id}`; }

function _huUpdateBtn() {
  const n = huState.selectedKeys.size;
  if ($("huEnqueueBtn")) {
    $("huEnqueueBtn").textContent = `一键补下所选 (${n})`;
    $("huEnqueueBtn").disabled = n === 0;
  }
}

function _huRenderBody() {
  const box = $("huBody");
  if (!box) return;
  box.innerHTML = "";
  const hasUp = huState.updatedItems.length > 0;
  const hasMs = huState.missingSeasons.length > 0;
  if (!hasUp && !hasMs) {
    box.innerHTML = `<div class="muted" style="padding:18px;text-align:center;">暂无待补下的新集或新季/缺季</div>`;
    _huUpdateBtn();
    return;
  }

  const mkSectionHead = (text) => {
    const h = document.createElement("div");
    h.className = "muted";
    h.style.cssText = "font-weight:600;padding:4px 2px 2px;font-size:12.5px;color:#e2e8f0;";
    h.textContent = text;
    return h;
  };

  if (hasUp) {
    box.appendChild(mkSectionHead(`有新集更新（${huState.updatedItems.length} 部）`));
    for (const it of huState.updatedItems) {
      const k = _huKey(it);
      const checked = huState.selectedKeys.has(k);
      const row = document.createElement("div");
      row.className = "hs-row" + (checked ? " selected" : "");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = checked;
      const toggle = () => {
        if (huState.selectedKeys.has(k)) huState.selectedKeys.delete(k);
        else huState.selectedKeys.add(k);
        cb.checked = huState.selectedKeys.has(k);
        row.classList.toggle("selected", cb.checked);
        _huUpdateBtn();
      };
      cb.onclick = (e) => { e.stopPropagation(); toggle(); };
      row.onclick = toggle;
      const info = document.createElement("div");
      info.className = "hs-info";
      info.innerHTML = `<div class="hs-title">${esc(it.title)}</div>`
        + `<div class="hs-sub"><span class="tag-mini tag-proxy" style="margin:0">${esc(it.provider_title || it.provider_id)}</span>`
        + `<span class="status-tag st-resolving">已下 ${it.downloaded_ep_count} → 最新 ${it.latest_ep_count}</span></div>`;
      row.append(cb, info);
      box.appendChild(row);
    }
  }

  if (hasMs) {
    box.appendChild(mkSectionHead(`发现新季 / 缺季（${huState.missingSeasons.length} 季）`));
    for (const it of huState.missingSeasons) {
      const k = _huKey(it);
      const checked = huState.selectedKeys.has(k);
      const row = document.createElement("div");
      row.className = "hs-row" + (checked ? " selected" : "");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = checked;
      const toggle = () => {
        if (huState.selectedKeys.has(k)) huState.selectedKeys.delete(k);
        else huState.selectedKeys.add(k);
        cb.checked = huState.selectedKeys.has(k);
        row.classList.toggle("selected", cb.checked);
        _huUpdateBtn();
      };
      cb.onclick = (e) => { e.stopPropagation(); toggle(); };
      row.onclick = toggle;

      const info = document.createElement("div");
      info.className = "hs-info";
      const isNew = it.missing_kind === "new_season";
      const tagHtml = isNew
        ? `<span class="status-tag st-completed">新季</span>`
        : `<span class="status-tag st-queued">缺季</span>`;
      const remarkTxt = it.remark || (it.latest_ep_count > 0 ? `全${it.latest_ep_count}集` : "");
      info.innerHTML = `<div class="hs-title">${esc(it.title)}</div>`
        + `<div class="hs-sub"><span class="tag-mini tag-proxy" style="margin:0">${esc(it.provider_title || it.provider_id)}</span>`
        + `${tagHtml}${remarkTxt ? `<span>${esc(remarkTxt)}</span>` : ""}</div>`;

      const igBtn = document.createElement("button");
      igBtn.type = "button";
      igBtn.className = "btn btn-ghost btn-sm";
      igBtn.textContent = "忽略";
      igBtn.title = "不再提醒此季";
      igBtn.onclick = async (e) => {
        e.stopPropagation();
        try {
          await api(`${HC_API}/updates/ignore`, {
            method: "POST",
            body: JSON.stringify({ provider_id: it.provider_id, item_id: it.item_id, ignore: true }),
          });
          huState.selectedKeys.delete(k);
          huState.missingSeasons = huState.missingSeasons.filter((x) => _huKey(x) !== k);
          _huRenderBody();
          toast(`已忽略提醒：${it.title}`, 2500);
        } catch (err) { toast(`忽略失败：${err.message}`, 3500); }
      };
      row.append(cb, info, igBtn);
      box.appendChild(row);
    }
  }
  _huUpdateBtn();
}

function huOpenUpdatesModal(res) {
  huState.updatedItems = Array.isArray(res.updated_items) ? [...res.updated_items] : [];
  huState.missingSeasons = Array.isArray(res.missing_seasons) ? [...res.missing_seasons] : [];
  huState.selectedKeys.clear();
  // 默认勾选所有有新集的剧 + 新季
  for (const it of huState.updatedItems) huState.selectedKeys.add(_huKey(it));
  for (const it of huState.missingSeasons) {
    if (it.missing_kind === "new_season") huState.selectedKeys.add(_huKey(it));
  }
  if ($("huMeta")) {
    $("huMeta").textContent = `新集 ${huState.updatedItems.length} 部 · 新季 ${res.new_season_count || 0} · 缺季 ${res.missing_season_count || 0}`;
  }
  _huRenderBody();
  if ($("hcUpdatesModal")) $("hcUpdatesModal").classList.remove("hidden");
}

function huClose() {
  if ($("hcUpdatesModal")) $("hcUpdatesModal").classList.add("hidden");
}

function huBindEvents() {
  if ($("huCloseBtn")) $("huCloseBtn").onclick = huClose;
  if ($("hcUpdatesModal")) {
    $("hcUpdatesModal").addEventListener("click", (e) => {
      if (e.target === $("hcUpdatesModal")) huClose();
    });
  }
  if ($("huMergeMode")) {
    $("huMergeMode").onchange = () => {
      const m = $("huMergeMode").value;
      const wrap = $("huMergeValWrap");
      const maxWrap = $("huMergeMaxMb");
      const inp = $("huMergeVal");
      const unit = $("huMergeUnit");
      if (maxWrap) maxWrap.classList.toggle("hidden", m === "none");
      if (m === "duration") {
        if (wrap) wrap.classList.remove("hidden");
        if (inp) { inp.value = "60"; inp.max = "360"; }
        if (unit) unit.textContent = "分钟";
      } else if (m === "episodes") {
        if (wrap) wrap.classList.remove("hidden");
        if (inp) { inp.value = "30"; inp.max = "5000"; }
        if (unit) unit.textContent = "集";
      } else {
        if (wrap) wrap.classList.add("hidden");
      }
    };
  }
  if ($("huEnqueueBtn")) {
    $("huEnqueueBtn").onclick = async () => {
      const mergeMode = $("huMergeMode") ? $("huMergeMode").value : "duration";
      const mergeEnabled = mergeMode !== "none";
      const rawVal = $("huMergeVal") ? Number($("huMergeVal").value || 0) : 60;
      const mergeValue = mergeMode === "episodes"
        ? Math.max(1, Math.min(5000, rawVal || 30))
        : Math.max(1, Math.min(360, rawVal || 60));
      const maxFileMb = mergeEnabled && $("huMergeMaxMb") ? Math.max(0, Number($("huMergeMaxMb").value || 0)) : 0;

      const items = [];
      for (const it of huState.updatedItems) {
        if (huState.selectedKeys.has(_huKey(it))) {
          items.push({
            provider_id: it.provider_id,
            provider_title: it.provider_title || it.provider_id,
            item_id: it.item_id,
            title: it.title,
            category_title: it.category_title || "推荐 最新",
            poster_url: it.poster_url || "",
            force: true,
            merge_enabled: mergeEnabled,
            merge_mode: mergeEnabled ? mergeMode : "duration",
            merge_value: mergeValue,
            merge_minutes: mergeMode === "duration" ? mergeValue : 60,
            max_file_mb: maxFileMb,
          });
        }
      }
      for (const it of huState.missingSeasons) {
        if (huState.selectedKeys.has(_huKey(it))) {
          items.push({
            provider_id: it.provider_id,
            provider_title: it.provider_title || it.provider_id,
            item_id: it.item_id,
            title: it.title,
            category_title: it.category_title || "推荐 最新",
            poster_url: it.poster_url || "",
            force: false,
            merge_enabled: mergeEnabled,
            merge_mode: mergeEnabled ? mergeMode : "duration",
            merge_value: mergeValue,
            merge_minutes: mergeMode === "duration" ? mergeValue : 60,
            max_file_mb: maxFileMb,
          });
        }
      }
      if (!items.length) return;
      try {
        const r = await api(`${HC_API}/tasks/enqueue`, {
          method: "POST",
          body: JSON.stringify({ items }),
        });
        toast(`已入队 ${r.enqueued + r.requeued} 项，跳过 ${r.skipped} 项`, 4500);
        _hcMemCache.clear();
        huClose();
        if (hcCur()) hcLoadBrowse(false);
        refreshHealth();
      } catch (err) {
        toast(`入队失败：${err.message}`, 4000);
      }
    };
  }
}

// ---------- 整类 / 多类 / 整组件批量扫描与下载弹窗 ----------
let _hbPollTimer = null;

function _hbRenderCatPicker(p) {
  const wrap = $("hbCatPicker");
  if (!wrap || !p) return;
  wrap.innerHTML = "";
  const cats = (p.categories && p.categories.length) ? p.categories : [{ id: "__home__", title: "首页" }];
  cats.forEach((c) => {
    const lbl = document.createElement("label");
    lbl.className = "check-label";
    lbl.style.fontSize = "12px";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.value = String(c.id);
    cb.checked = String(c.id) === String(state.hc.curCatId);
    lbl.append(cb, document.createTextNode(c.title || c.id));
    wrap.appendChild(lbl);
  });
}

function hbOpenBatchModal() {
  const p = hcCur();
  if (!p) { toast("请先选择一个组件", 3000); return; }
  if ($("hbProviderMeta")) $("hbProviderMeta").textContent = `${p.title}（当前：${state.hc.curCatTitle || "首页"}）`;
  _hbRenderCatPicker(p);
  if ($("hbScopeSel")) {
    $("hbScopeSel").value = "current";
    if ($("hbCatPickerWrap")) $("hbCatPickerWrap").classList.add("hidden");
  }
  if ($("hbProgText")) $("hbProgText").textContent = "点击「1. 扫描预览」查看预计待下载数量（自动跨分类去重）";
  if ($("hbProgFill")) $("hbProgFill").style.width = "0%";
  if ($("hbSampleList")) $("hbSampleList").innerHTML = "";
  if ($("hbSaveSubBtn")) {
    $("hbSaveSubBtn").onclick = async () => {
      const p = hcCur();
      if (!p) return;
      const mergeMode = $("hbMergeMode") ? $("hbMergeMode").value : "duration";
      const rawVal = $("hbMergeVal") ? Number($("hbMergeVal").value || 0) : 60;
      const mergeValue = mergeMode === "episodes"
        ? Math.max(1, Math.min(5000, rawVal || 30))
        : Math.max(1, Math.min(360, rawVal || 60));
      const payload = {
        provider_id: p.id,
        provider_title: p.title,
        category_id: state.hc.curCatId || "__home__",
        category_title: state.hc.curCatTitle || "首页",
        interval_hours: 24,
        max_pages: $("hbMaxPages") ? Math.max(1, Math.min(30, Number($("hbMaxPages").value || 3))) : 3,
        min_rating: $("hbMinRating") ? Math.max(0, Number($("hbMinRating").value || 0)) : 0,
        min_episodes: $("hbMinEps") ? Math.max(0, Number($("hbMinEps").value || 0)) : 0,
        merge_mode: mergeMode,
        merge_value: mergeValue,
        max_file_mb: mergeMode !== "none" && $("hbMergeMaxMb") ? Math.max(0, Number($("hbMergeMaxMb").value || 0)) : 0,
        enabled: true,
      };
      try {
        await api(`${HC_API}/batch/subs`, { method: "POST", body: JSON.stringify(payload) });
        toast(`已添加定时订阅：${p.title} / ${payload.category_title}（每 24 小时自动扫描）`, 4500);
        hbLoadSubs();
      } catch (err) { toast(`保存订阅失败：${err.message}`, 4000); }
    };
  }
  if ($("hbEnqueueBtn")) {
    $("hbEnqueueBtn").textContent = "2. 确认加入队列 (0)";
    $("hbEnqueueBtn").disabled = true;
  }
  $("hcBatchModal").classList.remove("hidden");
  hbLoadSubs();
}

async function hbLoadSubs() {
  const box = $("hbSubsList");
  if (!box) return;
  try {
    const d = await api(`${HC_API}/batch/subs`);
    const subs = d.subs || [];
    if (!subs.length) {
      box.innerHTML = `<div class="muted" style="padding:8px;text-align:center;">暂无定时订阅</div>`;
      return;
    }
    box.innerHTML = "";
    subs.forEach((s) => {
      const row = document.createElement("div");
      row.className = "hs-row";
      row.style.cursor = "default";
      const filt = [];
      if (s.min_rating > 0) filt.push(`≥${s.min_rating}分`);
      if (s.min_episodes > 0) filt.push(`≥${s.min_episodes}集`);
      const filtTxt = filt.length ? ` · ${filt.join(" ")}` : "";
      row.innerHTML = `<div class="hs-info"><div class="hs-title">${esc(s.provider_title)} / ${esc(s.category_title)}</div>`
        + `<div class="hs-sub">每 ${s.interval_hours}h · 前 ${s.max_pages} 页${filtTxt} · 上次入队 ${s.last_enqueued || 0}</div></div>`;
      const runBtn = document.createElement("button");
      runBtn.className = "btn btn-secondary btn-sm";
      runBtn.textContent = "立即跑";
      runBtn.onclick = async () => {
        runBtn.disabled = true;
        try {
          const r = await api(`${HC_API}/batch/subs/${encodeURIComponent(s.id)}/run`, { method: "POST" });
          if (r.ok) toast(`订阅执行完成：新增入队 ${r.enqueued} 部`, 4000);
          else toast(`订阅跳过：${r.error}`, 4500);
          hbLoadSubs(); refreshHealth();
        } catch (err) { toast(`执行失败：${err.message}`, 4000); }
        finally { runBtn.disabled = false; }
      };
      const delBtn = document.createElement("button");
      delBtn.className = "btn btn-ghost btn-sm";
      delBtn.textContent = "删除";
      delBtn.onclick = async () => {
        if (!confirm(`确定删除订阅「${s.provider_title} / ${s.category_title}」？`)) return;
        await api(`${HC_API}/batch/subs/${encodeURIComponent(s.id)}`, { method: "DELETE" });
        hbLoadSubs();
      };
      row.append(runBtn, delBtn);
      box.appendChild(row);
    });
  } catch (err) {
    box.innerHTML = `<div class="task-err" style="padding:6px;">加载失败：${esc(err.message)}</div>`;
  }
}

function hbClose() {
  if (_hbPollTimer) { clearInterval(_hbPollTimer); _hbPollTimer = null; }
  if ($("hcBatchModal")) $("hcBatchModal").classList.add("hidden");
}

function _hbApplyStatus(st) {
  if (!st) return;
  const pct = st.total_cats > 0 ? Math.round((st.done_cats / st.total_cats) * 100) : 0;
  if ($("hbProgFill")) $("hbProgFill").style.width = `${st.running ? Math.max(pct, 5) : 100}%`;
  const parts = [
    st.running ? `正在扫描 ${st.done_cats}/${st.total_cats} 类` : `扫描完成 ${st.done_cats}/${st.total_cats} 类`,
    `扫到 ${st.raw_seen || 0}`,
    `重复 ${st.dup_count || 0}`,
    ...(st.filtered_count ? [`过滤 ${st.filtered_count}`] : []),
    `已下 ${st.downloaded_count || 0}`,
    `队列中 ${st.active_count || 0}`,
    `待下 ${st.ready_count || 0}`,
  ];
  if (st.current) parts.push(`当前：${st.current}`);
  if (st.error) parts.push(`提示：${st.error}`);
  if ($("hbProgText")) $("hbProgText").textContent = parts.join(" · ");

  const enqBtn = $("hbEnqueueBtn");
  if (enqBtn) {
    enqBtn.textContent = `2. 确认加入队列 (${st.ready_count || 0})`;
    enqBtn.disabled = Boolean(st.running) || !(st.ready_count > 0);
  }
  if ($("hbScanBtn")) {
    $("hbScanBtn").disabled = Boolean(st.running);
    $("hbScanBtn").textContent = st.running ? "扫描中..." : "1. 扫描预览";
  }

  if (Array.isArray(st.sample) && $("hbSampleList")) {
    const box = $("hbSampleList");
    if (!st.sample.length) {
      box.innerHTML = st.running ? "" : `<div class="muted" style="padding:12px;text-align:center;">没有需要新下载的剧集</div>`;
    } else {
      box.innerHTML = "";
      st.sample.forEach((it) => {
        const row = document.createElement("div");
        row.className = "hs-row";
        row.style.cursor = "default";
        row.innerHTML = `<div class="hs-info"><div class="hs-title">${esc(it.title)}</div>`
          + `<div class="hs-sub"><span>${esc(it.category_title)}</span>${it.remark ? `<span>${esc(it.remark)}</span>` : ""}</div></div>`;
        box.appendChild(row);
      });
      if ((st.ready_count || 0) > st.sample.length) {
        const more = document.createElement("div");
        more.className = "muted";
        more.style.cssText = "text-align:center;padding:6px;";
        more.textContent = `仅预览前 ${st.sample.length} 部，共 ${st.ready_count} 部待加入队列`;
        box.appendChild(more);
      }
    }
  }
}

function hbBindEvents() {
  if ($("hbCloseBtn")) $("hbCloseBtn").onclick = hbClose;
  if ($("hcBatchModal")) {
    $("hcBatchModal").addEventListener("click", (e) => {
      if (e.target === $("hcBatchModal")) hbClose();
    });
  }
  if ($("hbScopeSel")) {
    $("hbScopeSel").onchange = () => {
      const isSel = $("hbScopeSel").value === "selected";
      if ($("hbCatPickerWrap")) $("hbCatPickerWrap").classList.toggle("hidden", !isSel);
    };
  }
  if ($("hbMergeMode")) {
    $("hbMergeMode").onchange = () => {
      const m = $("hbMergeMode").value;
      const wrap = $("hbMergeValWrap");
      const maxWrap = $("hbMergeMaxMb");
      const inp = $("hbMergeVal");
      const unit = $("hbMergeUnit");
      if (maxWrap) maxWrap.classList.toggle("hidden", m === "none");
      if (m === "duration") {
        if (wrap) wrap.classList.remove("hidden");
        if (inp) { inp.value = "60"; inp.max = "360"; }
        if (unit) unit.textContent = "分钟";
      } else if (m === "episodes") {
        if (wrap) wrap.classList.remove("hidden");
        if (inp) { inp.value = "30"; inp.max = "5000"; }
        if (unit) unit.textContent = "集";
      } else {
        if (wrap) wrap.classList.add("hidden");
      }
    };
  }
  if ($("hbScanBtn")) {
    $("hbScanBtn").onclick = async () => {
      const p = hcCur();
      if (!p) return;
      const scope = $("hbScopeSel") ? $("hbScopeSel").value : "current";
      let catIds = [];
      if (scope === "current") catIds = [state.hc.curCatId || "__home__"];
      else if (scope === "selected") {
        catIds = Array.from(document.querySelectorAll("#hbCatPicker input[type=checkbox]:checked")).map((cb) => cb.value);
        if (!catIds.length) { toast("请至少勾选一个分类", 3000); return; }
      }
      const maxPages = $("hbMaxPages") ? Math.max(1, Math.min(100, Number($("hbMaxPages").value || 10))) : 10;
      const maxItems = $("hbMaxItems") ? Math.max(0, Number($("hbMaxItems").value || 0)) : 0;
      const skipDone = $("hbSkipDone") ? Boolean($("hbSkipDone").checked) : true;
      const minRating = $("hbMinRating") ? Math.max(0, Number($("hbMinRating").value || 0)) : 0;
      const minEps = $("hbMinEps") ? Math.max(0, Number($("hbMinEps").value || 0)) : 0;
      try {
        const r = await api(`${HC_API}/batch/scan`, {
          method: "POST",
          body: JSON.stringify({
            provider_id: p.id,
            scope,
            category_ids: catIds,
            max_pages_per_cat: maxPages,
            max_items: maxItems,
            skip_downloaded: skipDone,
            min_rating: minRating,
            min_episodes: minEps,
          }),
        });
        _hbApplyStatus(r.status);
        if (_hbPollTimer) clearInterval(_hbPollTimer);
        _hbPollTimer = setInterval(async () => {
          try {
            const st = await api(`${HC_API}/batch/status?sample=true`);
            _hbApplyStatus(st);
            if (!st.running) {
              clearInterval(_hbPollTimer);
              _hbPollTimer = null;
            }
          } catch {
            clearInterval(_hbPollTimer);
            _hbPollTimer = null;
          }
        }, 1200);
      } catch (err) {
        toast(`启动扫描失败：${err.message}`, 4000);
      }
    };
  }
  if ($("hbSaveSubBtn")) {
    $("hbSaveSubBtn").onclick = async () => {
      const p = hcCur();
      if (!p) return;
      const mergeMode = $("hbMergeMode") ? $("hbMergeMode").value : "duration";
      const rawVal = $("hbMergeVal") ? Number($("hbMergeVal").value || 0) : 60;
      const mergeValue = mergeMode === "episodes"
        ? Math.max(1, Math.min(5000, rawVal || 30))
        : Math.max(1, Math.min(360, rawVal || 60));
      const payload = {
        provider_id: p.id,
        provider_title: p.title,
        category_id: state.hc.curCatId || "__home__",
        category_title: state.hc.curCatTitle || "首页",
        interval_hours: 24,
        max_pages: $("hbMaxPages") ? Math.max(1, Math.min(30, Number($("hbMaxPages").value || 3))) : 3,
        min_rating: $("hbMinRating") ? Math.max(0, Number($("hbMinRating").value || 0)) : 0,
        min_episodes: $("hbMinEps") ? Math.max(0, Number($("hbMinEps").value || 0)) : 0,
        merge_mode: mergeMode,
        merge_value: mergeValue,
        max_file_mb: mergeMode !== "none" && $("hbMergeMaxMb") ? Math.max(0, Number($("hbMergeMaxMb").value || 0)) : 0,
        enabled: true,
      };
      try {
        await api(`${HC_API}/batch/subs`, { method: "POST", body: JSON.stringify(payload) });
        toast(`已添加定时订阅：${p.title} / ${payload.category_title}（每 24 小时自动扫描）`, 4500);
        hbLoadSubs();
      } catch (err) { toast(`保存订阅失败：${err.message}`, 4000); }
    };
  }
  if ($("hbEnqueueBtn")) {
    $("hbEnqueueBtn").onclick = async () => {
      const mergeMode = $("hbMergeMode") ? $("hbMergeMode").value : "duration";
      const mergeEnabled = mergeMode !== "none";
      const rawVal = $("hbMergeVal") ? Number($("hbMergeVal").value || 0) : 60;
      const mergeValue = mergeMode === "episodes"
        ? Math.max(1, Math.min(5000, rawVal || 30))
        : Math.max(1, Math.min(360, rawVal || 60));
      const maxFileMb = mergeEnabled && $("hbMergeMaxMb") ? Math.max(0, Number($("hbMergeMaxMb").value || 0)) : 0;
      $("hbEnqueueBtn").disabled = true;
      try {
        const r = await api(`${HC_API}/batch/enqueue`, {
          method: "POST",
          body: JSON.stringify({
            merge_enabled: mergeEnabled,
            merge_mode: mergeEnabled ? mergeMode : "duration",
            merge_value: mergeValue,
            max_file_mb: maxFileMb,
            max_episodes: 0,
            skip_cross_downloaded: Boolean($("hbSkipCross") && $("hbSkipCross").checked),
          }),
        });
        const crossTip = r.skipped_cross ? `，跨源跳过 ${r.skipped_cross} 部` : "";
        toast(`批量入队完成：新增 ${r.enqueued + r.requeued} 部，跳过 ${r.skipped} 部${crossTip}（低并发顺序下载中）`, 5000);
        _hcMemCache.clear();
        hbClose();
        refreshHealth();
      } catch (err) {
        toast(`批量入队失败：${err.message}`, 4000);
      }
    };
  }
}

function _applyViewMode(mode) {
  const m = mode === "mobile" || mode === "desktop" ? mode : "auto";
  try { localStorage.setItem("md_view_mode_v1", m); } catch {}
  const isSmall = window.matchMedia && (
    window.matchMedia("(max-width: 768px)").matches ||
    (window.matchMedia("(pointer: coarse)").matches && window.matchMedia("(max-width: 960px)").matches)
  );
  const useMobile = m === "mobile" || (m === "auto" && isSmall);
  const root = document.documentElement;
  root.classList.toggle("is-mobile", useMobile);
  root.dataset.viewMode = m;
  const vb = document.getElementById("viewModeBtn");
  if (vb) {
    vb.textContent = m === "mobile" ? "视图:手机" : (m === "desktop" ? "视图:桌面" : "视图:自动");
  }
}

function _initMobileEnhancements() {
  // 1. 顶部栏视图模式切换按钮（自动 / 手机 / 桌面，默认仅移动端或手动切换时显眼）
  const topbar = document.querySelector(".topbar");
  const diskPill = document.getElementById("diskInfo");
  if (topbar && !document.getElementById("viewModeBtn")) {
    const vb = document.createElement("button");
    vb.id = "viewModeBtn";
    vb.type = "button";
    vb.className = "view-mode-btn";
    vb.title = "切换视图模式（自动 / 手机版 / 桌面版）";
    const curMode = document.documentElement.dataset.viewMode || "auto";
    vb.textContent = curMode === "mobile" ? "视图:手机" : (curMode === "desktop" ? "视图:桌面" : "视图:自动");
    vb.addEventListener("click", () => {
      const cur = document.documentElement.dataset.viewMode || "auto";
      const next = cur === "auto" ? "mobile" : (cur === "mobile" ? "desktop" : "auto");
      _applyViewMode(next);
    });
    if (diskPill && diskPill.parentElement === topbar) {
      topbar.insertBefore(vb, diskPill);
    } else {
      topbar.appendChild(vb);
    }
  }

  // 2. 桌面端若未开启 is-mobile，不注入干扰样式（btn 通过 CSS 仅在 html.is-mobile 下紧凑显示）
  const sb = document.querySelector("#tab-hc .sidebar");
  if (sb && !document.getElementById("hcMobileSidebarBtn")) {
    const tBtn = document.createElement("button");
    tBtn.id = "hcMobileSidebarBtn";
    tBtn.type = "button";
    tBtn.className = "hc-mobile-sidebar-toggle";
    tBtn.innerHTML = `<span id="hcMobileSbTitle">切换组件</span><span class="toggle-sub" id="hcMobileSbState">展开 ▾</span>`;
    sb.classList.add("mobile-collapsed");

    const syncLabel = () => {
      const curT = (document.getElementById("hcCurTitle") && document.getElementById("hcCurTitle").textContent || "").trim();
      const titleEl = document.getElementById("hcMobileSbTitle");
      const stEl = document.getElementById("hcMobileSbState");
      if (titleEl) titleEl.textContent = curT ? `组件：${curT}` : "选择 / 切换组件";
      if (stEl) stEl.textContent = sb.classList.contains("mobile-collapsed") ? "展开 ▾" : "收起 ▴";
    };

    tBtn.addEventListener("click", () => {
      sb.classList.toggle("mobile-collapsed");
      syncLabel();
    });
    sb.insertBefore(tBtn, sb.firstChild);

    // 选中具体组件后自动收起抽屉，立即露出视频列表
    const plist = document.getElementById("hcProviderList");
    if (plist) {
      plist.addEventListener("click", (ev) => {
        if (!document.documentElement.classList.contains("is-mobile")) return;
        const item = ev.target && ev.target.closest ? ev.target.closest(".provider-item") : null;
        if (!item) return;
        if (ev.target.closest(".p-pin-btn") || ev.target.closest("input[type='checkbox']")) return;
        setTimeout(() => {
          sb.classList.add("mobile-collapsed");
          syncLabel();
        }, 120);
      });
    }

    const curTitleEl = document.getElementById("hcCurTitle");
    if (curTitleEl && window.MutationObserver) {
      new MutationObserver(syncLabel).observe(curTitleEl, { childList: true, characterData: true, subtree: true });
    }
    syncLabel();
  }

  // 3. 监听屏幕旋转与窗口缩放（仅在 auto 模式下自动跟随）
  const mq = window.matchMedia ? window.matchMedia("(max-width: 768px)") : null;
  const onResize = () => {
    const mode = document.documentElement.dataset.viewMode || "auto";
    if (mode === "auto") _applyViewMode("auto");
  };
  if (mq && mq.addEventListener) mq.addEventListener("change", onResize);
  window.addEventListener("orientationchange", onResize);
}

_initMobileEnhancements();
init();
