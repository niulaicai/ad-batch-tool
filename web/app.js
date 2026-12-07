/* AI 广告批量工坊 —— 前端逻辑 */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  view: "home",
  wfId: null,
  wf: null,
  list: [],
  groups: [],
  group: null,
  groupId: null,
  groupModalMode: "create",
  backHash: "",
  picked: new Set(),
  submitPicked: new Set(),
  keyword: "",
  wfFilter: "",
  poll: null,
  pollTicks: 0,
  newType: "video",
  newShoot: "none",
  busy: false,
  zoomAid: null,
  replaceAid: null,
};

const STATUS_TEXT = {
  pending: "待处理",
  uploading: "上传中",
  naming: "起名中",
  renaming: "改名中",
  prompting: "生成中",
  done: "已完成",
  failed: "失败",
};

const SUBMIT_TEXT = {
  "待提交": "待提交",
  "提交中": "提交中",
  "已排队": "已排队",
  "失败": "失败",
};

function esc(str) {
  return String(str == null ? "" : str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function tip(t) {
  return `<span class="tip" data-tip="${esc(t)}">?</span>`;
}

function fmtBytes(n) {
  if (!n) return "";
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
  return (n / 1024 / 1024).toFixed(1) + " MB";
}

function fmtNum(n) {
  return (n || 0).toLocaleString("zh-CN");
}

function chipClass(status) {
  if (status === "done") return "done";
  if (status === "failed") return "fail";
  if (status && status !== "pending") return "run";
  return "";
}

let toastTimer = null;
function toast(msg, isErr = false) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.toggle("err", !!isErr);
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), isErr ? 5200 : 2400);
}

async function api(url, opts = {}) {
  let res;
  try {
    res = await fetch(url, opts);
  } catch (err) {
    throw new Error("连不上本地服务：服务没启动或正在重启。双击桌面「牛牛心流」等页面打开后再试。");
  }
  if (!res.ok) {
    let msg = `请求失败（${res.status}）`;
    try {
      const body = await res.json();
      if (body && body.detail) msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch (e) {
      try { msg = (await res.text()).slice(0, 200) || msg; } catch (e2) {}
    }
    throw new Error(msg);
  }
  const ct = res.headers.get("content-type") || "";
  return ct.includes("json") ? res.json() : res;
}

/* ---------------------------------------------------------------- 路由 */

function route() {
  const hash = location.hash || "#/";
  stopPoll();
  if (hash.startsWith("#/g/")) {
    state.view = "group";
    state.groupId = hash.slice(4);
    state.wfId = null;
    state.wf = null;
    state.wfFilter = "";
    state.backHash = "";
    loadGroup(state.groupId);
    return;
  }
  if (hash.startsWith("#/w/")) {
    if (state.wfId !== hash.slice(4)) state.picked.clear();
    state.view = "detail";
    state.wfId = hash.slice(4);
    loadDetail(state.wfId);
  } else {
    state.view = "home";
    state.wfId = null;
    state.wf = null;
    state.groupId = null;
    state.group = null;
    state.wfFilter = "";
    state.backHash = "";
    loadHome();
  }
}

window.addEventListener("hashchange", route);
window.addEventListener("DOMContentLoaded", async () => {
  await refreshConfigHint();
  route();
});

/* ---------------------------------------------------------------- 配置 */

async function refreshConfigHint() {
  try {
    const cfg = await api("/api/config");
    const ok = cfg.has_key && cfg.model;
    $("#cfgHint").textContent = ok ? "豆包已配置" : "还没配置豆包";
  } catch (e) { /* 忽略 */ }
}

function openSettings() {
  api("/api/config").then((cfg) => {
    $("#cfgKey").value = "";
    $("#cfgKey").placeholder = cfg.has_key ? `已保存 ${cfg.api_key_masked}，留空表示不修改` : "粘贴火山方舟的 API Key";
    $("#cfgModel").value = cfg.model || "";
    $("#cfgRoot").value = cfg.root_dir || "";
    $("#cfgBase").value = cfg.base_url || "https://ark.cn-beijing.volces.com/api/v3";
    $("#cfgFps").value = cfg.fps || 1;
    $("#cfgAuto").checked = !!cfg.auto_submit;
    $("#cfgState").textContent = cfg.has_key ? "API Key 已保存在本机 data/config.json" : "API Key 还空着";
    $("#settingsModal").classList.remove("hidden");
  }).catch((e) => toast(e.message, true));
}

async function saveSettings() {
  const payload = {
    api_key: $("#cfgKey").value.trim(),
    model: $("#cfgModel").value.trim(),
    root_dir: $("#cfgRoot").value.trim(),
    base_url: $("#cfgBase").value.trim(),
    fps: parseFloat($("#cfgFps").value) || 1,
    auto_submit: !!$("#cfgAuto").checked,
  };
  try {
    const res = await api("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    $("#settingsModal").classList.add("hidden");
    toast(res.notice || "设置已保存");
    refreshConfigHint();
  } catch (e) {
    toast(e.message, true);
  }
}

/* ---------------------------------------------------------------- 首页 */

async function loadHome() {
  $("#app").innerHTML = `<div class="empty">加载中…</div>`;
  try {
    const data = await api("/api/workflows");
    state.list = data.items || [];
    state.groups = data.groups || [];
    renderHome();
  } catch (e) {
    $("#app").innerHTML = `<div class="empty">加载失败：${esc(e.message)}</div>`;
  }
}

async function loadGroup(gid) {
  $("#app").innerHTML = `<div class="empty">加载中…</div>`;
  try {
    const g = await api(`/api/groups/${gid}`);
    if (state.groupId !== gid) return;
    state.group = g;
    renderGroup(g);
  } catch (e) {
    $("#app").innerHTML = `<div class="empty">加载失败：${esc(e.message)}<br><br><a class="btn" href="#/">返回首页</a></div>`;
  }
}

async function openTrash() {
  $("#trashModal").classList.remove("hidden");
  const box = $("#trashList");
  box.innerHTML = `<div class="hint">读取中…</div>`;
  try {
    const data = await api("/api/trash");
    const items = data.items || [];
    if (!items.length) {
      box.innerHTML = `<div class="empty">回收站是空的</div>`;
      return;
    }
    box.innerHTML = items.map((it) => `
      <div class="trash-item">
        <div class="trash-main">
          <p class="trash-name">${esc(it.name)}</p>
          <div class="trash-meta">
            <span>${it.type === "video" ? "视频工作流" : "图片工作流"}</span>
            <span>素材 ${it.assets} 个 · 完成 ${it.done}</span>
            <span>最后修改 ${esc(it.modified_at)}</span>
          </div>
        </div>
        <button class="btn small primary" data-restore="${esc(it.dir)}">恢复</button>
      </div>`).join("");
  } catch (e) {
    box.innerHTML = `<div class="empty">读取失败：${esc(e.message)}</div>`;
  }
}

async function restoreTrash(dir) {
  try {
    const r = await api("/api/trash/restore", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dir }),
    });
    toast(`已恢复「${r.name}」`);
    await loadHome();
    await openTrash();
  } catch (e) {
    toast(e.message, true);
  }
}

function openWorkspaceModal() {
  const d = new Date();
  state.groupModalMode = "create";
  $("#groupModalTitle").textContent = "新建工作空间";
  $("#groupModalHint").textContent = "创建后进入这个工作空间，在里面新建工作流；首页只显示工作空间。";
  $("#groupCreate").textContent = "创建";
  $("#groupName").value = `${d.getMonth() + 1}月${d.getDate()}日工作空间`;
  $("#groupModal").classList.remove("hidden");
  setTimeout(() => { $("#groupName").focus(); $("#groupName").select(); }, 30);
}

function openRenameModal() {
  if (!state.group || state.group.id === "ungrouped") return;
  state.groupModalMode = "rename";
  $("#groupModalTitle").textContent = "重命名工作空间";
  $("#groupModalHint").textContent = "改完名字后，里面的工作流不受影响。";
  $("#groupCreate").textContent = "保存";
  $("#groupName").value = state.group.name;
  $("#groupModal").classList.remove("hidden");
  setTimeout(() => { $("#groupName").focus(); $("#groupName").select(); }, 30);
}

async function createWorkspace() {
  const name = $("#groupName").value.trim();
  if (!name) return toast("先写工作空间名字", true);
  const btn = $("#groupCreate");
  const renaming = state.groupModalMode === "rename";
  btn.disabled = true;
  btn.textContent = renaming ? "保存中…" : "创建中…";
  try {
    if (renaming) {
      const res = await api(`/api/groups/${state.group.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
      state.group.name = res.name;
      $("#groupModal").classList.add("hidden");
      toast(`已改名为「${res.name}」`);
      renderGroup(state.group);
    } else {
      const res = await api("/api/groups", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, ids: [] }),
      });
      $("#groupModal").classList.add("hidden");
      toast(`已创建「${res.name}」`);
      location.hash = `#/g/${res.id}`;
    }
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = renaming ? "保存" : "创建";
  }
}

async function dissolveGroup() {
  if (!state.groupId) return;
  if (!confirm("解散这个工作空间？里面的工作流会回到首页的「未分类」，工作流本身不会被删除。")) return;
  try {
    await api(`/api/groups/${state.groupId}`, { method: "DELETE" });
    toast("已解散，工作流已回到首页");
    location.hash = "#/";
  } catch (e) {
    toast(e.message, true);
  }
}

async function createFission(name) {
  const video = $("#fisVideo").files[0];
  if (!video) return toast("先选一个原视频（发给 AI 分析）", true);
  const masked = $("#fisMasked").files[0];
  if (!masked) return toast("还要选打码视频（上传到即创的那个）", true);
  const instruction = $("#fisInstr").value.trim();
  if (!instruction) return toast("先写指令", true);
  const count = Math.max(1, Math.min(30, parseInt($("#fisCount").value || "5", 10)));
  const fd = new FormData();
  fd.append("video", video);
  fd.append("masked", masked);
  const product = $("#fisProduct").files[0];
  if (product) fd.append("product", product);
  fd.append("name", name);
  fd.append("instruction", instruction);
  fd.append("extra_note", $("#fisExtraNote").value.trim());
  fd.append("count", String(count));
  fd.append("group", state.groupId && state.groupId !== "ungrouped" ? state.groupId : "");
  const btn = $("#newCreate");
  btn.disabled = true;
  btn.textContent = "创建中…";
  try {
    const res = await api("/api/fission", { method: "POST", body: fd });
    $("#newModal").classList.add("hidden");
    toast(`已创建「${res.name}」，共 ${res.total} 条；进入详情页点「生成提示词」开始`);
    if (state.groupId) state.backHash = `#/g/${state.groupId}`;
    location.hash = `#/w/${res.id}`;
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "创建";
  }
}

function homeHTML() {
  return `
  <section class="home">
    <div class="home-head">
      <h1>工作空间</h1>
      <div class="spacer"></div>
      <div class="search-wrap">
        <input id="searchInput" placeholder="搜索工作空间" value="${esc(state.keyword)}" autocomplete="off">
      </div>
      <button class="btn primary" data-act="new-workspace">新建工作空间</button>
    </div>
    <div class="cards" id="cards"></div>
  </section>`;
}

function projectCardHTML(it) {
  const typeName = it.fission ? "视频裂变" : (it.type === "video" ? "视频工作流" : "图片工作流");
  const p = it.progress || { total: 0, done: 0, failed: 0 };
  const status = it.running
    ? `<span class="chip run">运行中</span>`
    : (p.total && p.done === p.total ? `<span class="chip done">已完成</span>` : `<span class="chip">未开始</span>`);
  return `
      <a class="card" href="#/w/${esc(it.id)}" data-open="${esc(it.id)}">
        <div class="card-top">
          <p class="card-name">${esc(it.name)}</p>
          ${status}
        </div>
        <span class="tag">${typeName}</span>
        <div class="card-meta">
          <span>素材 ${p.total} 个</span>
          <span>完成 ${p.done}${p.failed ? ` · 失败 ${p.failed}` : ""}</span>
          <span>用量 ${fmtNum(it.usage.total_tokens)} tokens</span>
        </div>
      </a>`;
}

function groupCardHTML(g) {
  return `
      <a class="card group-card" href="#/g/${esc(g.id)}">
        <div class="card-top">
          <p class="card-name">${esc(g.name)}</p>
          <span class="chip">${g.count} 个工作流</span>
        </div>
        <span class="tag">工作空间</span>
        <div class="card-meta"><span>点击进入，在里面新建工作流</span></div>
      </a>`;
}

function renderHome() {
  if (!$("#cards")) {
    $("#app").innerHTML = homeHTML();
    bindHome();
  }
  const kw = state.keyword.trim().toLowerCase();
  const groups = state.groups.filter((g) => !kw || (g.name || "").toLowerCase().includes(kw));
  const ungrouped = state.list.filter((it) => !it.group);

  const cards = $("#cards");
  const html = groups.map(groupCardHTML);
  if (ungrouped.length && (!kw || "未分类".includes(kw))) {
    html.push(groupCardHTML({ id: "ungrouped", name: "未分类", count: ungrouped.length }));
  }
  if (!html.length) {
    cards.innerHTML = `<div class="empty" style="grid-column:1/-1">
      ${state.groups.length || state.list.length ? "没有匹配的工作空间" : "还没有工作空间，点右上角「新建工作空间」开始"}
    </div>`;
    return;
  }

  cards.innerHTML = html.join("");
}

function wfFilterChip(value, label, count) {
  return `<button class="filter-chip${state.wfFilter === value ? " active" : ""}" data-wf-type="${value}">${label} ${count}</button>`;
}

function renderGroup(g) {
  const all = g.items || [];
  const counts = {
    all: all.length,
    image: all.filter((it) => !it.fission && it.type === "image").length,
    video: all.filter((it) => !it.fission && it.type === "video").length,
    fission: all.filter((it) => it.fission).length,
  };
  const items = all.filter((it) => {
    if (!state.wfFilter) return true;
    if (state.wfFilter === "fission") return !!it.fission;
    return !it.fission && it.type === state.wfFilter;
  });
  $("#app").innerHTML = `
  <section class="home">
    <div class="detail-head"><a class="back" href="#/">← 返回工作空间列表</a></div>
    <div class="home-head">
      <h1>${esc(g.name)}</h1>
      <span class="hint">${all.length} 个工作流</span>
      <div class="spacer"></div>
      ${g.id === "ungrouped" ? "" : `<button class="btn small" data-act="rename-group">重命名</button>`}
      <button class="btn primary" data-act="new-wf">新建工作流</button>
      ${g.id === "ungrouped" ? "" : `<button class="btn small danger" data-act="dissolve-group">解散工作空间</button>`}
    </div>
    <div class="filters">
      ${wfFilterChip("", "全部", counts.all)}
      ${wfFilterChip("image", "图片工作流", counts.image)}
      ${wfFilterChip("video", "视频工作流", counts.video)}
      ${wfFilterChip("fission", "视频裂变", counts.fission)}
    </div>
    <div class="cards" id="groupCards"></div>
  </section>`;
  const box = $("#groupCards");
  if (!items.length) {
    box.innerHTML = `<div class="empty" style="grid-column:1/-1">
      ${all.length ? "没有匹配的工作流" : "这个工作空间还没有工作流，点右上角「新建工作流」开始"}
    </div>`;
    return;
  }
  box.innerHTML = items.map(projectCardHTML).join("");
}

function bindHome() {
  const input = $("#searchInput");
  if (!input) return;
  input.addEventListener("input", () => {
    state.keyword = input.value;
    renderHome();
    const again = $("#searchInput");
    if (again) { again.focus(); again.setSelectionRange(again.value.length, again.value.length); }
  });
}

/* ---------------------------------------------------------------- 新建 */

function openNewModal() {
  $("#newName").value = "";
  state.newType = "video";
  state.newShoot = "none";
  $("#fisVideo").value = "";
  $("#fisMasked").value = "";
  $("#fisProduct").value = "";
  $("#fisInstr").value = "";
  $("#fisExtraNote").value = "";
  $("#fisCount").value = 5;
  $$("#newType button").forEach((b) => b.classList.toggle("active", b.dataset.type === "video"));
  $$("#newShoot button").forEach((b) => b.classList.toggle("active", b.dataset.shoot === "none"));
  $("#newShootField").classList.remove("hidden");
  $("#newFissionFields").classList.add("hidden");
  $("#newModal").classList.remove("hidden");
  setTimeout(() => $("#newName").focus(), 30);
}

async function createWorkflow() {
  const name = $("#newName").value.trim();
  if (!name) { toast("先写个工作流名字", true); return; }
  const group = state.groupId && state.groupId !== "ungrouped" ? state.groupId : "";
  try {
    const res = await api("/api/workflows", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, type: state.newType, group, shoot: state.newType === "video" ? state.newShoot : "none" }),
    });
    $("#newModal").classList.add("hidden");
    if (res.renamed) toast(`名字里有特殊字符或重名，已存为「${res.name}」`);
    if (state.groupId) state.backHash = `#/g/${state.groupId}`;
    location.hash = `#/w/${res.id}`;
  } catch (e) {
    toast(e.message, true);
  }
}

/* ---------------------------------------------------------------- 详情 */

async function loadDetail(id) {
  $("#app").innerHTML = `<div class="empty">加载中…</div>`;
  try {
    const wf = await api(`/api/workflows/${id}`);
    if (state.wfId !== id) return;
    state.wf = wf;
    renderDetail(wf);
    if (wf.running || isSubmitting(wf)) startPoll(id);
  } catch (e) {
    $("#app").innerHTML = `<div class="empty">加载失败：${esc(e.message)}<br><br><a class="btn" href="#/">返回首页</a></div>`;
  }
}

function detailHTML(wf) {
  const isVideo = wf.type === "video";
  const person = isVideo && (wf.shoot || "none") === "person";
  const fis = wf.fission || null;
  const typeName = fis ? "视频裂变" : (isVideo ? "视频工作流" : "图片工作流");
  const accept = isVideo ? "video/*" : "image/*";
  const dropText = isVideo ? "把视频拖到这里，或点击选择（可多选）" : "把场景图拖到这里，或点击选择（可多选）";
  const foldable = (title, hint, inner) => fis
    ? `<details class="panel fold"><summary><span class="fold-title">${title}</span>${hint ? tip(hint) : ""}</summary><div class="fold-body">${inner}</div></details>`
    : `<section class="panel"><div class="panel-head"><h2>${title}</h2>${hint ? tip(hint) : ""}</div>${inner}</section>`;

  return `
  <div class="detail">
    <div class="detail-head">
      <a class="back" href="${state.backHash || "#/"}">← 返回${state.backHash ? "工作空间" : "工作空间列表"}</a>
      <div class="title-row">
        <h1>${esc(wf.name)}</h1>
        <span class="tag">${typeName}</span>
        <div class="spacer"></div>
        ${fis ? `<button class="btn small primary" data-act="extend-fission" ${wf.running ? "disabled" : ""} title="已有的提示词不用重跑，只新增并生成追加的条目">追加裂变</button>` : ""}
        <button class="btn small" data-act="rename-wf">改名</button>
        <button class="btn small danger" data-act="del-wf">删除项目</button>
      </div>
      <div class="path-row top-path">
        <code class="path" id="localPath"></code>
        <button class="btn small" data-act="copy-path">复制路径</button>
        <button class="btn small" data-act="open-folder" data-sub="">打开文件夹</button>
      </div>
    </div>

    <section class="panel">
      <div class="panel-head">
        <h2>${fis ? "裂变素材" : (isVideo ? "视频上传区" : "图片上传区")}</h2>
        ${isVideo && !fis ? `<div class="seg" id="shootSeg">
          <button data-shoot="none" class="${person ? "" : "active"}">无人出镜</button>
          <button data-shoot="person" class="${person ? "active" : ""}">有人出镜</button>
        </div>` : ""}
        ${fis ? tip("原视频只发给 AI 分析，上传到即创的是打码视频，不能在这里更换") : (person ? tip("原视频只给 AI 参考表情，上传到即创的是打码视频") : tip("原文件不会被改动，这里用的是复制件"))}
      </div>
      ${fis ? `
      <div class="pair-row">
        <div class="dropzone small" style="cursor:default">原视频（给 AI 分析）：${esc(fis.video_name || fis.video || "")}</div>
        <div class="dropzone small" style="cursor:default">打码视频（上传到即创）：${esc(fis.masked_name || fis.masked || "")}</div>
      </div>` : (person ? `
      <div class="pair-row">
        <div class="dropzone small" id="origDrop">选择原视频（可多选，给 AI 参考表情）
          <input type="file" id="origInput" multiple accept="${accept}">
        </div>
        <div class="dropzone small" id="maskDrop">选择打码视频（数量、顺序要和原视频一致）
          <input type="file" id="maskInput" multiple accept="${accept}">
        </div>
      </div>
      <div class="pick-bar">
        <span class="hint" id="pairHint">原视频 0 个 / 打码视频 0 个，数量一致后才能上传</span>
        <button class="btn small primary" id="pairBtn" disabled>成对上传（0 对）</button>
      </div>` : `
      <div class="dropzone" id="assetDrop">${dropText}
        <input type="file" id="assetInput" multiple accept="${accept}">
      </div>`)}
      <div class="pick-bar">
        <label><input type="checkbox" id="pickAll"> 全选</label>
        <span class="hint">已选 <strong id="pickCount">0</strong> 条</span>${tip("点「重新生成选中提示词」会覆盖这些条目的旧提示词（不改文件名）")}
        <button class="btn small" id="delPickedBtn" disabled>删除选中（0）</button>
      </div>
      <ul class="filelist" id="assetList"></ul>
    </section>

    <section class="panel">
      <div class="panel-head">
        <h2>产品图上传区</h2>
        ${tip("只传 1 张，所有素材共用（第二阶段给即创用）")}
      </div>
      <div class="product-row">
        <div class="product-preview" id="productPreview"></div>
        <div class="dropzone small" id="productDrop">拖入 1 张产品图，或点击选择
          <input type="file" id="productInput" accept="image/*">
        </div>
        <button class="btn small" id="productDel" hidden>删除产品图</button>
      </div>
      <div class="order-row">编号 <input type="number" min="1" step="1" class="img-order-input" data-kind="product" id="productOrder"></div>
    </section>

    <section class="panel">
      <div class="panel-head">
        <h2>背景音乐 / 配音（可选）</h2>
        ${tip("只传 1 个 mp3，所有素材共用；提交即创时和其他素材一起上传")}
      </div>
      <div class="product-row">
        <div class="product-preview" id="audioPreview"></div>
        <div class="dropzone small" id="audioDrop">拖入 1 个 MP3，或点击选择
          <input type="file" id="audioInput" accept="audio/*,.mp3,.wav,.m4a">
        </div>
        <button class="btn small" id="audioDel" hidden>删除音频</button>
      </div>
      <div class="order-row">编号 <input type="number" min="1" step="1" class="img-order-input" data-kind="audio" id="audioOrder"></div>
    </section>

    ${foldable("参考素材上传区", "选配，点开可传图片或视频；每个自己填编号和用途，同编号每次随机抽 1 个", `
      <div class="dropzone small" id="refDrop">拖入参考图 / 参考视频（可多个），或点击选择
        <input type="file" id="refInput" multiple accept="image/*,video/*">
      </div>
      <div class="ref-grid" id="refList"></div>
    `)}

    ${foldable("人物三视图", "选配，点开可传多张；每次提交随机挑 1 张和视频一起传给即创", `
      <div class="dropzone small" id="viewDrop">拖入人物三视图（可多张），或点击选择
        <input type="file" id="viewInput" multiple accept="image/*">
      </div>
      <div class="view-grid" id="viewList"></div>
      <div class="order-row">编号 <input type="number" min="1" step="1" class="img-order-input" data-kind="views" id="viewsOrder"></div>
    `)}

    <section class="panel">
      <div class="panel-head">
        <h2>指令区</h2>
      </div>
      <div class="dropzone small" id="instrDrop"><span class="dz-label">拖入指令文档，或点击选择</span>
        <input type="file" id="instrInput" accept=".txt,.md,.markdown,.docx">
      </div>
      <div class="hint" id="instrFileHint"></div>
      <div class="hint" id="pairTableHint"></div>
      <textarea id="instruction" class="instr-preview" placeholder="可直接把指令文字复制粘贴到这里（也可拖入 md/txt/docx 文件）">${esc(wf.instruction || "")}</textarea>
      <div class="instr-tools">
        <button class="btn small" data-act="instr-history">指令历史${Number(wf.instruction_history_count || 0) ? `（${wf.instruction_history_count} 版）` : ""}</button>
      </div>
      <label class="field">
        <span>补充意见（选填）</span>
        <textarea id="extraNote" class="instr-preview" placeholder="改了这里要点「保存补充意见」，或在重新生成 / 重新运行前会自动保存；已生成的提示词不会跟着变，重新生成才生效">${esc(wf.extra_note || "")}</textarea>
      </label>
      <div class="instr-tools">
        <button class="btn small" data-act="save-extra-note">保存补充意见</button>
        ${tip("会和指令一起发给 AI，优先级高于指令；两者冲突时以补充意见为准")}
      </div>
    </section>

    ${foldable("知识库", "选配，只收 txt / md；内容会作为参考资料一起发给 AI", `
      <div class="dropzone small" id="kbDrop">拖入 txt / md 文件，或点击选择
        <input type="file" id="kbInput" multiple accept=".txt,.md">
      </div>
      <ul class="filelist" id="kbList"></ul>
    `)}

    <section class="panel" id="progressBox"></section>

    <section class="panel">
      <div class="panel-head">
        <h2>结果</h2>
        <span class="hint" id="usageText"></span>
      </div>
      <div class="results" id="results"></div>
    </section>
  </div>`;
}

const PAIR_HEAD_RE = /^#{1,6}\s*表\s*[:：]\s*(.+?)\s*$/;
const PAIR_BRACKET_HEAD_RE = /^【([^】]{1,20}表)】$/;
const PAIR_ROW_RE = /^(?:[-*+]\s*|\d+[.、)]\s*)?【([^】]+)】/;
const PAIR_MD_SEP_RE = /^:?-{2,}:?$/;
const PAIR_INDEX_HEADERS = ["编号", "序号"];

// 与后端 parse_fission_md 保持一致：识别「##表：」/「【搭配表】」，
// 并支持 markdown 管道表和复制成一格一行的表格，返回每张表的行数
function pairIsTableLine(s) {
  return s.startsWith("|") || PAIR_ROW_RE.test(s) || PAIR_INDEX_HEADERS.includes(s);
}

function pairCollectBlock(lines, i) {
  const block = [];
  const n = lines.length;
  let started = false; // 是否已遇到表格本体（表头后可能先隔一段说明文字）
  while (i < n) {
    const s = lines[i].trim();
    if (PAIR_HEAD_RE.test(s) || PAIR_BRACKET_HEAD_RE.test(s)) break;
    if (!started) {
      if (pairIsTableLine(s)) started = true;
      else if (s === "") { i++; continue; }
      else { block.push(lines[i]); i++; continue; }
    }
    if (s === "") {
      let j = i + 1;
      while (j < n && lines[j].trim() === "") j++;
      if (j < n && pairIsTableLine(lines[j].trim())) { i = j; continue; }
      break;
    }
    block.push(lines[i]);
    i++;
  }
  return [block, i];
}

function pairPipeRows(block) {
  let cols = null;
  let max = 0;
  for (const raw of block) {
    const s = raw.trim();
    if (!s.startsWith("|")) continue;
    const cells = s.replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
    if (!cells.length || cells.every((c) => !c || PAIR_MD_SEP_RE.test(c))) continue;
    const first = cells[0];
    if (cols === null) {
      if (PAIR_INDEX_HEADERS.includes(first)) cols = cells.slice(1);
      continue;
    }
    if (!/^\d+$/.test(first)) continue;
    max = Math.max(max, parseInt(first, 10));
  }
  return max;
}

function pairListRows(block) {
  const idx = block.findIndex((raw) => PAIR_INDEX_HEADERS.includes(raw.trim()));
  if (idx < 0) return 0;
  const cols = [];
  let j = idx + 1;
  while (j < block.length && !/^\d+$/.test(block[j].trim())) {
    const name = block[j].trim();
    if (name) cols.push(name);
    j++;
  }
  if (!cols.length || j >= block.length) return 0;
  let max = 0;
  let k = j;
  while (k < block.length) {
    const first = block[k].trim();
    if (!/^\d+$/.test(first)) break;
    max = Math.max(max, parseInt(first, 10));
    k += 1 + cols.length;
  }
  return max;
}

function pairBracketRows(block) {
  let max = 0;
  for (const raw of block) {
    const mr = PAIR_ROW_RE.exec(raw.trim());
    if (!mr) continue;
    const mn = /^(.*?)(\d{2})$/.exec(mr[1]);
    if (mn) max = Math.max(max, parseInt(mn[2], 10));
  }
  return max;
}

function parsePairTables(md) {
  const lines = String(md || "").split(/\r?\n/);
  const tables = [];
  let i = 0;
  while (i < lines.length) {
    const s = lines[i].trim();
    const mh = PAIR_HEAD_RE.exec(s);
    const mb = PAIR_BRACKET_HEAD_RE.exec(s);
    const name = mh ? mh[1].trim() : (mb ? mb[1].trim() : null);
    if (name !== null) {
      i++;
      const [block, next] = pairCollectBlock(lines, i);
      i = next;
      let rows = 0;
      if (block.some((x) => x.trim().startsWith("|"))) rows = pairPipeRows(block);
      if (!rows) rows = pairListRows(block);
      if (!rows) rows = pairBracketRows(block);
      tables.push({ name, rows });
      continue;
    }
    i++;
  }
  return tables.filter((t) => t.rows > 0);
}

function updatePairTableHint() {
  const el = $("#pairTableHint");
  if (!el) return;
  const src = $("#instruction") ? $("#instruction").value : (state.wf && state.wf.instruction) || "";
  const tables = parsePairTables(src);
  if (!tables.length) { el.textContent = ""; return; }
  const rows = Math.min(...tables.map((t) => t.rows));
  el.textContent = tables.length > 1
    ? `检测到搭配表：共${rows}行（${tables.length}张表，按最少行循环）`
    : `检测到搭配表：共${rows}行`;
}

function updateInstrFileHint(wf) {
  const el = $("#instrFileHint");
  if (!el) return;
  const zone = $("#instrDrop");
  const label = zone ? zone.querySelector(".dz-label") : null;
  const name = (wf && wf.instruction_file) || "";
  const text = (wf && wf.instruction) || "";
  const chars = text.length;
  const ta = $("#instruction");
  if (ta && ta.value !== text) ta.value = text;
  if (name) {
    el.textContent = `当前文档：${name}（${chars} 字）`;
    if (label) label.textContent = `已载入「${name}」（${chars} 字）｜可重新拖入、点击或直接粘贴替换`;
  } else {
    el.textContent = chars ? `当前指令：已载入（${chars} 字）` : "还没有上传指令文档";
    if (label) label.textContent = "拖入指令文档，或点击选择";
  }
  if (zone) zone.classList.toggle("loaded", !!(name || chars));
}

function renderDetail(wf) {
  $("#app").innerHTML = detailHTML(wf);
  bindDetail(wf);
  updateInstrFileHint(wf);
  updatePairTableHint();
  updateDynamic(wf);
  updateProduct(wf);
  updateViews(wf);
  updateRef(wf);
  updateAudio(wf);
}

function bindDetail(wf) {
  const id = wf.id;

  const assetDrop = $("#assetDrop");
  const assetInput = $("#assetInput");
  bindDrop(assetDrop, assetInput, (files) => uploadAssets(id, files));

  const shootSeg = $("#shootSeg");
  if (shootSeg) {
    shootSeg.addEventListener("click", async (e) => {
      const b = e.target.closest("button[data-shoot]");
      if (!b || b.classList.contains("active")) return;
      try {
        await api(`/api/workflows/${id}/shoot`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ shoot: b.dataset.shoot }),
        });
        const nwf = await api(`/api/workflows/${id}`);
        state.wf = nwf;
        renderDetail(nwf);
        toast(b.dataset.shoot === "person"
          ? "已切换为有人出镜：原视频和打码视频要成对上传"
          : "已切换为无人出镜：只上传原视频");
      } catch (err) {
        toast(err.message, true);
      }
    });
  }

  const origDrop = $("#origDrop");
  const origInput = $("#origInput");
  if (origDrop && origInput) {
    let pairOrig = [];
    let pairMask = [];
    const refreshPair = () => {
      const n = pairOrig.length;
      const m = pairMask.length;
      const btn = $("#pairBtn");
      const hint = $("#pairHint");
      if (!btn || !hint) return;
      hint.textContent = `原视频 ${n} 个 / 打码视频 ${m} 个${n === m && n > 0 ? "，可以上传" : "，数量一致后才能上传"}`;
      btn.textContent = `成对上传（${Math.min(n, m)} 对）`;
      btn.disabled = !(n > 0 && n === m);
    };
    bindDrop(origDrop, origInput, (files) => { pairOrig = files; refreshPair(); });
    bindDrop($("#maskDrop"), $("#maskInput"), (files) => { pairMask = files; refreshPair(); });
    $("#pairBtn").addEventListener("click", () => uploadAssetPairs(id, pairOrig, pairMask));
  }

  const productDrop = $("#productDrop");
  const productInput = $("#productInput");
  bindDrop(productDrop, productInput, (files) => uploadProduct(id, files[0]));

  const audioDrop = $("#audioDrop");
  const audioInput = $("#audioInput");
  bindDrop(audioDrop, audioInput, (files) => uploadAudio(id, files[0]));

  const refDrop = $("#refDrop");
  const refInput = $("#refInput");
  bindDrop(refDrop, refInput, (files) => uploadRefs(id, files));
  const refList = $("#refList");
  if (refList) {
    refList.addEventListener("change", (e) => {
      const ord = e.target.closest(".ref-order-input");
      if (ord) return saveRefOrder(ord.dataset.refId, ord.value);
      const inp = e.target.closest(".ref-note");
      if (inp) saveRefNote(inp.dataset.refId, inp.value);
    });
  }
  $$(".img-order-input").forEach((inp) => {
    inp.addEventListener("change", () => saveImageOrder(inp.dataset.kind, inp.value));
  });

  const viewDrop = $("#viewDrop");
  const viewInput = $("#viewInput");
  bindDrop(viewDrop, viewInput, (files) => uploadViews(id, files));

  const kbDrop = $("#kbDrop");
  const kbInput = $("#kbInput");
  bindDrop(kbDrop, kbInput, (files) => uploadKnowledge(id, files));

  const instrDrop = $("#instrDrop");
  const instrInput = $("#instrInput");
  bindDrop(instrDrop, instrInput, (files) => uploadInstructionFile(id, files));

  const instrTa = $("#instruction");
  if (instrTa) {
    let timer = null;
    const syncHint = () => {
      const view = Object.assign({}, state.wf || {}, { instruction: instrTa.value });
      updateInstrFileHint(view);
      updatePairTableHint();
    };
    instrTa.addEventListener("input", () => {
      syncHint();
      clearTimeout(timer);
      timer = setTimeout(() => saveInstruction(true), 1000);
    });
    instrTa.addEventListener("paste", (e) => {
      const text = (e.clipboardData && e.clipboardData.getData("text/plain")) || "";
      if (!text.trim()) return;
      e.preventDefault();
      instrTa.value = text;
      syncHint();
      clearTimeout(timer);
      saveInstruction(true);
    });
    instrTa.addEventListener("blur", () => {
      clearTimeout(timer);
      saveInstruction(true);
    });
  }
}

function bindDrop(zone, input, handler) {
  if (!zone || !input) return;
  zone.addEventListener("click", () => input.click());
  ["dragenter", "dragover"].forEach((ev) =>
    zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) =>
    zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.remove("over"); }));
  zone.addEventListener("drop", (e) => {
    const files = Array.from(e.dataTransfer.files || []);
    if (files.length) handler(files);
  });
  input.addEventListener("change", () => {
    const files = Array.from(input.files || []);
    input.value = "";
    if (files.length) handler(files);
  });
}

/* 拖到上传区域以外时，阻止浏览器直接打开文件（否则看起来像“拖进去没反应”） */
["dragover", "drop"].forEach((ev) =>
  document.addEventListener(ev, (e) => {
    if (e.target && e.target.closest && e.target.closest(".dropzone")) return;
    e.preventDefault();
    if (ev === "drop") toast("请把文件拖到对应的上传区域", true);
  }));

/* 指令区支持直接 Ctrl+V：焦点在指令文本框时按原生粘贴处理；
   在页面其他地方粘贴 md/txt/docx 文件时，直接写入指令区 */
document.addEventListener("paste", (e) => {
  if (!state.wfId || !$("#instrDrop")) return;
  const active = document.activeElement;
  const editing = active && (
    active.tagName === "INPUT" ||
    active.tagName === "TEXTAREA" ||
    active.isContentEditable
  );
  if (editing) return;
  const dt = e.clipboardData;
  if (!dt) return;
  const docFile = Array.from(dt.files || [])
    .find((f) => /\.(txt|md|markdown|docx)$/i.test(f.name || ""));
  if (docFile) {
    e.preventDefault();
    uploadInstructionFile(state.wfId, [docFile]);
  }
});

function submitChip(status) {
  if (status === "提交中") return `<span class="chip run">提交中</span>`;
  if (status === "已排队") return `<span class="chip done">已排队</span>`;
  if (status === "失败") return `<span class="chip fail">失败</span>`;
  return `<span class="chip">待提交</span>`;
}

function submitListHTML(wf) {
  if (!wf.assets.length) return `<div class="hint">还没有素材</div>`;
  return wf.assets.map((a) => {
    const st = a.submit_status || "待提交";
    const ready = a.status === "done" && (a.prompt || "").trim();
    const cls = st === "提交中" ? "running" : (st === "已排队" ? "settled" : (st === "失败" ? "fail" : ""));
    const reason = a.submit_error || a.trial_error || "";
    const shots = [];
    if (a.submit_shot) {
      shots.push(`<a class="shot-link" href="/api/workflows/${wf.id}/shot/${encodeURIComponent(a.submit_shot)}" target="_blank">提交截图</a>`);
    }
    if (a.trial_shot) {
      shots.push(`<a class="shot-link" href="/api/workflows/${wf.id}/shot/${encodeURIComponent(a.trial_shot)}" target="_blank">试运行截图</a>`);
    }
    const resetBtn = (st === "失败" || st === "已排队")
      ? `<button class="btn small" data-act="reset-submit" data-aid="${esc(a.id)}">重置为待提交</button>`
      : "";
    const replaceBtn = (st === "失败" && wf.type === "video")
      ? `<button class="btn small" data-act="replace-video" data-aid="${esc(a.id)}">替换视频</button>`
      : "";
    const selectable = ready && st === "待提交";
    const pick = selectable
      ? `<label class="submit-pick"><input type="checkbox" class="submit-pick-box" data-aid="${esc(a.id)}" ${state.submitPicked.has(a.id) ? "checked" : ""}></label>`
      : `<span class="submit-pick"></span>`;
    return `<div class="submit-item ${cls}">
      ${pick}
      <span class="submit-name">${esc(a.short_name || a.original_name || "")}</span>
      ${a.pair_use ? `<span class="hint">本条用：${esc(a.pair_use)}</span>` : ""}
      ${submitChip(st)}
      ${st === "提交中" && a.submit_step ? `<span class="hint">${esc(a.submit_step)}</span>` : ""}
      ${st === "已排队" && (a.submit_task || a.submit_step) ? `<span class="hint">${esc(a.submit_task || a.submit_step)}</span>` : ""}
      ${a.submit_duration ? `<span class="hint">${a.submit_duration} 秒</span>` : ""}
      ${ready ? "" : `<span class="hint">第一步没完成，不参与提交</span>`}
      ${reason ? `<div class="err">${esc(reason)}</div>` : ""}
      ${a.failed_file ? `<span class="hint">失败视频已另存到「生成失败」：${esc(a.failed_file)}</span>` : ""}
      <div class="submit-actions">${replaceBtn}${shots.join("")}${resetBtn}</div>
    </div>`;
  }).join("");
}

function progressHTML(wf) {
  const p = wf.progress || { total: 0, done: 0, failed: 0 };
  const pct = p.total ? Math.round((p.done / p.total) * 100) : 0;
  const running = !!wf.running;
  const step1Chip = running
    ? `<span class="chip run">进行中</span>`
    : (p.total && p.done === p.total ? `<span class="chip done">已完成</span>` : `<span class="chip">未开始</span>`);

  const q = wf.submit_queue || {};
  const sp = wf.submit_progress || {};
  const pendingCount = wf.assets.filter(
    (a) => a.status === "done" && (a.prompt || "").trim() && (a.submit_status || "待提交") === "待提交"
  ).length;
  const anyRunning = !!q.running || sp.running > 0;
  const queuedCount = wf.assets.filter((a) => a.submit_status === "已排队").length;
  let step2Chip = `<span class="chip">未开始</span>`;
  if (anyRunning) step2Chip = `<span class="chip run">进行中</span>`;
  else if (sp.eligible && sp.queued >= sp.eligible) step2Chip = `<span class="chip done">已完成</span>`;
  else if (sp.queued > 0) step2Chip = `<span class="chip done">部分已提交</span>`;

  const paused = q.paused ? `<div class="err">${esc(q.paused)}</div>` : "";
  const fis = wf.fission || null;
  const fisLine = fis
    ? `<div class="hint">裂变：${esc(fis.step || "准备中")}${fis.total ? ` · 已出 ${p.done} / ${fis.total} 条` : ""}</div>`
    : "";
  const current = q.current
    ? `<div class="hint">正在提交：${esc(q.current.project)} · ${esc(q.current.asset)} · 步骤：${esc(q.current.stage || "准备中")}${q.current.trial ? "（试运行，不点生成）" : ""}</div>`
    : "";

  return `
    <div class="panel-head">
      <h2>进度区</h2>
    </div>
    <div class="step">
      <div class="step-title">
        <strong>第一步 · 提示词生成</strong>
        ${step1Chip}
        ${fis && !wf.running && p.done === 0 ? `<button class="btn small primary" data-act="run-fission">生成提示词</button>` : ""}
        ${fis && !wf.running ? `<button class="btn small" data-act="extend-fission">追加裂变</button>` : ""}
      </div>
      <div class="bar"><div class="bar-fill" style="width:${pct}%"></div></div>
      <div class="step-meta">已完成 ${p.done} / ${p.total}${p.failed ? ` · 失败 ${p.failed}` : ""}</div>
      ${fisLine}
    </div>
    <div class="step">
      <div class="step-title">
        <strong>第二步 · 提交到即创</strong>
        ${step2Chip}
      </div>
      <div class="step-meta">只有第一步已完成的条目能提交；所有项目共用一条队列，同一时间只提交一条。</div>
      ${wf.auto_submit ? `<div class="hint">已开启自动衔接：第一步全部完成后会自动提交到这里，不用再点。</div>` : ""}
      ${current}
      ${paused}
      <div class="pick-bar">
        <label><input type="checkbox" id="submitPickAll" ${submitAllChecked(wf) ? "checked" : ""}> 全选待提交</label>
        <span class="hint">已选 <strong>${state.submitPicked.size}</strong> 条</span>
      </div>
      <div class="submit-list">${submitListHTML(wf)}</div>
      <div class="run-row">
        <button class="btn" data-act="submit-trial" ${anyRunning || !pendingCount ? "disabled" : ""}>试运行 1 条（不点生成）</button>
        <button class="btn primary" data-act="submit-run" ${anyRunning || !pendingCount || !state.submitPicked.size ? "disabled" : ""}>开始提交（${state.submitPicked.size}）</button>
        <button class="btn" data-act="submit-stop" ${anyRunning || q.waiting ? "" : "disabled"}>停止队列</button>
        <button class="btn" data-act="reset-all-submit" ${anyRunning || !queuedCount ? "disabled" : ""}>全部重置为待提交（${queuedCount}）</button>
      </div>
      <div class="step-meta">状态：待提交 ${sp.pending || 0} · 已排队 ${sp.queued || 0} · 失败 ${sp.failed || 0}。失败不会自动重试，先到即创确认没有再点「重置为待提交」。</div>
      ${wf.type === "video" && sp.failed ? `<div class="run-row">
        <button class="btn small" data-act="open-folder" data-sub="生成失败">打开失败视频文件夹（${sp.failed}）</button>
        ${tip("失败的视频已复制到这里，改小后在对应条目点「替换视频」")}
      </div>` : ""}
    </div>
    <div class="run-row">
      <button class="btn primary" data-act="run" ${running || !p.total || p.done === p.total ? "disabled" : ""}>
        ${running ? "运行中，请稍候" : "开始生成提示词"}
      </button>
      <button class="btn" data-act="regen-all" ${running || !p.total ? "disabled" : ""}>重新生成第一步</button>
      <button class="btn" data-act="regen-picked" ${running || !state.picked.size ? "disabled" : ""}>重新生成选中提示词（${state.picked.size}）</button>
      ${tip("重新生成只换提示词，不改文件名，旧的会被覆盖。")}
    </div>`;
}

function pickableAssets(wf) {
  return wf.assets.filter((a) => !["uploading", "naming", "renaming", "prompting"].includes(a.status));
}

function pickAllState(wf) {
  const list = pickableAssets(wf);
  return list.length && list.every((a) => state.picked.has(a.id)) ? "checked" : "";
}

function assetListHTML(wf) {
  if (!wf.assets.length) return `<li><span class="hint">还没有素材</span></li>`;
  const live = new Set(wf.assets.map((a) => a.id));
  for (const id of Array.from(state.picked)) if (!live.has(id)) state.picked.delete(id);
  return wf.assets.map((a, i) => {
    const name = a.short_name || a.original_name;
    const busy = ["uploading", "naming", "renaming", "prompting"].includes(a.status);
    return `<li>
      <input type="checkbox" class="pick" data-aid="${esc(a.id)}" ${state.picked.has(a.id) ? "checked" : ""} ${busy ? "disabled" : ""}>
      <span class="fname">${esc(name)}${a.short_name ? `<span class="hint"> ← 原：${esc(a.original_name)}</span>` : ""}</span>
      ${a.pair_use ? `<span class="hint">本条用：${esc(a.pair_use)}</span>` : ""}
      <span class="fsize">${fmtBytes(a.size)}</span>
      <span class="chip ${chipClass(a.status)}">${STATUS_TEXT[a.status] || a.status}</span>
      <button class="btn small" data-act="regen-asset" data-aid="${esc(a.id)}" ${busy ? "disabled" : ""}>重出提示词</button>
      <button class="btn small" data-act="del-asset" data-aid="${esc(a.id)}" ${busy ? "disabled" : ""}>移除</button>
    </li>`;
  }).join("");
}

function kbListHTML(wf) {
  if (!wf.knowledge.length) return `<li><span class="hint">还没有知识库文件</span></li>`;
  return wf.knowledge.map((k) => `<li>
    <span class="fname">${esc(k.filename)}</span>
    <span class="fsize">${fmtNum(k.chars)} 字</span>
    <button class="btn small" data-act="del-kb" data-kid="${esc(k.id)}">移除</button>
  </li>`).join("");
}

function resultsHTML(wf) {
  if (!wf.assets.length) {
    return `<div class="empty" style="padding:32px 16px">拖入素材、写好指令，点「开始生成提示词」</div>`;
  }
  return wf.assets.map((a) => {
    const usage = a.usage || { input_tokens: 0, output_tokens: 0 };
    const tokens = usage.input_tokens || usage.output_tokens
      ? `用量 ${fmtNum(usage.input_tokens + usage.output_tokens)} tokens`
      : "";
    const prompt = a.prompt || "";
    return `<div class="result" data-aid="${esc(a.id)}">
      <div class="result-head">
        <div>
          <div class="result-name">${esc(a.short_name || "（还没起名）")}</div>
          <div class="hint">原名：${esc(a.original_name)}</div>
        </div>
        <div class="result-right">
          ${tokens ? `<span class="hint">${tokens}</span>` : ""}
          <span class="chip ${chipClass(a.status)}">${STATUS_TEXT[a.status] || a.status}</span>
        </div>
      </div>
      ${a.error ? `<div class="err">${esc(a.error)}</div>` : ""}
      ${a.label_warning ? `<div class="err">${esc(a.label_warning)}</div>` : ""}
      <textarea data-prompt placeholder="${a.status === "done" ? "" : "生成后这里会出现提示词，可以直接改"}" ${a.status === "done" || a.prompt ? "" : "disabled"}>${esc(prompt)}</textarea>
      <div class="result-actions">
        <button class="btn small" data-act="zoom-prompt" data-aid="${esc(a.id)}" ${prompt ? "" : "disabled"}>放大看</button>
        <button class="btn small" data-act="copy-prompt" data-aid="${esc(a.id)}" ${prompt ? "" : "disabled"}>复制</button>
        <button class="btn small" data-act="save-prompt" data-aid="${esc(a.id)}" ${prompt ? "" : "disabled"}>保存</button>
        <span class="hint">${esc(a.step || "")}</span>
      </div>
    </div>`;
  }).join("");
}

function localHTML(wf) {
  const pathEl = $("#localPath");
  if (pathEl) pathEl.textContent = (wf.local && wf.local.root) || "";
}

function updateDynamic(wf) {
  const box = $("#progressBox");
  if (box) box.innerHTML = progressHTML(wf);

  localHTML(wf);

  const usage = wf.usage || { input_tokens: 0, output_tokens: 0, total_tokens: 0 };
  const usageText = $("#usageText");
  if (usageText) {
    usageText.textContent = `本批用量：输入 ${fmtNum(usage.input_tokens)} · 输出 ${fmtNum(usage.output_tokens)} · 合计 ${fmtNum(usage.total_tokens)} tokens`;
  }

  const al = $("#assetList");
  if (al) al.innerHTML = assetListHTML(wf);

  const pa = $("#pickAll");
  if (pa) pa.checked = !!pickAllState(wf);
  // 已排队/提交中的条目不该继续挂在提交勾选里
  const submittable = new Set(
    wf.assets.filter((a) => a.status === "done" && (a.prompt || "").trim()
      && (a.submit_status || "待提交") === "待提交").map((a) => a.id)
  );
  [...state.submitPicked].forEach((id) => {
    if (!submittable.has(id)) state.submitPicked.delete(id);
  });
  const spa = $("#submitPickAll");
  if (spa) spa.checked = submitAllChecked(wf);
  const pc = $("#pickCount");
  if (pc) pc.textContent = String(state.picked.size);
  const dp = $("#delPickedBtn");
  if (dp) {
    dp.textContent = `删除选中（${state.picked.size}）`;
    dp.disabled = state.running || !state.picked.size;
  }

  const kl = $("#kbList");
  if (kl) kl.innerHTML = kbListHTML(wf);

  const results = $("#results");
  if (results) {
    const active = document.activeElement;
    const typingInResults = active && results.contains(active) && active.tagName === "TEXTAREA";
    if (!typingInResults) results.innerHTML = resultsHTML(wf);
  }
}

function updateProduct(wf, bust = "") {
  const box = $("#productPreview");
  if (!box) return;
  const ord = $("#productOrder");
  if (ord) ord.value = wf.product_order || 1;
  const del = $("#productDel");
  if (wf.product_image) {
    const src = `/api/workflows/${wf.id}/product-image${bust ? `?v=${bust}` : ""}`;
    box.innerHTML = `<img src="${src}" alt="产品图">`;
    box.title = wf.product_image.filename || "";
    if (del) del.hidden = false;
  } else {
    box.textContent = "未上传（可选）";
    box.title = "";
    if (del) del.hidden = true;
  }
}

function updateAudio(wf, bust = "") {
  const box = $("#audioPreview");
  if (!box) return;
  const ord = $("#audioOrder");
  if (ord) ord.value = wf.audio_order || 3;
  const del = $("#audioDel");
  if (wf.audio) {
    box.textContent = wf.audio.filename || "";
    box.title = wf.audio.filename || "";
    if (del) del.hidden = false;
  } else {
    box.textContent = "未上传（可选）";
    box.title = "";
    if (del) del.hidden = true;
  }
}

function updateRef(wf, bust = "") {
  const box = $("#refList");
  if (!box) return;
  const active = document.activeElement;
  if (active && box.contains(active)) return;
  const refs = [...(wf.ref_images || [])].sort((a, b) => (a.order || 999) - (b.order || 999));
  if (!refs.length) {
    box.innerHTML = `<span class="hint">还没传参考素材（可选）。</span>`;
    return;
  }
  box.innerHTML = refs.map((r) => {
    const src = `/api/workflows/${wf.id}/ref-images/${encodeURIComponent(r.file)}${bust ? `?v=${bust}` : ""}`;
    const isVideo = /\.(mp4|mov|avi|mkv|flv|webm|m4v)$/i.test(r.file || "");
    const media = isVideo
      ? `<video src="${src}#t=0.1" muted preload="metadata" playsinline controls title="${esc(r.filename || "")}"></video><span class="ref-tag">视频</span>`
      : `<img src="${src}" alt="${esc(r.filename || "")}" title="${esc(r.filename || "")}">`;
    return `
    <div class="ref-card">
      ${media}
      <div class="ref-order"><span>${isVideo ? "视频" : "图"}</span><input type="number" min="1" step="1" class="ref-order-input" data-ref-id="${esc(r.id)}" value="${esc(r.order || 1)}"></div>
      <input class="ref-note" data-ref-id="${esc(r.id)}" placeholder="${isVideo ? "写这个视频的用途" : "写这张图的用途"}" value="${esc(r.note || "")}">
      <button class="btn small" data-del-ref="${esc(r.id)}">删除</button>
    </div>`;
  }).join("");
}

function updateViews(wf, bust = "") {
  const box = $("#viewList");
  if (!box) return;
  const ord = $("#viewsOrder");
  if (ord) ord.value = wf.views_order || 2;
  const views = wf.views || [];
  if (!views.length) {
    box.innerHTML = `<span class="hint">还没传三视图（可选）。传了之后每次提交随机挑 1 张。</span>`;
    return;
  }
  box.innerHTML = views.map((v) => `
    <div class="view-card">
      <img src="/api/workflows/${wf.id}/views/${encodeURIComponent(v.file)}${bust ? `?v=${bust}` : ""}" alt="${esc(v.filename || "")}" title="${esc(v.filename || "")}">
      <button class="btn small" data-del-view="${esc(v.file)}">删除</button>
    </div>`).join("");
}

/* ---------------------------------------------------------------- 轮询 */

function stopPoll() {
  if (state.poll) {
    clearInterval(state.poll);
    state.poll = null;
  }
  state.pollTicks = 0;
}

function isSubmitting(wf) {
  if (!wf) return false;
  if (wf.submit_queue && wf.submit_queue.running) return true;
  return (wf.assets || []).some((a) => a.submit_status === "提交中");
}

function startPoll(id) {
  stopPoll();
  state.poll = setInterval(async () => {
    if (state.wfId !== id) { stopPoll(); return; }
    state.pollTicks++;
    try {
      const wf = await api(`/api/workflows/${id}`);
      if (state.wfId !== id) { stopPoll(); return; }
      state.wf = wf;
      updateDynamic(wf);
      if (!wf.running && !isSubmitting(wf) && state.pollTicks >= 3) stopPoll();
    } catch (e) {
      if (state.pollTicks > 5) stopPoll();
    }
  }, 1200);
}

/* ---------------------------------------------------------------- 操作 */

async function uploadAssetPairs(id, orig, mask) {
  if (!orig.length || orig.length !== mask.length) {
    toast("原视频和打码视频数量要一致，一条对一条", true);
    return;
  }
  const allow = /\.(mp4|mov|avi|mkv|flv|webm|m4v)$/i;
  if ([...orig, ...mask].some((f) => !allow.test(f.name))) {
    toast("只收视频文件", true);
    return;
  }
  const fd = new FormData();
  orig.forEach((f) => fd.append("files", f));
  mask.forEach((f) => fd.append("maskeds", f));
  try {
    toast(`正在上传 ${orig.length} 对…`);
    await api(`/api/workflows/${id}/assets`, { method: "POST", body: fd });
    const wf = await api(`/api/workflows/${id}`);
    state.wf = wf;
    renderDetail(wf);
    toast(`已加入 ${orig.length} 对（原视频 + 打码视频）`);
  } catch (e) {
    toast(e.message, true);
  }
}

async function uploadAssets(id, files) {
  const isVideo = state.wf && state.wf.type === "video";
  const allow = isVideo ? /\.(mp4|mov|avi|mkv|flv|webm|m4v)$/i : /\.(jpg|jpeg|png|webp|bmp|gif)$/i;
  const ok = files.filter((f) => allow.test(f.name));
  const bad = files.filter((f) => !allow.test(f.name));
  if (!ok.length) {
    toast(`只收${isVideo ? "视频" : "图片"}文件`, true);
    return;
  }
  const fd = new FormData();
  ok.forEach((f) => fd.append("files", f));
  try {
    toast(`正在上传 ${ok.length} 个文件…`);
    await api(`/api/workflows/${id}/assets`, { method: "POST", body: fd });
    const wf = await api(`/api/workflows/${id}`);
    state.wf = wf;
    updateDynamic(wf);
    toast(`已加入 ${ok.length} 个${bad.length ? `，跳过 ${bad.length} 个不支持的文件` : ""}`);
  } catch (e) {
    toast(e.message, true);
  }
}

async function uploadProduct(id, file) {
  if (!file) return;
  if (!/\.(jpg|jpeg|png|webp|bmp|gif)$/i.test(file.name)) {
    toast("产品图只支持图片文件", true);
    return;
  }
  const fd = new FormData();
  fd.append("file", file);
  try {
    await api(`/api/workflows/${id}/product-image`, { method: "POST", body: fd });
    const wf = await api(`/api/workflows/${id}`);
    state.wf = wf;
    updateProduct(wf, Date.now());
    toast("产品图已上传");
  } catch (e) {
    toast(e.message, true);
  }
}

async function uploadAudio(id, file) {
  if (!file) return;
  if (!/\.(mp3|wav|m4a|aac|flac|ogg)$/i.test(file.name)) {
    toast("音频只支持 mp3 / wav / m4a 等格式", true);
    return;
  }
  const fd = new FormData();
  fd.append("file", file);
  try {
    await api(`/api/workflows/${id}/audio`, { method: "POST", body: fd });
    const wf = await api(`/api/workflows/${id}`);
    state.wf = wf;
    updateAudio(wf, Date.now());
    toast("音频已上传");
  } catch (e) {
    toast(e.message, true);
  }
}

async function uploadRefs(id, files) {
  const ok = files.filter((f) => /\.(jpg|jpeg|png|webp|bmp|gif|mp4|mov|avi|mkv|flv|webm|m4v)$/i.test(f.name));
  if (!ok.length) {
    toast("参考素材只支持图片或视频", true);
    return;
  }
  const fd = new FormData();
  ok.forEach((f) => fd.append("files", f));
  try {
    await api(`/api/workflows/${id}/ref-images`, { method: "POST", body: fd });
    const wf = await api(`/api/workflows/${id}`);
    state.wf = wf;
    updateRef(wf, Date.now());
    toast(`已上传 ${ok.length} 个参考素材，记得在下面写用途`);
  } catch (e) {
    toast(e.message, true);
  }
}

async function saveRefNote(rid, note) {
  if (!state.wfId || !rid) return;
  try {
    await api(`/api/workflows/${state.wfId}/ref-images/${rid}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ note }),
    });
    const it = (state.wf && state.wf.ref_images || []).find((r) => r.id === rid);
    if (it) it.note = note;
    toast("用途已保存");
  } catch (e) {
    toast(e.message, true);
  }
}

async function saveRefOrder(rid, value) {
  const n = parseInt(value, 10);
  if (!state.wfId || !rid) return;
  if (!n || n < 1) {
    toast("编号要填 1 以上的整数", true);
    updateRef(state.wf || {});
    return;
  }
  try {
    await api(`/api/workflows/${state.wfId}/ref-images/${rid}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ order: n }),
    });
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateRef(wf);
    toast(`已排到第 ${n} 位`);
  } catch (e) {
    toast(e.message, true);
  }
}

async function saveImageOrder(kind, value) {
  const n = parseInt(value, 10);
  if (!state.wfId) return;
  if (!n || n < 1) {
    toast("编号要填 1 以上的整数", true);
    if (state.wf) { updateProduct(state.wf); updateViews(state.wf); updateAudio(state.wf); }
    return;
  }
  const body = kind === "product" ? { product_order: n }
    : kind === "audio" ? { audio_order: n }
    : { views_order: n };
  try {
    await api(`/api/workflows/${state.wfId}/image-orders`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateProduct(wf);
    updateViews(wf);
    updateAudio(wf);
    toast(kind === "product" ? `产品图已排到图${n}`
      : kind === "audio" ? `音频已排到第 ${n} 位`
      : `三视图已排到图${n}`);
  } catch (e) {
    toast(e.message, true);
  }
}

async function uploadKnowledge(id, files) {
  const ok = files.filter((f) => /\.(txt|md)$/i.test(f.name));
  if (!ok.length) {
    toast("知识库只收 txt / md 文件", true);
    return;
  }
  const fd = new FormData();
  ok.forEach((f) => fd.append("files", f));
  try {
    await api(`/api/workflows/${id}/knowledge`, { method: "POST", body: fd });
    const wf = await api(`/api/workflows/${id}`);
    state.wf = wf;
    updateDynamic(wf);
    toast(`已读入 ${ok.length} 个知识库文件`);
  } catch (e) {
    toast(e.message, true);
  }
}

async function uploadInstructionFile(id, files) {
  const file = files[0];
  if (!file) return;
  if (!/\.(txt|md|markdown|docx)$/i.test(file.name)) {
    toast("指令文档只收 txt / md / docx", true);
    return;
  }
  const fd = new FormData();
  fd.append("file", file);
  try {
    const r = await api(`/api/workflows/${id}/instruction-file`, { method: "POST", body: fd });
    const wf = await api(`/api/workflows/${id}`);
    state.wf = wf;
    const ta = $("#instruction");
    if (ta) ta.value = wf.instruction || "";
    updateInstrFileHint(wf);
    updatePairTableHint();
    toast(`已上传「${r.filename}」，共 ${r.chars} 字`);
  } catch (e) {
    toast(e.message, true);
  }
}

async function saveInstruction(silent = false) {
  if (!state.wfId) return;
  const value = $("#instruction") ? $("#instruction").value : "";
  try {
    await api(`/api/workflows/${state.wfId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ instruction: value }),
    });
    if (state.wf) state.wf.instruction = value;
    updatePairTableHint();
    if (!silent) toast("指令已保存");
  } catch (e) {
    toast(e.message, true);
  }
}

async function saveExtraNote(silent = false) {
  if (!state.wfId) return;
  const ta = $("#extraNote");
  if (!ta) return;
  const value = ta.value;
  try {
    await api(`/api/workflows/${state.wfId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ extra_note: value }),
    });
    if (state.wf) state.wf.extra_note = value;
    if (!silent) toast("补充意见已保存");
  } catch (e) {
    toast(e.message, true);
  }
}

async function openInstrHistory() {
  if (!state.wfId) return;
  $("#instrHistoryModal").classList.remove("hidden");
  const box = $("#instrHistoryList");
  box.innerHTML = `<div class="hint">读取中…</div>`;
  try {
    const data = await api(`/api/workflows/${state.wfId}/instruction-history`);
    const items = (data.items || []).slice().reverse(); // 最新的排在最上面
    if (!items.length) {
      box.innerHTML = `<div class="empty">还没有历史指令，上传或修改一次指令后就会记录</div>`;
      return;
    }
    const current = (state.wf && state.wf.instruction) || "";
    box.innerHTML = items.map((it) => {
      const isCur = it.text === current;
      const preview = it.text.length > 160 ? `${it.text.slice(0, 160)}…` : it.text;
      return `
      <div class="instr-history-item${isCur ? " current" : ""}">
        <div class="instr-history-main">
          <div class="instr-history-meta">
            <span>${esc(it.at || "—")}</span>
            ${isCur ? `<span class="tag">当前</span>` : ""}
            <span>${esc(it.filename || "手动编辑")}</span>
            <span>${it.chars} 字</span>
          </div>
          <pre class="instr-history-text">${esc(preview)}</pre>
          ${it.text.length > 160 ? `<details class="instr-history-full"><summary>查看全文</summary><pre>${esc(it.text)}</pre></details>` : ""}
        </div>
        ${isCur ? "" : `<button class="btn small primary" data-instr-restore="${it.index}">回退到这版</button>`}
      </div>`;
    }).join("");
  } catch (e) {
    box.innerHTML = `<div class="empty">读取失败：${esc(e.message)}</div>`;
  }
}

async function restoreInstruction(index) {
  if (!state.wfId) return;
  if (!confirm("把指令回退到这一版？当前这版会留在历史里，随时可以再切回来。")) return;
  try {
    await api(`/api/workflows/${state.wfId}/instruction-history/restore`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ index }),
    });
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    renderDetail(wf);
    $("#instrHistoryModal").classList.add("hidden");
    toast("已回退到这一版指令");
  } catch (e) {
    toast(e.message, true);
  }
}

async function runWorkflow() {
  if (!state.wfId) return;
  try {
    await saveInstruction(true);
    await saveExtraNote(true);
    const wf0 = state.wf || {};
    const tables = parsePairTables($("#instruction") ? $("#instruction").value : (wf0.instruction || ""));
    const videoCount = (wf0.assets || []).length;
    if (tables.length && videoCount) {
      const rows = Math.min(...tables.map((t) => t.rows));
      if (rows < videoCount) {
        if (!confirm(`搭配表只有${rows}行，视频有${videoCount}条，第${rows + 1}条起会从第1行循环。是否继续？`)) return;
      }
    }
    await api(`/api/workflows/${state.wfId}/run`, { method: "POST" });
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    wf.running = true;
    updateDynamic(wf);
    startPoll(state.wfId);
    toast("开始运行");
  } catch (e) {
    toast(e.message, true);
  }
}

async function regenAll() {
  if (!state.wfId) return;
  if (!confirm("把整个项目的第一步全部重做（重新起名、重新生成提示词）？")) return;
  try {
    await saveInstruction(true);
    await saveExtraNote(true);
    const r = await api(`/api/workflows/${state.wfId}/regen`, { method: "POST" });
    toast(`已重新生成 ${r.count} 条`);
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateDynamic(wf);
    startPoll(state.wfId);
  } catch (e) {
    toast(e.message, true);
  }
}

async function runFission() {
  if (!state.wfId) return;
  const btn = $('[data-act="run-fission"]');
  if (btn) { btn.disabled = true; btn.textContent = "生成中…"; }
  try {
    await api(`/api/workflows/${state.wfId}/fission-run`, { method: "POST" });
    toast("已开始生成提示词");
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateDynamic(wf);
    startPoll(state.wfId);
  } catch (e) {
    toast(e.message, true);
    if (btn) { btn.disabled = false; btn.textContent = "生成提示词"; }
  }
}

function updateExtendHint() {
  if (!state.wf || !state.wf.fission) return;
  const cur = state.wf.fission.total || (state.wf.assets || []).length;
  const n = parseInt($("#extendCount").value, 10);
  const hint = $("#extendTotalHint");
  if (hint) hint.textContent = Number.isFinite(n) && n > 0
    ? `当前共 ${cur} 条，追加 ${n} 条后共 ${cur + n} 条`
    : `当前共 ${cur} 条`;
}

function openExtendModal() {
  if (!state.wf || !state.wf.fission) return;
  if (state.wf.running) return toast("正在生成中，等这一轮结束再追加", true);
  $("#extendCount").value = 10;
  $("#extendCount").oninput = updateExtendHint;
  updateExtendHint();
  $("#extendModal").classList.remove("hidden");
  setTimeout(() => { $("#extendCount").focus(); $("#extendCount").select(); }, 30);
}

async function extendFission() {
  if (!state.wfId) return;
  const count = parseInt($("#extendCount").value, 10);
  if (!(count >= 1 && count <= 30)) return toast("追加条数要在 1 到 30 之间", true);
  const btn = $("#extendConfirm");
  btn.disabled = true;
  btn.textContent = "追加中…";
  try {
    await api(`/api/workflows/${state.wfId}/fission-extend`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ count }),
    });
    $("#extendModal").classList.add("hidden");
    toast(`已追加 ${count} 条，正在生成提示词`);
    const id = state.wfId;
    await loadDetail(id);
    startPoll(id);
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "追加并生成";
  }
}

async function regenPicked() {  if (!state.wfId || !state.picked.size) return;
  const ids = Array.from(state.picked);
  if (!confirm(`重新生成选中的 ${ids.length} 条提示词？`)) return;
  try {
    await saveExtraNote(true);
    await api(`/api/workflows/${state.wfId}/assets/regen-batch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids }),
    });
    toast(`正在重新生成 ${ids.length} 条`);
    state.picked.clear();
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateDynamic(wf);
    startPoll(state.wfId);
  } catch (e) {
    toast(e.message, true);
  }
}

async function regenAsset(aid) {
  if (!state.wfId) return;
  if (!confirm("重新生成这一条的提示词？")) return;
  try {
    await saveExtraNote(true);
    await api(`/api/workflows/${state.wfId}/assets/${aid}/regen`, { method: "POST" });
    toast("正在重新生成这一条");
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateDynamic(wf);
    startPoll(state.wfId);
  } catch (e) {
    toast(e.message, true);
  }
}

function submitableAssets(wf) {
  return wf.assets.filter((a) => a.status === "done" && (a.prompt || "").trim()
    && (a.submit_status || "待提交") === "待提交");
}

function submitAllChecked(wf) {
  const list = submitableAssets(wf);
  return list.length && list.every((a) => state.submitPicked.has(a.id));
}

async function submitProject(trial) {
  if (!state.wfId) return;
  if (!trial && !state.submitPicked.size) {
    toast("先勾选要提交的条目", true);
    return;
  }
  if (!trial) {
    const ok = confirm(`正式提交会真实消耗即创次数，本次提交 ${state.submitPicked.size} 条，每条只点一次生成，不会自动重试。确定开始提交？`);
    if (!ok) return;
  }
  try {
    const body = trial
      ? { trial, limit: 1 }
      : { trial, ids: [...state.submitPicked] };
    const res = await api(`/api/workflows/${state.wfId}/submit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    toast(trial ? "试运行开始：走完全部步骤，最后不点生成" : `已加入提交队列：${res.queued} 条`);
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateDynamic(wf);
    startPoll(state.wfId);
  } catch (e) {
    toast(e.message, true);
  }
}

async function stopSubmit() {
  try {
    await api("/api/submit/stop", { method: "POST" });
    toast("已停止，正在提交的那条会走完");
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateDynamic(wf);
    startPoll(state.wfId);
  } catch (e) {
    toast(e.message, true);
  }
}

async function resetSubmit(aid) {
  if (!aid) return;
  if (!confirm("只有确认即创里没有这条任务，才点确定。重复提交会重复扣费。")) return;
  try {
    await api(`/api/workflows/${state.wfId}/assets/${aid}/reset-submit`, { method: "POST" });
    toast("已重置为待提交");
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateDynamic(wf);
  } catch (e) {
    toast(e.message, true);
  }
}

async function delAsset(aid) {
  if (!confirm("确定移除这个素材？文件也会从文件夹里删掉。")) return;
  try {
    await api(`/api/workflows/${state.wfId}/assets/${aid}`, { method: "DELETE" });
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateDynamic(wf);
  } catch (e) {
    toast(e.message, true);
  }
}

async function uploadViews(id, files) {
  const imgs = [...files].filter((f) => /\.(jpg|jpeg|png|webp|bmp)$/i.test(f.name));
  if (!imgs.length) {
    toast("三视图只支持图片文件", true);
    return;
  }
  const fd = new FormData();
  imgs.forEach((f) => fd.append("files", f));
  try {
    await api(`/api/workflows/${id}/views`, { method: "POST", body: fd });
    const wf = await api(`/api/workflows/${id}`);
    state.wf = wf;
    updateViews(wf, Date.now());
    toast(`已添加 ${imgs.length} 张三视图`);
  } catch (e) {
    toast(e.message, true);
  }
}

async function delView(name) {
  if (!state.wfId) return;
  if (!confirm("确定删除这张三视图？文件也会一起删掉。")) return;
  try {
    await api(`/api/workflows/${state.wfId}/views/${encodeURIComponent(name)}`, { method: "DELETE" });
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateViews(wf, Date.now());
    toast("已删除");
  } catch (e) {
    toast(e.message, true);
  }
}

async function resetSubmitAll() {
  if (!state.wfId) return;
  const ok = confirm("把所有已排队的条目退回「待提交」，方便重新生成视频。只对没有在提交中的条目生效。继续？");
  if (!ok) return;
  try {
    const res = await api(`/api/workflows/${state.wfId}/reset-submit-all`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    toast(`已重置 ${res.cleared || 0} 条`);
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateDynamic(wf);
  } catch (e) {
    toast(e.message, true);
  }
}

async function delProduct() {
  if (!state.wfId) return;
  if (!confirm("确定删除产品图？文件也会一起删掉。")) return;
  try {
    await api(`/api/workflows/${state.wfId}/product-image`, { method: "DELETE" });
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateProduct(wf, Date.now());
    toast("产品图已删除");
  } catch (e) {
    toast(e.message, true);
  }
}

async function delAudio() {
  if (!state.wfId) return;
  if (!confirm("确定删除音频？文件也会一起删掉。")) return;
  try {
    await api(`/api/workflows/${state.wfId}/audio`, { method: "DELETE" });
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateAudio(wf, Date.now());
    toast("音频已删除");
  } catch (e) {
    toast(e.message, true);
  }
}

async function delRef(rid) {
  if (!state.wfId || !rid) return;
  if (!confirm("确定删除这张参考图？文件也会一起删掉。")) return;
  try {
    await api(`/api/workflows/${state.wfId}/ref-images/${rid}`, { method: "DELETE" });
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateRef(wf, Date.now());
    toast("参考图已删除");
  } catch (e) {
    toast(e.message, true);
  }
}

async function delPicked() {
  const ids = [...state.picked];
  if (!ids.length) return;
  if (!confirm(`确定删除选中的 ${ids.length} 条素材？记录和文件夹里的文件都会删掉。`)) return;
  let ok = 0, fail = 0;
  for (const id of ids) {
    try {
      await api(`/api/workflows/${state.wfId}/assets/${id}`, { method: "DELETE" });
      state.picked.delete(id);
      ok++;
    } catch (e) {
      fail++;
    }
  }
  try {
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateDynamic(wf);
    toast(fail ? `已删除 ${ok} 条，失败 ${fail} 条` : `已删除 ${ok} 条`);
  } catch (e) {
    toast(e.message, true);
  }
}

async function delKnowledge(kid) {
  try {
    await api(`/api/workflows/${state.wfId}/knowledge/${kid}`, { method: "DELETE" });
    const wf = await api(`/api/workflows/${state.wfId}`);
    state.wf = wf;
    updateDynamic(wf);
  } catch (e) {
    toast(e.message, true);
  }
}

async function savePrompt(aid, silent = false) {
  const card = document.querySelector(`.result[data-aid="${aid}"]`);
  if (!card) return;
  const value = card.querySelector("textarea").value;
  try {
    await api(`/api/workflows/${state.wfId}/assets/${aid}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt: value }),
    });
    if (!silent) toast("提示词已保存");
  } catch (e) {
    toast(e.message, true);
  }
}

async function copyPrompt(aid) {
  const card = document.querySelector(`.result[data-aid="${aid}"]`);
  if (!card) return;
  const value = card.querySelector("textarea").value;
  try {
    await navigator.clipboard.writeText(value);
    toast("已复制");
  } catch (e) {
    card.querySelector("textarea").select();
    document.execCommand("copy");
    toast("已复制");
  }
}

/* ---------------- 提示词放大查看 ---------------- */
function zoomAsset() {
  if (!state.wf || !state.zoomAid) return null;
  return (state.wf.assets || []).find((a) => a.id === state.zoomAid) || null;
}

function updatePromptCount() {
  const ta = $("#promptBig");
  const box = $("#promptCount");
  if (!ta || !box) return;
  const n = ta.value.length;
  box.textContent = n ? `${n} 字` : "";
}

function openPromptModal(aid) {
  const a = (state.wf && state.wf.assets || []).find((x) => x.id === aid);
  if (!a) return;
  state.zoomAid = aid;
  $("#promptTitle").textContent = a.short_name || "提示词";
  $("#promptSub").textContent = a.original_name ? `原名：${a.original_name}` : "";
  const ta = $("#promptBig");
  ta.value = a.prompt || "";
  ta.scrollTop = 0;
  updatePromptCount();
  $("#promptModal").classList.remove("hidden");
  ta.focus();
}

function closePromptModal() {
  const modal = $("#promptModal");
  if (modal) modal.classList.add("hidden");
  state.zoomAid = null;
}

async function saveBigPrompt() {
  const a = zoomAsset();
  const ta = $("#promptBig");
  if (!a || !ta) return;
  const value = ta.value;
  try {
    await api(`/api/workflows/${state.wfId}/assets/${a.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt: value }),
    });
    a.prompt = value;
    const card = document.querySelector(`.result[data-aid="${a.id}"]`);
    if (card) {
      const inline = card.querySelector("textarea[data-prompt]");
      if (inline) inline.value = value;
    }
    updatePromptCount();
    toast("提示词已保存");
  } catch (e) {
    toast(e.message, true);
  }
}

async function copyBigPrompt() {
  const ta = $("#promptBig");
  if (!ta) return;
  try {
    await navigator.clipboard.writeText(ta.value);
    toast("已复制");
  } catch (e) {
    ta.select();
    document.execCommand("copy");
    toast("已复制");
  }
}

/* ---------------- 失败条目：替换视频 ---------------- */
function replaceVideo(aid) {
  const wf = state.wf;
  if (!wf) return;
  const a = (wf.assets || []).find((x) => x.id === aid);
  if (!a) return;
  const person = (wf.shoot || "none") === "person";
  state.replaceAid = aid;
  $("#replaceTitle").textContent = `替换视频 · ${a.short_name || a.original_name || ""}`;
  $("#replaceLabel").textContent = person ? "原视频（给 AI 参考表情）" : "视频文件";
  $("#replaceMaskRow").classList.toggle("hidden", !person);
  $("#replaceFile").value = "";
  $("#replaceMask").value = "";
  $("#replaceModal").classList.remove("hidden");
}

async function submitReplaceVideo() {
  const wf = state.wf;
  const aid = state.replaceAid;
  if (!wf || !aid) return;
  const file = $("#replaceFile").files[0];
  if (!file) return toast("先选一个改小后的视频", true);
  const person = (wf.shoot || "none") === "person";
  const masked = $("#replaceMask").files[0];
  if (person && !masked) return toast("有人出镜要同时选改好的打码视频", true);
  const fd = new FormData();
  fd.append("file", file);
  if (masked) fd.append("masked", masked);
  try {
    await api(`/api/workflows/${wf.id}/assets/${aid}/replace-video`, { method: "POST", body: fd });
    $("#replaceModal").classList.add("hidden");
    state.replaceAid = null;
    const nwf = await api(`/api/workflows/${wf.id}`);
    state.wf = nwf;
    updateDynamic(nwf);
    toast("视频已替换，已退回待提交");
  } catch (e) {
    toast(e.message, true);
  }
}

async function delWorkflow() {
  if (!confirm("只从列表移除，硬盘上的项目文件夹和素材都会保留。确定继续？")) return;
  try {
    await api(`/api/workflows/${state.wfId}`, { method: "DELETE" });
    toast("已从列表移除，文件仍保留在磁盘");
    location.hash = "#/";
  } catch (e) {
    toast(e.message, true);
  }
}

async function renameWorkflow() {
  const current = (state.wf && state.wf.name) || "";
  const name = prompt("新的项目名字（硬盘文件夹会一起改名）", current);
  if (!name || !name.trim() || name.trim() === current) return;
  try {
    const res = await api(`/api/workflows/${state.wfId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name.trim() }),
    });
    toast(`已改名为「${res.name}」`);
    await loadDetail(state.wfId);
  } catch (e) {
    toast(e.message, true);
  }
}

async function copyPath() {
  const text = (state.wf && state.wf.local && state.wf.local.root) || "";
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    toast("路径已复制");
  } catch (e) {
    toast("复制失败，手动选中文字即可", true);
  }
}

async function openFolder(sub) {
  if (!state.wfId) return;
  try {
    await api(`/api/workflows/${state.wfId}/open-folder`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sub: sub || "" }),
    });
  } catch (e) {
    toast(e.message, true);
  }
}

/* ---------------------------------------------------------------- 事件委托 */

document.addEventListener("change", (e) => {
  if (e.target.id === "pickAll" && state.wf) {
    const list = pickableAssets(state.wf);
    if (e.target.checked) list.forEach((a) => state.picked.add(a.id));
    else state.picked.clear();
    updateDynamic(state.wf);
    return;
  }
  const pick = e.target.closest(".pick");
  if (!pick) return;
  const aid = pick.dataset.aid;
  if (pick.checked) state.picked.add(aid);
  else state.picked.delete(aid);
  if (state.wf) updateDynamic(state.wf);
});

document.addEventListener("click", (e) => {
  const tipEl = e.target.closest(".tip");
  if (tipEl) {
    const wasOpen = tipEl.classList.contains("open");
    document.querySelectorAll(".tip.open").forEach((el) => el.classList.remove("open"));
    if (!wasOpen) tipEl.classList.add("open");
    return;
  }
  document.querySelectorAll(".tip.open").forEach((el) => el.classList.remove("open"));

  const filterBtn = e.target.closest("button[data-wf-type]");
  if (filterBtn) {
    state.wfFilter = filterBtn.dataset.wfType;
    if (state.group) renderGroup(state.group);
    return;
  }

  const card = e.target.closest(".card[data-open]");
  if (card) {
    if (state.groupId) state.backHash = `#/g/${state.groupId}`;
    location.hash = `#/w/${card.dataset.open}`;
    return;
  }

  const btn = e.target.closest("[data-act]");
  if (btn) {
    const act = btn.dataset.act;
    if (act === "new-workspace") return openWorkspaceModal();
    if (act === "rename-group") return openRenameModal();
    if (act === "dissolve-group") return dissolveGroup();
    if (act === "new-wf") return openNewModal();
    if (act === "run") return runWorkflow();
    if (act === "regen-all") return regenAll();
    if (act === "run-fission") return runFission();
    if (act === "extend-fission") return openExtendModal();
    if (act === "regen-picked") return regenPicked();
    if (act === "regen-asset") return regenAsset(btn.dataset.aid);
    if (act === "save-instruction") return saveInstruction();
    if (act === "save-extra-note") return saveExtraNote();
    if (act === "instr-history") return openInstrHistory();
    if (act === "del-wf") return delWorkflow();
    if (act === "rename-wf") return renameWorkflow();
    if (act === "del-asset") return delAsset(btn.dataset.aid);
    if (act === "del-kb") return delKnowledge(btn.dataset.kid);
    if (act === "save-prompt") return savePrompt(btn.dataset.aid);
    if (act === "copy-prompt") return copyPrompt(btn.dataset.aid);
    if (act === "zoom-prompt") return openPromptModal(btn.dataset.aid);
    if (act === "save-big-prompt") return saveBigPrompt();
    if (act === "copy-big-prompt") return copyBigPrompt();
    if (act === "copy-path") return copyPath();
    if (act === "open-folder") return openFolder(btn.dataset.sub || "");
    if (act === "submit-trial") return submitProject(true);
    if (act === "submit-run") return submitProject(false);
    if (act === "submit-stop") return stopSubmit();
    if (act === "reset-submit") return resetSubmit(btn.dataset.aid);
    if (act === "reset-all-submit") return resetSubmitAll();
    if (act === "replace-video") return replaceVideo(btn.dataset.aid);
  }
  if (e.target.closest("#settingsBtn")) return openSettings();
  if (e.target.closest("#trashBtn")) return openTrash();
  if (e.target.closest("#replaceConfirm")) return submitReplaceVideo();
  const rbtn = e.target.closest("[data-restore]");
  if (rbtn) return restoreTrash(rbtn.dataset.restore);
  const irbtn = e.target.closest("[data-instr-restore]");
  if (irbtn) return restoreInstruction(parseInt(irbtn.dataset.instrRestore, 10));
  if (e.target.closest("#delPickedBtn")) return delPicked();
  if (e.target.id === "submitPickAll") {
    const wf = state.wf;
    if (!wf) return;
    if (e.target.checked) submitableAssets(wf).forEach((a) => state.submitPicked.add(a.id));
    else state.submitPicked.clear();
    updateDynamic(wf);
    return;
  }
  if (e.target.classList && e.target.classList.contains("submit-pick-box")) {
    const id = e.target.dataset.aid;
    if (e.target.checked) state.submitPicked.add(id);
    else state.submitPicked.delete(id);
    updateDynamic(state.wf);
    return;
  }
  if (e.target.closest("#productDel")) return delProduct();
  if (e.target.closest("#audioDel")) return delAudio();
  const rdel = e.target.closest("[data-del-ref]");
  if (rdel) return delRef(rdel.dataset.delRef);
  const vdel = e.target.closest("[data-del-view]");
  if (vdel) return delView(vdel.dataset.delView);
  if (e.target.closest("#groupCreate")) return createWorkspace();
  if (e.target.closest("#extendConfirm")) return extendFission();
  if (e.target.closest("#cfgSave")) return saveSettings();
  if (e.target.closest("#newCreate")) {
    if (state.newType === "fission") return createFission($("#newName").value.trim());
    return createWorkflow();
  }
  if (e.target.closest("[data-close]")) {
    const modal = e.target.closest(".modal");
    if (modal) {
      modal.classList.add("hidden");
      if (modal.id === "promptModal") state.zoomAid = null;
    }
    return;
  }
  if (e.target.id === "newType" || e.target.closest("#newType button")) {
    const b = e.target.closest("#newType button");
    if (!b) return;
    state.newType = b.dataset.type;
    $$("#newType button").forEach((x) => x.classList.toggle("active", x === b));
    const fission = state.newType === "fission";
    $("#newShootField").classList.toggle("hidden", state.newType !== "video");
    $("#newFissionFields").classList.toggle("hidden", !fission);
    return;
  }
  if (e.target.closest("#newShoot button")) {
    const b = e.target.closest("#newShoot button");
    state.newShoot = b.dataset.shoot;
    $$("#newShoot button").forEach((x) => x.classList.toggle("active", x === b));
    return;
  }
  if (e.target.classList && e.target.classList.contains("modal")) {
    e.target.classList.add("hidden");
    if (e.target.id === "promptModal") state.zoomAid = null;
  }
});

/* 放大弹窗里的字数统计 */
document.addEventListener("input", (e) => {
  if (e.target.id === "promptBig") updatePromptCount();
});

/* Esc 关闭放大弹窗 */
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  const modal = $("#promptModal");
  if (modal && !modal.classList.contains("hidden")) closePromptModal();
});

/* 提示词输入框失焦自动保存，避免轮询刷新时丢改动 */
document.addEventListener("blur", (e) => {
  const ta = e.target;
  if (!ta || !ta.matches || state.view !== "detail") return;
  if (ta.matches('#results textarea[data-prompt]')) {
    const card = ta.closest(".result");
    if (card) savePrompt(card.dataset.aid, true);
  }
}, true);

/* ---------------------------------------------------------------- 启动 */
refreshConfigHint();
