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
  if (tabName === "hc" && state.hc.curPid && !$("hcGrid").children.length) hcLoadBrowse();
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

function hcLoadSavedOrder() {
  try {
    const raw = localStorage.getItem(HC_ORDER_KEY);
    const arr = raw ? JSON.parse(raw) : [];
    return Array.isArray(arr) ? arr.map(String) : [];
  } catch { return []; }
}

function hcSaveProviderOrder(orderIds) {
  try { localStorage.setItem(HC_ORDER_KEY, JSON.stringify(orderIds)); } catch {}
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
  const [moved] = arr.splice(fromIdx, 1);
  arr.splice(toIdx, 0, moved);
  state.hc.providers = arr;
  hcSaveProviderOrder(arr.map((x) => x.id));
  hcRenderProviders();
}

function hcPinProviderTop(pid) {
  const arr = hcApplySavedOrder(state.hc.providers);
  const idx = arr.findIndex((x) => x.id === pid);
  if (idx <= 0) return;
  const [moved] = arr.splice(idx, 1);
  arr.unshift(moved);
  state.hc.providers = arr;
  hcSaveProviderOrder(arr.map((x) => x.id));
  hcRenderProviders();
  toast(`已置顶：${moved.title}`);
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
    const info = document.createElement("div");
    info.className = "p-info";
    info.title = st === "ok" ? `正常(${p.health_count})` : st === "error" ? `异常: ${p.health_error}` : st === "empty" ? "空列表" : "未检测";
    info.innerHTML = `<div class="p-title"><span class="status-dot dot-${st}"></span>${esc(p.title)}${p.is_live ? '<span class="tag-mini tag-live">直播</span>' : ""}${p.use_proxy ? '<span class="tag-mini tag-proxy">代理</span>' : ""}</div>
      <div class="p-sub">${esc(p.id)} · ${p.categories.length} 类</div>`;

    const pinBtn = document.createElement("button");
    pinBtn.type = "button";
    pinBtn.className = "p-pin-btn";
    pinBtn.title = "置顶此组件";
    pinBtn.textContent = "▲";
    pinBtn.onclick = (e) => {
      e.stopPropagation();
      hcPinProviderTop(p.id);
    };

    row.onclick = () => hcSelectProvider(p.id);
    row.append(grip, cb, info, pinBtn);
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

function hcSelectProvider(pid) {
  state.hc.curPid = pid;
  state.hc.curCatId = "__home__";
  state.hc.curCatTitle = "推荐/最新";
  state.hc.page = 1;
  $("hcExitSearchBtn").classList.add("hidden");
  $("hcSearchProg").classList.add("hidden");
  $("hcRangeControls").classList.remove("hidden");
  $("hcPager").classList.remove("hidden");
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
      state.hc.page = 1;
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

async function hcLoadBrowse(forceRefresh = false) {
  if (!state.hc.curPid) return;
  $("hcGrid").innerHTML = `<div class="muted">加载中...</div>`;
  state.hc.selected.clear();
  $("hcSelectAll").checked = false;
  $("hcEnqueueSel").textContent = "下载已选 (0)";
  try {
    const qs = new URLSearchParams({
      provider_id: state.hc.curPid,
      category_id: state.hc.curCatId,
      category_title: state.hc.curCatTitle,
      page: String(state.hc.page),
      refresh: forceRefresh ? "true" : "false",
    });
    const d = await api(`${HC_API}/browse?${qs}`);
    state.hc.items = d.items || [];
    state.hc.page = d.page || 1;
    state.hc.pageCount = Math.max(1, d.page_count || 1);
    hcRenderItems();
    $("hcPageInfo").textContent = `第 ${state.hc.page} / ${state.hc.pageCount} 页（${state.hc.items.length} 条）`;
    $("hcPrevPage").disabled = state.hc.page <= 1;
    $("hcNextPage").disabled = state.hc.page >= state.hc.pageCount;
    if (init._done) saveUiState();
  } catch (e) {
    $("hcGrid").innerHTML = `<div class="task-err">加载失败：${esc(e.message)}</div>`;
  }
}

function hcRenderItems() {
  const g = $("hcGrid");
  if (!state.hc.items.length) { g.innerHTML = `<div class="muted">暂无数据</div>`; return; }
  g.innerHTML = "";
  for (const it of state.hc.items) {
    const k = hcKey(it);
    const card = document.createElement("div");
    card.className = "item-card" + (state.hc.selected.has(k) ? " selected" : "");
    const wrap = document.createElement("div");
    wrap.className = "cover-wrap";
    if (it.poster_url) {
      const img = document.createElement("img");
      img.loading = "lazy"; img.src = it.poster_url; img.onerror = () => (img.style.display = "none");
      wrap.appendChild(img);
    }
    const cb = document.createElement("input");
    cb.type = "checkbox"; cb.className = "item-check"; cb.checked = state.hc.selected.has(k);
    cb.onchange = () => {
      if (cb.checked) state.hc.selected.add(k); else state.hc.selected.delete(k);
      card.classList.toggle("selected", cb.checked);
      $("hcEnqueueSel").textContent = `下载已选 (${state.hc.selected.size})`;
    };
    wrap.appendChild(cb);
    if (it.has_update) {
      wrap.insertAdjacentHTML("beforeend", `<span class="pill pill-update" title="已下 ${it.downloaded_ep_count} 集，最新 ${it.latest_ep_count} 集">有更新 (${it.downloaded_ep_count}→${it.latest_ep_count})</span>`);
    } else if (it.downloaded) {
      wrap.insertAdjacentHTML("beforeend", `<span class="pill pill-done">已下载</span>`);
    } else if (it.active) {
      wrap.insertAdjacentHTML("beforeend", `<span class="pill pill-active">队列中</span>`);
    }
    if (it.remark) wrap.insertAdjacentHTML("beforeend", `<span class="pill-remark" title="${esc(it.remark)}">${esc(it.remark)}</span>`);
    const body = document.createElement("div");
    body.className = "item-body";
    body.innerHTML = `<div class="item-title" title="${esc(it.title)}">${esc(it.title)}</div>`;
    const meta = document.createElement("div");
    meta.className = "item-meta";
    meta.innerHTML = `<span class="item-src">${esc(it.provider_title)}</span>`;
    const btn = document.createElement("button");
    btn.className = "btn btn-sm " + (it.has_update ? "btn-warn" : "btn-secondary");
    const fromSearch = String(it.category_title || "").startsWith("搜索:");
    btn.textContent = it.has_update
      ? "补下新集"
      : it.downloaded
      ? (fromSearch ? "已下(链入搜索)" : "已下载")
      : "下载";
    btn.onclick = () => {
      if (it.has_update) {
        hcEnqueue([it], true);
      } else if (it.downloaded && fromSearch) {
        // 搜索模式下点击已下载项：严禁重复下载，自动跳过并补建硬链接至“搜索”文件夹
        hcEnqueue([it], false);
      } else if (it.downloaded) {
        if (confirm("该资源已下载过，确定要强制重新下载吗？")) hcEnqueue([it], true);
      } else {
        hcEnqueue([it], false);
      }
    };
    meta.appendChild(btn);
    body.appendChild(meta);
    card.append(wrap, body);
    g.appendChild(card);
  }
}

async function hcEnqueue(items, force = false) {
  if (!items.length) return toast("请先勾选资源");
  try {
    const r = await api(`${HC_API}/tasks/enqueue`, {
      method: "POST",
      body: JSON.stringify({ items: items.map((it) => ({ provider_id: it.provider_id, provider_title: it.provider_title, item_id: it.item_id, title: it.title, category_title: it.category_title || state.hc.curCatTitle, poster_url: it.poster_url || "", force })) }),
    });
    const extra = r.linked ? `，已硬链接至「搜索」目录 ${r.linked} 条` : "";
    toast(`已入队 ${r.enqueued + r.requeued} 条，跳过已下载/重复 ${r.skipped} 条${extra}`, 4000);
    refreshHealth();
  } catch (e) { toast(`入队失败: ${e.message}`, 4000); }
}

async function hcSearch() {
  const kw = $("hcSearchKw").value.trim();
  if (!kw) return toast("请输入搜索关键词");
  const scope = $("hcSearchScope").value;
  let pids = [];
  if (scope === "single") { if (!state.hc.curPid) return toast("请先选择组件"); pids = [state.hc.curPid]; }
  else if (scope === "multi") { pids = Array.from(state.hc.multi); if (!pids.length) return toast("请先勾选组件"); }
  if (state.hc.abort) state.hc.abort.abort();
  state.hc.abort = new AbortController();
  state.hc.items = []; state.hc.selected.clear();
  $("hcGrid").innerHTML = "";
  $("hcExitSearchBtn").classList.remove("hidden");
  $("hcRangeControls").classList.add("hidden");
  $("hcPager").classList.add("hidden");
  $("hcSearchProg").classList.remove("hidden");
  $("hcSearchProgFill").style.width = "0%";
  try {
    const resp = await fetch(`${HC_API}/search/stream`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ keyword: kw, scope, provider_ids: pids, page: 1 }),
      signal: state.hc.abort.signal,
    });
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "", found = 0, errs = 0;
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split("\n"); buf = lines.pop() || "";
      for (const l of lines) {
        if (!l.trim()) continue;
        const m = JSON.parse(l);
        if (m.type === "start") $("hcSearchProgText").textContent = `并发搜索 ${m.total} 个组件...`;
        else if (m.type === "result") {
          if (m.error) errs += 1;
          if (m.items && m.items.length) { state.hc.items.push(...m.items); found += m.items.length; hcRenderItems(); }
          $("hcSearchProgFill").style.width = `${Math.round((m.done / Math.max(1, m.total)) * 100)}%`;
          $("hcSearchProgText").textContent = `进度 ${m.done}/${m.total} · 命中 ${found} 条` + (errs ? ` · 超时/异常 ${errs}` : "");
        } else if (m.type === "done") {
          $("hcSearchProgText").textContent = `搜索完成（${m.total} 个组件），共命中 ${found} 条`;
          if (!found) $("hcGrid").innerHTML = `<div class="muted">未找到相关影片</div>`;
        }
      }
    }
  } catch (e) { if (e.name !== "AbortError") $("hcSearchProgText").textContent = `搜索失败: ${e.message}`; }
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
    box.insertAdjacentHTML("beforeend", `
      <div class="task-card">
        <div class="row-between"><div><span class="tag-mini tag-proxy" style="margin:0 6px 0 0">${esc(t.engine_title)}</span><strong>${esc(t.title)}</strong></div><div style="white-space:nowrap;">${timeTag}<span class="status-tag st-${t.status}">${ST_LABEL[t.status] || t.status} ${pct.toFixed(1)}%</span></div></div>
        <div class="task-bar"><div class="task-bar-fill ${t.status === "completed" ? "done" : t.status === "failed" ? "fail" : ""}" style="width:${pct}%"></div></div>
        <div class="row-between muted"><span>${esc(t.speed || "")}</span><span>${esc(t.file_path || "")}</span></div>
        ${t.error_msg ? `<div class="task-err">${esc(t.error_msg)}</div>` : ""}
      </div>`);
  }
}

// ---------- Settings & Health ----------
async function refreshHealth() {
  try {
    const h = await api("/api/health");
    $("diskInfo").textContent = `Movie3 剩余: ${h.free_gb} GB`;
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
  $("setHcFolder").value = s.hc_folder_template;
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

async function podLoadState() {
  try {
    const [s, lg] = await Promise.all([api(`${POD_API}/state`), api(`${POD_API}/logs`)]);
    $("podTargetDir").textContent = s.storage.target_dir || "--";
    $("podStorage").textContent = `${s.storage.file_count} 个文件 / ${s.storage.size_text}`;
    renderSubsAndQueue(POD_API, "podSubsList", "podQueueView", "podLogs", "podSubCount", "podLastSync", "podNextSync", "podCancel", s, lg.logs);
  } catch (e) { console.error(e); }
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
  if ($("hcCheckUpdatesBtn")) {
    $("hcCheckUpdatesBtn").onclick = async () => {
      const p = hcCur();
      const btn = $("hcCheckUpdatesBtn");
      btn.disabled = true; btn.textContent = "检查中...";
      try {
        const r = await api(`${HC_API}/updates/check`, {
          method: "POST",
          body: JSON.stringify({ provider_id: p ? p.id : "" }),
        });
        toast(`已检查 ${r.checked} 部已下载剧集，发现 ${r.updated_count} 部有新集`, 4500);
        if (p) await hcLoadBrowse(false);
      } catch (err) {
        toast(`检查追更失败: ${err.message}`, 4000);
      } finally {
        btn.disabled = false; btn.textContent = "检查追更";
      }
    };
  }
  if ($("hcForceRefreshBtn")) {
    $("hcForceRefreshBtn").onclick = () => hcLoadBrowse(true);
  }
  if ($("hcCacheMaxCats")) {
    api(`${HC_API}/cache/config`).then((cfg) => {
      if (cfg && cfg.max_cats_per_provider) $("hcCacheMaxCats").value = cfg.max_cats_per_provider;
    }).catch(() => {});
    $("hcCacheMaxCats").onchange = async (e) => {
      const val = Math.max(1, Math.min(50, Number(e.target.value || 10)));
      e.target.value = val;
      try {
        const cfg = await api(`${HC_API}/cache/config`, {
          method: "POST",
          body: JSON.stringify({ max_cats_per_provider: val }),
        });
        toast(`已保存：每组件最多缓存 ${cfg.max_cats_per_provider} 类（当前占用 ${cfg.disk_size_kb} KB）`);
      } catch (err) { toast(err.message, 4000); }
    };
  }
  $("hcSearchBtn").onclick = hcSearch;
  $("hcSearchKw").onkeydown = (e) => { if (e.key === "Enter") hcSearch(); };
  $("hcExitSearchBtn").onclick = () => {
    if (state.hc.abort) state.hc.abort.abort();
    $("hcExitSearchBtn").classList.add("hidden"); $("hcSearchProg").classList.add("hidden");
    $("hcRangeControls").classList.remove("hidden"); $("hcPager").classList.remove("hidden");
    hcLoadBrowse();
  };
  $("hcSelectAll").onchange = (e) => {
    if (e.target.checked) state.hc.items.forEach((it) => state.hc.selected.add(hcKey(it))); else state.hc.selected.clear();
    $("hcEnqueueSel").textContent = `下载已选 (${state.hc.selected.size})`; hcRenderItems();
  };
  $("hcEnqueueSel").onclick = () => hcEnqueue(state.hc.items.filter((it) => state.hc.selected.has(hcKey(it))));
  $("hcEnqueueCount").onclick = async () => {
    const p = hcCur(); if (!p) return;
    const n = Math.max(1, parseInt($("hcRangeCount").value, 10) || 20);
    const r = await api(`${HC_API}/tasks/enqueue_range`, { method: "POST", body: JSON.stringify({ provider_id: p.id, provider_title: p.title, category_id: state.hc.curCatId, category_title: state.hc.curCatTitle, mode: "count", limit: n, start_page: state.hc.page, skip_downloaded: true }) });
    toast(`已入队 ${r.enqueued} 条，跳过 ${r.skipped} 条`); refreshHealth();
  };
  $("hcEnqueueAll").onclick = async () => {
    const p = hcCur(); if (!p) return;
    if (!confirm(`确定下载「${p.title} - ${state.hc.curCatTitle}」？（软上限 ${state.settings.hc_batch_soft_limit || 200} 条）`)) return;
    const r = await api(`${HC_API}/tasks/enqueue_range`, { method: "POST", body: JSON.stringify({ provider_id: p.id, provider_title: p.title, category_id: state.hc.curCatId, category_title: state.hc.curCatTitle, mode: "all", start_page: state.hc.page, skip_downloaded: true }) });
    toast(`已入队 ${r.enqueued} 条，跳过 ${r.skipped} 条`); refreshHealth();
  };
  $("hcPrevPage").onclick = () => { if (state.hc.page > 1) { state.hc.page--; hcLoadBrowse(); } };
  $("hcNextPage").onclick = () => { if (state.hc.page < state.hc.pageCount) { state.hc.page++; hcLoadBrowse(); } };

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

  // 有声书 / 播客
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
      hc_folder_template: $("setHcFolder").value,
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

init();
