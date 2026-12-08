/* Keepstack single-page client. Vanilla JS, no build step. */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const state = { token: localStorage.getItem("keepstack_token"), user: null };

// Library list state. buildParams() reads it for both the list and (task 11) the CSV export;
// refresh() is the only place that loads the list. Semantic mode is not offered in the UI, so no
// `mode` is sent and the server default (keyword) applies.
const view = {
  q: "", collectionId: null, include: [], exclude: [], media: null,
  sort: "newest", pageSize: 24, page: 1,
  status: "idle",            // idle | loading | ready | error (drawn by renderStatus)
  total: 0, items: [], error: null,
  exporting: false,          // set by the CSV export (task 12); disables the export button
  collections: [],           // dropdown options, filled by task 9.4
};

// ---------- API helper ----------
async function api(path, opts = {}) {
  // Build a fresh init object; the caller's opts and headers are never mutated. `json` is not a
  // fetch option, so it is dropped. Browsers reject a GET/HEAD request that has a body, so a JSON
  // request without an explicit method is sent as POST (explicit methods such as PATCH are kept).
  const { json, ...init } = opts;
  const headers = { ...(opts.headers || {}) };
  if (state.token) headers["Authorization"] = "Bearer " + state.token;
  if (json) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(json);
    if (!init.method) init.method = "POST";
  }
  const res = await fetch(path, { ...init, headers });
  if (res.status === 401) { logout(); throw Object.assign(new Error("unauthorised"), { status: 401 }); }
  // `status` lets friendlyError() build a message without echoing the response body.
  if (!res.ok) { const t = await res.text(); throw Object.assign(new Error(t || res.statusText), { status: res.status }); }
  return res.headers.get("content-type")?.includes("json") ? res.json() : res;
}

function toast(msg, kind = "ok") {
  const t = $("#toast"); t.textContent = msg; t.className = "toast " + kind;
  setTimeout(() => t.classList.add("hidden"), 2600);
}
const fmtBytes = (b) => { if (!b) return "0 B"; const u = ["B","KB","MB","GB","TB"]; const i = Math.floor(Math.log(b)/Math.log(1024)); return (b/Math.pow(1024,i)).toFixed(i?1:0)+" "+u[i]; };
// created_at is stored as UTC ISO ("2026-01-01T00:50:00.123456+00:00"). Show it in UTC to the second so
// the page lines up with the CSV export; the full value goes in the title attribute. Anything that is
// not a valid ISO timestamp is returned unchanged (null/undefined become "").
const ISO_TS = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})(?:\.\d+)?(Z|[+-]\d{2}:\d{2})?$/;
function fmtTime(iso) {
  const raw = iso == null ? "" : String(iso);
  const m = ISO_TS.exec(raw);
  if (!m) return raw;
  const d = new Date(`${m[1]}T${m[2]}${m[3] || "Z"}`);   // also normalises a non-UTC offset to UTC
  return isNaN(d.getTime()) ? raw : d.toISOString().slice(0, 19).replace("T", " ") + " UTC";
}
const esc = (s) => (s ?? "").toString().replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

// ---------- auth ----------
$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const r = await api("/api/auth/login", { json: { username: $("#login-user").value, password: $("#login-pass").value } });
    state.token = r.token; localStorage.setItem("keepstack_token", r.token);
    state.user = r.user; enterApp();
  } catch { $("#login-error").textContent = "Invalid credentials"; $("#login-error").classList.remove("hidden"); }
});
$("#btn-logout").addEventListener("click", logout);
function logout() { localStorage.removeItem("keepstack_token"); state.token = null; state.user = null;
  $("#app").classList.add("hidden"); $("#login").classList.remove("hidden"); }

function enterApp() {
  $("#login").classList.add("hidden"); $("#app").classList.remove("hidden");
  $("#user-label").textContent = `${state.user.username} (${state.user.role})`;
  const isAdmin = state.user.role === "admin";
  $$(".admin-only").forEach(el => el.classList.toggle("hidden", !isAdmin));
  loadLibrary();
  loadCollectionOptions();
}

// ---------- navigation ----------
$$(".nav-item").forEach(btn => btn.addEventListener("click", () => {
  $$(".nav-item").forEach(b => b.classList.remove("active")); btn.classList.add("active");
  const target = btn.dataset.view;   // not `view`: that name is the library state object
  $$(".view").forEach(v => v.classList.add("hidden"));
  $("#view-" + target).classList.remove("hidden");
  if (target === "library") { loadLibrary(); loadCollectionOptions(); }
  if (target === "collections") loadCollections();
  if (target === "dashboard") loadDashboard();
  if (target === "users") loadUsers();
  if (target === "audit") loadAudit();
}));

// ---------- library / search ----------
let searchTimer;
$("#search").addEventListener("input", (e) => {
  view.q = e.target.value; clearTimeout(searchTimer);
  searchTimer = setTimeout(() => refresh({ resetPage: true }), 250);
});
$("#sort").addEventListener("change", (e) => { view.sort = e.target.value; refresh({ resetPage: true }); });
$("#page-size").addEventListener("change", (e) => { view.pageSize = Number(e.target.value) || 24; refresh({ resetPage: true }); });
$("#filter-media").addEventListener("change", (e) => { view.media = e.target.value || null; refresh({ resetPage: true }); });
$("#btn-prev-page").addEventListener("click", () => { if (view.page > 1) { view.page -= 1; refresh(); } });
$("#btn-next-page").addEventListener("click", () => { if (view.page < totalPages()) { view.page += 1; refresh(); } });
$("#btn-retry").addEventListener("click", () => refresh());

// ---------- filter bar: keyword, tag inputs, chips, "clear all" ----------
const MAX_TAGS = 20;   // per side; matches the server's MAX_TAGS (more would be rejected with 422)

// Cancel the pending debounce first, otherwise the old keyword is sent again 250 ms later.
function clearKeyword() {
  clearTimeout(searchTimer);
  view.q = ""; $("#search").value = "";
}
// Resets every condition; sort and page size are kept. refresh() also re-syncs the bar.
function clearAll() {
  clearKeyword();
  Object.assign(view, { collectionId: null, include: [], exclude: [], media: null });
  syncFilterBar();
  refresh({ resetPage: true });
}

// Adds a tag to view.include / view.exclude (side = "include" | "exclude").
// Returns "added" | "duplicate" | "empty" | "full"; the caller refreshes only on "added".
function addTag(side, raw) {
  const t = (raw ?? "").trim().toLowerCase();
  if (!t) return "empty";
  if (view[side].includes(t)) return "duplicate";
  if (view[side].length >= MAX_TAGS) return "full";
  view[side] = [...view[side], t];
  return "added";
}
[["include", "#filter-include"], ["exclude", "#filter-exclude"]].forEach(([side, sel]) => {
  $(sel).addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.isComposing) return;     // Enter that confirms an IME candidate is not "add"
    e.preventDefault();
    const r = addTag(side, e.target.value);
    if (r === "full") { toast(`每侧最多 ${MAX_TAGS} 个标签`, "err"); return; }
    e.target.value = "";
    if (r === "added") refresh({ resetPage: true });
  });
});

// One chip per active condition. Values go through esc() and attributes use double quotes.
function activeChips() {
  const chips = [];
  if (view.q.trim()) chips.push({ kind: "keyword", value: view.q.trim(), text: "关键词: " + view.q.trim() });
  if (view.collectionId != null) {
    const c = view.collections.find(x => Number(x.id) === Number(view.collectionId));
    chips.push({ kind: "collection", value: String(view.collectionId), text: "集合: " + (c ? c.name : "#" + view.collectionId) });
  }
  if (view.media) chips.push({ kind: "media", value: view.media, text: "类型: " + view.media });
  view.include.forEach(t => chips.push({ kind: "include", value: t, text: "含 " + t }));
  view.exclude.forEach(t => chips.push({ kind: "exclude", value: t, text: "排除 " + t }));
  return chips;
}
function chipHtml(c) {
  const cls = c.kind === "exclude" ? "filter-chip exclude" : "filter-chip";
  return `<button type="button" class="${cls}" data-kind="${esc(c.kind)}" data-value="${esc(c.value)}">${esc(c.text)}</button>`;
}
function removeChip(kind, value) {
  if (kind === "keyword") clearKeyword();
  else if (kind === "collection") view.collectionId = null;
  else if (kind === "media") view.media = null;
  else if (kind === "include" || kind === "exclude") view[kind] = view[kind].filter(t => t !== value);
  else return;
  refresh({ resetPage: true });
}
$("#active-chips").addEventListener("click", (e) => {
  const chip = e.target.closest && e.target.closest(".filter-chip");
  if (chip) removeChip(chip.dataset.kind, chip.dataset.value);
});
$("#btn-clear-all").addEventListener("click", clearAll);
$("#filter-collection").addEventListener("change", (e) => {
  view.collectionId = e.target.value === "" ? null : Number(e.target.value);
  refresh({ resetPage: true });
});

// Brings the filter-bar widgets in line with `view`: dropdowns, conflict hint, chips,
// "clear all" state and sidebar highlights. refresh() calls it, so every path that changes a
// condition ends up here. It never touches the tag text inputs or sends a request.
function syncFilterBar() {
  $("#filter-collection").value = view.collectionId == null ? "" : String(view.collectionId);
  $("#filter-media").value = view.media || "";
  const both = view.include.filter(t => view.exclude.includes(t));
  const hint = $("#tag-conflict-hint");
  hint.textContent = both.length ? "该标签同时被包含和排除，结果必为空：" + both.join("、") : "";
  hint.classList.toggle("hidden", !both.length);
  const chips = activeChips();
  $("#active-chips").innerHTML = chips.map(chipHtml).join("");   // stays an empty element when none
  $("#btn-clear-all").disabled = chips.length === 0;
  $$("#facet-media li").forEach(li => li.classList.toggle("active", view.media === li.dataset.media));
  $$("#facet-tags li").forEach(li => li.classList.toggle("active", view.include.includes(li.dataset.tag)));
}

const totalPages = () => Math.max(1, Math.ceil(view.total / view.pageSize));
// Turns a failed list request into a short Chinese sentence. Only the HTTP status number is used;
// the response body (which may be HTML from a proxy or a 500 page) is never shown.
function friendlyError(e) {
  const st = e && Number.isInteger(e.status) ? e.status : null;
  if (st === 401) return "登录已过期，请重新登录";
  if (st === 403) return "没有权限查看素材列表（HTTP 403）";
  if (st === 400 || st === 422) return `筛选条件无效（HTTP ${st}），请调整后重试`;
  if (st === 429) return "请求过于频繁（HTTP 429），请稍后重试";
  if (st !== null && st >= 500) return `服务器暂时出错（HTTP ${st}），请稍后重试`;
  if (st !== null) return `加载失败（HTTP ${st}），请重试`;
  return "无法加载素材列表，请检查网络后重试";   // network error or an unreadable response
}

// The one place request parameters are built; the list and the CSV export both call it.
// Values go through URLSearchParams, never string concatenation.
function buildParams({ paginate }) {
  const p = new URLSearchParams();
  if (view.q.trim()) p.set("q", view.q);
  if (view.collectionId != null) p.set("collection_id", view.collectionId);
  view.include.forEach(t => p.append("tag", t));
  view.exclude.forEach(t => p.append("exclude_tag", t));
  if (view.media) p.set("media_type", view.media);
  p.set("sort", view.sort);
  if (paginate) { p.set("limit", view.pageSize); p.set("offset", (view.page - 1) * view.pageSize); }
  return p;
}

// The one place the list is loaded. A newer call aborts the older request, and a response whose
// sequence number is no longer the latest is dropped without touching the displayed state.
let seq = 0, inflight = null;
async function refresh({ resetPage = false } = {}) {
  if (resetPage) view.page = 1;
  syncFilterBar();
  inflight?.abort();
  inflight = new AbortController();
  const mine = ++seq;
  view.status = "loading"; renderToolbar(); renderStatus();
  try {
    const data = await api("/api/assets?" + buildParams({ paginate: true }), { signal: inflight.signal });
    if (mine !== seq) return;                         // a newer request exists
    if (!data || typeof data.total !== "number" || !Array.isArray(data.items) || !data.facets) {
      throw new Error("unexpected response shape");   // e.g. an HTML page served with status 200
    }
    const pages = Math.max(1, Math.ceil(data.total / view.pageSize));
    if (data.total > 0 && view.page > pages) {        // e.g. the last item of the last page was deleted
      view.page = pages; return refresh();
    }
    if (data.total === 0) view.page = 1;
    Object.assign(view, { status: "ready", total: data.total, items: data.items, error: null });
    renderFacets(data.facets);
    renderGrid(data.items);
  } catch (e) {
    if (e.name === "AbortError" || mine !== seq) return;
    Object.assign(view, { status: "error", error: friendlyError(e), items: [] });   // conditions and page stay
    renderGrid([]);                                   // old cards would not match the current conditions
    console.error("list request failed:", e);
  }
  renderToolbar(); renderStatus();
}
const loadLibrary = refresh;   // existing call sites (upload, edit, delete) keep working

// Result header and pager. Match count lives here only (sidebar counts are whole-library).
function renderToolbar() {
  const pages = totalPages();
  $("#result-title").textContent = view.q.trim() ? "搜索结果" : "素材库";
  $("#result-total").textContent = view.status === "error" ? "—" : view.total;   // stale count is misleading
  $("#page-current").textContent = view.page;
  $("#page-total").textContent = pages;
  $("#btn-prev-page").disabled = view.page <= 1;
  $("#btn-next-page").disabled = view.page >= pages;
}

// The only place that decides which of loading / error / empty is visible, and whether the export
// button is usable. Everything here is derived from view.status (+ view.total, view.error).
//   loading: spinner box; the previous cards stay (dimmed) so the page does not jump
//   error:   message from friendlyError() and a retry button; conditions and page are untouched
//   ready:   grid, or the empty state when total is 0
function renderStatus() {
  const loading = view.status === "loading";
  const failed = view.status === "error";
  const empty = view.status === "ready" && view.total === 0;
  $("#list-loading").classList.toggle("hidden", !loading);
  $("#list-error").classList.toggle("hidden", !failed);
  $("#list-error-msg").textContent = failed ? view.error || "" : "";   // textContent: never parsed as HTML
  $("#empty").classList.toggle("hidden", !empty);
  if (empty) {
    const filtered = activeChips().length > 0;
    $("#empty-title").textContent = "没有匹配的素材";
    $("#empty-hint").textContent = filtered ? "请调整筛选条件，或点击“清除全部”。" : "素材库里还没有素材，可以先上传。";
  }
  $("#grid").classList.toggle("is-loading", loading);
  $("#grid").setAttribute("aria-busy", String(loading));
  updateExportButton();
}

// The export button is usable only when the rendered list is up to date. It shows the current match
// count ("导出 CSV（N）") while the list is ready; during loading / error the count would be stale, so
// the plain label is shown. exportCsv() calls this whenever view.exporting changes.
function updateExportButton() {
  const btn = $("#btn-export-csv");
  btn.disabled = view.status !== "ready" || view.exporting;
  btn.textContent = view.status === "ready" ? `导出 CSV（${view.total}）` : "导出 CSV";
}

// ---------- CSV export ----------
// Short reason for a failed export, built from the HTTP status only (the response body is never shown).
function exportErrorReason(e) {
  const st = e && Number.isInteger(e.status) ? e.status : null;
  if (st === 403) return "没有导出权限（HTTP 403）";
  if (st === 400 || st === 422) return `筛选条件无效（HTTP ${st}）`;
  if (st === 429) return "请求过于频繁（HTTP 429），请稍后重试";
  if (st !== null && st >= 500) return `服务器暂时出错（HTTP ${st}）`;
  if (st !== null) return `HTTP ${st}`;
  return "无法连接服务器，请检查网络";
}

// File name from the Content-Disposition header (filename="..." or an unquoted filename=...).
// Path separators and control characters are removed and leading dots / spaces trimmed so the name
// cannot point outside the download folder; if nothing usable is left, assets-<local time>.csv is used.
function exportFilename(res) {
  const pad = (n) => String(n).padStart(2, "0");
  const d = new Date();
  const fallback = `assets-${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}-${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}.csv`;
  const header = (res.headers && res.headers.get("Content-Disposition")) || "";
  const m = /filename\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^;\s]+))/i.exec(header);
  if (!m) return fallback;
  const name = (m[1] != null ? m[1].replace(/\\(.)/g, "$1") : m[2])
    .replace(/[\u0000-\u001f\u007f-\u009f\/\\]/g, "")
    .replace(/^[\s.]+/, "").trim();
  return name || fallback;
}

// Downloads every row matching the current conditions. The button is disabled while the request is
// in flight (and the guard below makes a second click a no-op), so one click sends one request. The
// bearer token goes in the Authorization header only, never in the URL. A 401 logs the user out
// without a toast; any other failure shows "导出失败：<reason>" and starts no download.
async function exportCsv() {
  if (view.exporting || view.status !== "ready") return;
  view.exporting = true; updateExportButton();
  try {
    const p = buildParams({ paginate: false });
    p.set("bom", "1");
    const headers = state.token ? { Authorization: "Bearer " + state.token } : {};
    const res = await fetch("/api/assets/export.csv?" + p, { headers });
    if (res.status === 401) { logout(); return; }
    if (!res.ok) throw Object.assign(new Error("HTTP " + res.status), { status: res.status });
    const url = URL.createObjectURL(await res.blob());
    const a = Object.assign(document.createElement("a"), { href: url, download: exportFilename(res) });
    try { document.body.append(a); a.click(); }
    finally {
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);   // an immediate revoke can abort the download in Safari
    }
  } catch (e) {
    toast("导出失败：" + exportErrorReason(e), "err");
    console.error("export request failed:", e);
  } finally {
    view.exporting = false; updateExportButton();         // success, failure and 401 all re-enable per list status
  }
}
$("#btn-export-csv").addEventListener("click", exportCsv);

function renderGrid(items) {
  $("#grid").innerHTML = items.map(a => `
    <div class="card" data-uuid="${esc(a.uuid)}">
      <img class="thumb" loading="lazy" src="/api/assets/${esc(a.uuid)}/thumb" alt="${esc(a.alt_text || a.title)}">
      <div class="meta">
        <span class="title" title="${esc(a.title)}">${esc(a.title)}</span>
        <span class="sub"><span class="badge">${esc(a.media_type)}</span><span>${fmtBytes(a.size)}</span></span>
        <span class="when" title="${esc(a.created_at)}">${esc(fmtTime(a.created_at))}</span>
      </div>
    </div>`).join("");
  $$("#grid .card").forEach(c => c.addEventListener("click", () => openAsset(c.dataset.uuid)));
}

// Sidebar counts are whole-library statistics: the server computes them without the filter.
function renderFacets(facets) {
  $("#facet-media").innerHTML = (facets.media_types || []).map(m =>
    `<li class="${view.media===m.value?'active':''}" data-media="${esc(m.value)}"><span>${esc(m.value)}</span><span class="count">${m.count}</span></li>`).join("");
  $("#facet-tags").innerHTML = (facets.tags || []).slice(0, 18).map(t =>
    `<li class="${view.include.includes(t.value)?'active':''}" data-tag="${esc(t.value)}"><span>${esc(t.value)}</span><span class="count">${t.count}</span></li>`).join("");
  $$("#facet-media li").forEach(li => li.addEventListener("click", () => {
    view.media = view.media === li.dataset.media ? null : li.dataset.media;
    $("#filter-media").value = view.media || "";
    refresh({ resetPage: true });
  }));
  $$("#facet-tags li").forEach(li => li.addEventListener("click", () => toggleInclude(li.dataset.tag)));
}

// Sidebar tag click: toggle the tag in view.include. Every tag in view.include is highlighted,
// including ones added through the include input (renderFacets / syncFilterBar do the highlighting).
function toggleInclude(tag) {
  const t = (tag ?? "").trim().toLowerCase();
  if (!t) return;
  if (!view.include.includes(t) && view.include.length >= MAX_TAGS) { toast(`每侧最多 ${MAX_TAGS} 个标签`, "err"); return; }
  view.include = view.include.includes(t) ? view.include.filter(x => x !== t) : [...view.include, t];
  syncFilterBar(); refresh({ resetPage: true });
}

// ---------- collection dropdown ----------
function renderCollectionSelect() {
  $("#filter-collection").innerHTML = '<option value="">全部集合</option>' +
    view.collections.map(c => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("");
  $("#filter-collection").value = view.collectionId == null ? "" : String(view.collectionId);
}
// Fills #filter-collection from GET /api/collections. Called on entering the app, when the Library page
// is shown again, and after the Collections page loads. If the selected collection no longer exists the
// filter falls back to "all" and the list is refreshed. A failed request keeps the current options and filter.
let optionsSeq = 0;
async function loadCollectionOptions() {
  const mine = ++optionsSeq;
  let collections;
  try { ({ collections } = await api("/api/collections")); }
  catch (e) { console.error("collection options request failed:", e); return; }
  if (mine !== optionsSeq) return;                    // a newer call is in charge
  view.collections = collections;
  if (view.collectionId != null && !collections.some(c => Number(c.id) === Number(view.collectionId))) {
    view.collectionId = null;
    renderCollectionSelect();
    return refresh({ resetPage: true });              // refresh() re-syncs the bar and chips
  }
  renderCollectionSelect();
  syncFilterBar();                                    // chip shows the collection name, dropdown matches
}

// ---------- asset detail drawer ----------
const drawer = $("#drawer");
$("#drawer-close").addEventListener("click", closeDrawer);
$(".drawer-backdrop").addEventListener("click", closeDrawer);
function closeDrawer() { drawer.classList.add("hidden"); document.body.classList.remove("modal-open"); }

async function openAsset(uuid) {
  drawer.classList.remove("hidden");
  document.body.classList.add("modal-open");
  $("#drawer-body").innerHTML = '<p class="muted">Loading...</p>';
  const [d, meta, sim] = await Promise.all([
    api("/api/assets/" + uuid),
    api("/api/assets/" + uuid + "/metadata"),
    api("/api/assets/" + uuid + "/similar"),
  ]);
  const a = d.asset;
  const canEdit = ["admin","editor","contributor"].includes(state.user.role);
  const preview = a.media_type === "image"
    ? `<img class="detail-preview" src="/api/assets/${uuid}/preview" alt="${esc(a.alt_text||a.title)}">`
    : `<img class="detail-preview" src="/api/assets/${uuid}/thumb" alt="${esc(a.title)}">`;
  const dc = a.dublin_core || {};
  $("#drawer-body").innerHTML = `
    ${preview}
    <h2 class="detail-title">${esc(a.title)}</h2>
    <p class="muted">${a.media_type} &middot; ${a.ext?.toUpperCase()} &middot; ${fmtBytes(a.size)} ${a.width?`&middot; ${a.width}&times;${a.height}`:""}</p>
    <div class="btn-row">
      <a class="btn" href="/api/assets/${uuid}/file" download>Download</a>
      ${canEdit?`<button class="btn" id="d-share">Create share link</button>`:""}
      ${["admin","editor"].includes(state.user.role)?`<button class="btn btn-danger" id="d-delete">Delete</button>`:""}
    </div>

    ${canEdit ? `<div class="detail-section"><h4>Edit metadata</h4>
      <div class="edit-grid">
        <label>Title<input id="e-title" value="${esc(a.title)}"></label>
        <label>Description<textarea id="e-description" rows="2">${esc(a.description)}</textarea></label>
        <label>Alt text (accessibility)<input id="e-alt_text" value="${esc(a.alt_text)}"></label>
        <label>Creator<input id="e-dc_creator" value="${esc(a.dc_creator)}"></label>
        <label>Rights / license<input id="e-rights_statement" value="${esc(a.rights_statement)}"></label>
        <label>Retention until<input id="e-retention_until" type="date" value="${esc((a.retention_until||'').slice(0,10))}"></label>
      </div>
      <div class="btn-row"><button class="btn btn-primary" id="d-save">Save changes</button></div></div>` : ""}

    <div class="detail-section"><h4>Tags</h4>
      <div class="tag-row" id="tag-row">
        ${d.tags.map(t => `<span class="tag ${t.source==='ai'?'ai':''}">${esc(t.name)}${canEdit?`<span class="rm" data-tag="${esc(t.name)}">&times;</span>`:""}</span>`).join("")}
        ${canEdit?`<input class="tag-add" id="tag-add" placeholder="+ add tag">`:""}
      </div></div>

    ${sim.items.length?`<div class="detail-section"><h4>Similar assets</h4>
      <div class="similar-strip">${sim.items.slice(0,8).map(s=>`<img src="/api/assets/${s.uuid}/thumb" data-uuid="${s.uuid}" title="${esc(s.title)}">`).join("")}</div></div>`:""}

    <div class="detail-section"><h4>Dublin Core</h4>
      ${Object.entries(dc).filter(([,v])=>v).map(([k,v])=>`<div class="field-row"><span class="k">${k}</span><span class="v">${esc(v)}</span></div>`).join("")}
      <div class="btn-row"><a class="btn btn-ghost" href="/oai?verb=GetRecord&metadataPrefix=oai_dc&identifier=oai::${a.uuid}" target="_blank">View OAI-PMH XML</a></div>
    </div>

    ${Object.keys(meta.exif||{}).length||Object.keys(meta.iptc||{}).length?`<div class="detail-section"><h4>Embedded metadata (EXIF / IPTC)</h4>
      <div class="kv-scroll">${[...Object.entries(meta.iptc||{}),...Object.entries(meta.exif||{})].slice(0,40).map(([k,v])=>`<div class="field-row"><span class="k">${esc(k)}</span><span class="v">${esc(typeof v==='object'?JSON.stringify(v):v)}</span></div>`).join("")}</div></div>`:""}

    ${d.versions.length?`<div class="detail-section"><h4>Versions</h4>${d.versions.map(v=>`<div class="field-row"><span class="k">v${v.version_no}</span><span class="v">${esc(v.note||'')} &middot; ${fmtBytes(v.size)} &middot; ${(v.created_at||'').slice(0,10)}</span></div>`).join("")}</div>`:""}
  `;

  // wire detail actions
  $$("#drawer-body .similar-strip img").forEach(img => img.addEventListener("click", () => openAsset(img.dataset.uuid)));
  if (canEdit) {
    $("#d-save")?.addEventListener("click", async () => {
      const body = {};
      ["title","description","alt_text","dc_creator","rights_statement","retention_until"].forEach(f => { const el = $("#e-"+f); if (el) body[f] = el.value; });
      await api("/api/assets/"+uuid, { method: "PATCH", json: body });
      toast("Saved"); openAsset(uuid); loadLibrary();
    });
    $("#tag-add")?.addEventListener("keydown", async (e) => {
      if (e.key === "Enter" && e.target.value.trim()) {
        await api("/api/assets/"+uuid+"/tags", { json: { name: e.target.value.trim() } });
        openAsset(uuid); refresh();                   // keep the current page; refresh() clamps it if it became empty
      }
    });
    $$("#tag-row .rm").forEach(rm => rm.addEventListener("click", async () => {
      await api("/api/assets/"+uuid+"/tags/"+encodeURIComponent(rm.dataset.tag), { method: "DELETE" });
      openAsset(uuid); refresh();                     // same as tag-add: no page reset
    }));
    $("#d-share")?.addEventListener("click", async () => {
      const r = await api("/api/shares", { json: { target_type: "asset", target_id: a.id, permission: "download" } });
      await navigator.clipboard?.writeText(r.url).catch(()=>{});
      toast("Share link copied: " + r.url);
    });
  }
  $("#d-delete")?.addEventListener("click", async () => {
    if (!confirm("Delete this asset?")) return;
    await api("/api/assets/"+uuid, { method: "DELETE" });
    toast("Deleted"); closeDrawer(); loadLibrary();
  });
}

// ---------- upload ----------
const uploadModal = $("#upload-modal");
$("#btn-upload").addEventListener("click", () => { uploadModal.classList.remove("hidden"); document.body.classList.add("modal-open"); });
$("#upload-cancel").addEventListener("click", () => { uploadModal.classList.add("hidden"); document.body.classList.remove("modal-open"); loadLibrary(); });
$(".modal-backdrop").addEventListener("click", () => { uploadModal.classList.add("hidden"); document.body.classList.remove("modal-open"); });
const dz = $("#dropzone"), fileInput = $("#file-input");
dz.addEventListener("click", () => fileInput.click());
dz.addEventListener("dragover", e => { e.preventDefault(); dz.classList.add("drag"); });
dz.addEventListener("dragleave", () => dz.classList.remove("drag"));
dz.addEventListener("drop", e => { e.preventDefault(); dz.classList.remove("drag"); uploadFiles(e.dataTransfer.files); });
fileInput.addEventListener("change", () => uploadFiles(fileInput.files));

async function uploadFiles(files) {
  const list = $("#upload-list");
  for (const file of files) {
    const row = document.createElement("div");
    row.className = "upload-item"; row.innerHTML = `<span>${esc(file.name)}</span><span>uploading...</span>`;
    list.prepend(row);
    const fd = new FormData(); fd.append("files", file); fd.append("run_ai", $("#ai-toggle").checked);
    try {
      const r = await api("/api/assets", { method: "POST", body: fd });
      const created = r.created[0];
      row.classList.add(created.duplicate ? "dup" : "ok");
      row.lastChild.textContent = created.duplicate ? "duplicate (deduped)" : "done";
    } catch (err) { row.classList.add("err"); row.lastChild.textContent = "failed"; }
  }
}

// ---------- collections ----------
async function loadCollections() {
  const data = await api("/api/collections");
  $("#collection-list").innerHTML = data.collections.map(c =>
    `<div class="collection-card" data-id="${c.id}"><span class="n">${esc(c.name)}</span><span class="muted">${c.asset_count} assets</span><span class="muted">${esc(c.description||"")}</span></div>`).join("")
    || '<p class="muted">No collections yet.</p>';
  loadCollectionOptions();   // new / deleted collections show up in the Library dropdown
  $$("#collection-list .collection-card").forEach(card => card.addEventListener("click", () => {
    view.collectionId = Number(card.dataset.id); view.media = null; view.include = []; view.exclude = [];
    $("#filter-media").value = "";
    $$(".nav-item").forEach(b => b.classList.remove("active"));
    $('.nav-item[data-view="library"]').classList.add("active");
    $$(".view").forEach(v => v.classList.add("hidden")); $("#view-library").classList.remove("hidden");
    refresh({ resetPage: true });
  }));
}
$("#btn-new-collection").addEventListener("click", async () => {
  const name = prompt("Collection name"); if (!name) return;
  await api("/api/collections", { json: { name } }); loadCollections();
});

// ---------- dashboard ----------
async function loadDashboard() {
  const s = await api("/api/stats");
  const cards = [
    ["Total assets", s.total_assets], ["Storage used", fmtBytes(s.total_bytes)],
    ["Saved by dedup", fmtBytes(s.dedup_saved_bytes)], ["Tags", s.tags], ["Collections", s.collections],
    ...Object.entries(s.by_type).map(([k,v]) => [k.charAt(0).toUpperCase()+k.slice(1), v]),
  ];
  $("#stat-cards").innerHTML = cards.map(([l,n]) => `<div class="stat-card"><div class="n">${n}</div><div class="l">${l}</div></div>`).join("");
}
$("#btn-fixity").addEventListener("click", async () => {
  $("#fixity-result").textContent = "Checking...";
  const r = await api("/api/admin/fixity", { method: "POST" });
  $("#fixity-result").textContent = r.ok ? `All ${r.checked} blobs verified. Integrity intact.` : `${r.failures.length} of ${r.checked} failed fixity.`;
});

// ---------- users ----------
async function loadUsers() {
  const data = await api("/api/users");
  $("#user-rows").innerHTML = data.users.map(u =>
    `<tr><td>${esc(u.username)}</td><td>${esc(u.email||"")}</td><td>${u.role}</td><td>${u.is_active?"Yes":"No"}</td><td>${(u.last_login||"").slice(0,16).replace("T"," ")}</td></tr>`).join("");
}
$("#btn-new-user").addEventListener("click", async () => {
  const username = prompt("Username"); if (!username) return;
  const password = prompt("Temporary password"); if (!password) return;
  const role = prompt("Role (admin/editor/contributor/viewer)", "contributor") || "viewer";
  await api("/api/users", { json: { username, password, role } }); loadUsers();
});

// ---------- audit ----------
async function loadAudit() {
  const data = await api("/api/audit");
  $("#audit-rows").innerHTML = data.entries.map(e =>
    `<tr><td>${(e.ts||"").slice(0,19).replace("T"," ")}</td><td>${esc(e.username||"-")}</td><td>${esc(e.action)}</td>
     <td>${esc(e.target_type||"")} ${esc((e.target_id||"").slice(0,8))}</td><td>${esc(e.detail||"")}</td><td>${esc(e.ip||"")}</td></tr>`).join("");
}

// ---------- boot ----------
(async function boot() {
  if (state.token) {
    try { state.user = await api("/api/auth/me"); enterApp(); return; } catch {}
  }
  $("#login").classList.remove("hidden");
})();
