/* PoE2 国际服全能辅助台 — 前端逻辑 */
"use strict";

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n, d = 0) =>
  n === null || n === undefined || Number.isNaN(n) ? "—"
    : Number(n).toLocaleString("zh-CN", { minimumFractionDigits: d, maximumFractionDigits: d });
const ago = (ts) => {
  if (!ts) return "—";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return `${Math.floor(s)} 秒前`;
  if (s < 3600) return `${Math.floor(s / 60)} 分钟前`;
  return `${Math.floor(s / 3600)} 小时前`;
};
const clock = (ts) => new Date((ts || Date.now() / 1000) * 1000).toLocaleTimeString("zh-CN", { hour12: false });

/* ------------------------------------------------------------------ 状态 */
const S = {
  cfg: null, meta: null, status: null, rules: [], cards: [],
  chosenStats: [], editingRule: null, statResults: [], es: null, logLines: [],
};

/* ------------------------------------------------------------------ HTTP */
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { raw: text }; }
  if (!res.ok) {
    const msg = data?.detail || data?.error || `HTTP ${res.status}`;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return data;
}
const patchConfig = (patch) => api("/api/config", { method: "PATCH", body: patch });

/* ------------------------------------------------------------------ Toast */
function toast(msg, kind = "") {
  const host = $("toast-host");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.innerHTML = esc(msg);
  host.appendChild(el);
  setTimeout(() => { el.style.opacity = "0"; setTimeout(() => el.remove(), 250); }, 3600);
}

function pushLog(text, kind = "") {
  S.logLines.unshift({ t: clock(), text, kind });
  S.logLines = S.logLines.slice(0, 60);
  const box = $("dash-log");
  if (box) {
    box.innerHTML = S.logLines
      .map((l) => `<div class="${l.kind}"><span class="t">${l.t}</span>${esc(l.text)}</div>`)
      .join("");
  }
}

/* ------------------------------------------------------------------ 导航 */
document.querySelectorAll("nav button[data-page]").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("nav button").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".page").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    $(`page-${btn.dataset.page}`).classList.add("active");
    onPageShow(btn.dataset.page);
  });
});

function onPageShow(page) {
  if (page === "gold") loadGold();
  else if (page === "network") loadNetwork();
  else if (page === "hotkey") loadHotkey();
  else if (page === "overlay") loadOverlay();
  else if (page === "catalog") loadCatalogStatus();
  else if (page === "monitor") { loadRules(); loadCards(); }
}

/* ================================================================== 总览 */
function renderDash() {
  const st = S.status;
  if (!st) return;
  const m = st.monitor || {};
  const workers = m.workers || [];
  const live = workers.filter((w) => w.state === "live").length;
  const polling = workers.filter((w) => w.state === "polling").length;
  const cat = st.catalog || {};

  $("dash-stats").innerHTML = `
    <div class="stat-box"><div class="label">运行中规则</div>
      <div class="value blue">${m.running || 0}<span class="muted" style="font-size:12px"> / ${m.rules || 0}</span></div>
      <div class="sub">${live} 条 Live 推送${polling ? ` · ${polling} 条轮询兜底` : ""}</div></div>
    <div class="stat-box"><div class="label">待阅命中</div>
      <div class="value gold">${m.pending || 0}</div>
      <div class="sub">按最低价优先排序</div></div>
    <div class="stat-box"><div class="label">词库条目</div>
      <div class="value">${fmt(cat.items)}<span class="muted" style="font-size:12px"> 物品</span></div>
      <div class="sub">${fmt(cat.stats)} 词缀 · ${(cat.realms || []).length} 端对齐</div></div>
    <div class="stat-box"><div class="label">热键</div>
      <div class="value ${st.hotkey?.running ? "blue" : ""}">${st.hotkey?.running ? "已注册" : (st.hotkey?.platform_supported ? "未启动" : "非 Win")}</div>
      <div class="sub">${Object.values(st.hotkey?.combos || {}).join(" · ")}</div></div>`;

  // 限流面板
  const limiters = (m.limiters || []).filter((l) => (l.usage || []).length);
  $("dash-limits").innerHTML = limiters.length
    ? limiters.map((l) => `
      <div style="margin-bottom:12px">
        <div class="row" style="margin-bottom:6px">
          <b>${esc(l.name)}</b>
          ${l.policy ? `<span class="badge small">${esc(l.policy)}</span>` : ""}
          ${l.penalised ? `<span class="badge err">冷却 ${l.penalty_remaining}s</span>` : ""}
          ${l.external_pressure > 0.15 ? `<span class="badge warn">礼让中 · 外部占用 ${Math.round(l.external_pressure * 100)}%</span>` : ""}
          <span class="muted small">预留 ${Math.round(l.reserve_ratio * 100)}% 给浏览器</span>
        </div>
        ${(l.usage || []).map((u) => {
          const pct = Math.min(100, Math.round(u.utilisation * 100));
          const cls = pct > 85 ? "err" : pct > 60 ? "warn" : "";
          return `<div class="kv"><span class="k">${esc(u.dimension)} · ${u.window}s 窗口</span>
            <span class="v">${u.decayed_hits ?? u.official_hits}/${u.max_hits}
            <span class="muted">（本程序 ${u.own_hits}，外部 ${u.external_hits}，配额 ${u.our_budget}）</span></span></div>
            <div class="bar"><i class="${cls}" style="width:${pct}%"></i></div>`;
        }).join("")}
      </div>`).join("")
    : `<div class="empty">尚无请求记录 —— 启动监控规则后这里会显示官方配额使用情况</div>`;

  // 顶栏
  const realm = (S.meta?.realms || []).find((r) => r.key === S.cfg?.trade?.realm);
  $("tb-realm-text").textContent = realm ? realm.label.split(" ")[0] : "—";
  $("tb-realm-dot").className = "dot ok";
  if (live > 0) { $("tb-live-dot").className = "dot live"; $("tb-live-text").textContent = `Live ${live} 条`; }
  else if (polling > 0) { $("tb-live-dot").className = "dot warn"; $("tb-live-text").textContent = `轮询兜底 ${polling} 条`; }
  else if (m.running > 0) { $("tb-live-dot").className = "dot warn"; $("tb-live-text").textContent = "启动中"; }
  else { $("tb-live-dot").className = "dot"; $("tb-live-text").textContent = "监控未启动"; }

  const px = m.proxy || {};
  $("tb-net-dot").className = `dot ${px.source ? "ok" : ""}`;
  $("tb-net-text").textContent = px.source ? (px.proxy_url ? `代理 ${px.source}` : "直连") : "网络—";
  $("sb-proxy").textContent = px.proxy_url ? `代理：${px.proxy_url}（${px.source}）` : `网络：${px.detail || "—"}`;

  $("tb-catalog-dot").className = `dot ${cat.items ? "ok" : "warn"}`;
  $("tb-catalog-text").textContent = cat.items ? `词库 ${fmt(cat.items)}` : "词库加载中";
  $("tb-pending").textContent = `待阅 ${m.pending || 0}`;
  $("sb-rules").textContent = `规则：${m.running || 0}/${m.rules || 0} 运行中`;
  $("sb-catalog").textContent = `词库：${fmt(cat.items)} 物品 / ${fmt(cat.stats)} 词缀`;
  $("sb-time").textContent = new Date().toLocaleTimeString("zh-CN", { hour12: false });
}

function hitHtml(c, isTop = false) {
  const price = c.price?.display || "未标价";
  const mods = (c.mods || []).slice(0, 3).map(esc).join(" | ");
  return `<div class="hit ${isTop ? "top" : ""}">
    <div class="price">${esc(price)}</div>
    <div class="body">
      <div class="title">${esc(c.title || "—")}</div>
      <div class="meta">${esc(c.rule_name || "")}${c.seller ? ` · 卖家 ${esc(c.seller)}` : ""}
        ${c.state === "polling" ? ' · <span class="gold-t">轮询兜底</span>' : c.state === "live" ? ' · <span style="color:var(--blue-soft)">Live</span>' : ""}
        ${c.reason === "renotify" ? ' · <span class="gold-t">复提醒</span>' : ""}</div>
      ${mods ? `<div class="mods">${mods}</div>` : ""}
    </div>
    <div class="acts">
      <button class="btn xs" data-ack="${esc(c.listing_id)}">已阅</button>
      ${c.web_url ? `<button class="btn xs" data-open="${esc(c.web_url)}">直达市集</button>` : ""}
      ${c.whisper ? `<button class="btn xs ghost" data-whisper="${esc(c.whisper)}">密语</button>` : ""}
    </div></div>`;
}

function renderHits() {
  const html = S.cards.length
    ? S.cards.map((c, i) => hitHtml(c, i === 0)).join("")
    : `<div class="empty"><span class="big">◎</span>暂无命中</div>`;
  $("hits-list").innerHTML = html;
  $("dash-hits").innerHTML = S.cards.length
    ? S.cards.slice(0, 5).map((c, i) => hitHtml(c, i === 0)).join("")
    : `<div class="empty"><span class="big">◎</span>暂无命中</div>`;
}

document.addEventListener("click", async (e) => {
  const t = e.target;
  if (t.dataset?.ack) {
    await api("/api/trade/acknowledge", { method: "POST", body: { listing_id: t.dataset.ack } });
    loadCards(); loadStatus();
  } else if (t.dataset?.open) {
    window.open(t.dataset.open, "_blank");
  } else if (t.dataset?.whisper) {
    try { await navigator.clipboard.writeText(t.dataset.whisper); toast("密语已复制", "ok"); }
    catch { toast("复制失败，请手动选择", "err"); }
  }
});

/* ================================================================== 市集监控 */
function renderStatusFilters() {
  const filters = S.meta?.status_filters || {};
  $("r-status").innerHTML = Object.entries(filters)
    .map(([k, label]) => `<label class="switch"><input type="checkbox" data-status="${esc(k)}"><span>${esc(label)}</span></label>`)
    .join("");
}

function collectRuleForm() {
  const status = {};
  document.querySelectorAll("#r-status input[data-status]").forEach((el) => {
    if (el.checked) status[el.dataset.status] = true;
  });
  const query_data = {
    name: $("r-itemname").value.trim(),
    type_name: $("r-type").value.trim(),
    price: {
      min_price: $("r-pmin").value === "" ? null : Number($("r-pmin").value),
      max_price: $("r-pmax").value === "" ? null : Number($("r-pmax").value),
      currency: $("r-currency").value,
    },
    status,
    ilvl_min: $("r-ilvl").value === "" ? null : Number($("r-ilvl").value),
    online_only: true, sort_by: "price", sort_dir: "asc",
  };
  if (S.chosenStats.length) {
    query_data.stat_groups = [{
      kind: "and",
      filters: S.chosenStats.map((s) => ({ stat_id: s.stat_id, min_value: s.min_value ?? null, label: s.display })),
    }];
  }
  return {
    name: $("r-name").value.trim() || $("r-itemname").value.trim() || $("r-type").value.trim() || "新规则",
    enabled: true, query_data,
    ...(S.editingRule ? { rule_id: S.editingRule } : {}),
  };
}

function resetRuleForm() {
  ["r-name", "r-itemname", "r-type", "r-pmin", "r-pmax", "r-ilvl"].forEach((id) => ($(id).value = ""));
  $("r-currency").value = "divine";
  document.querySelectorAll("#r-status input").forEach((el) => (el.checked = false));
  S.chosenStats = []; S.editingRule = null;
  renderChosenStats();
  $("r-editing").textContent = "";
  updatePriceHint();
}

function updatePriceHint() {
  const min = Number($("r-pmin").value || 0);
  const cur = $("r-currency").value;
  const high = cur === "mirror" || ((cur === "divine" || cur === "exalted") && min >= 8);
  $("r-price-hint").innerHTML = high
    ? `<b>高价档位已启用精准筛选</b>：min_price 会下沉到官方查询，服务端先滤掉便宜单，不会被大量低价挂单淹没。`
    : `目标价进入高神圣 / 镜子档位（≥ 8 神圣或任意镜子价）时，会自动改走精准筛选。`;
}
["r-pmin", "r-currency"].forEach((id) => document.addEventListener("input", (e) => {
  if (e.target.id === id) updatePriceHint();
}));

function renderChosenStats() {
  $("r-stat-chosen").innerHTML = S.chosenStats.length
    ? S.chosenStats.map((s, i) => `<span class="chip">${esc(s.display)}${s.min_value != null ? ` ≥ ${s.min_value}` : ""}
        <button data-rmstat="${i}">×</button></span>`).join("")
    : `<span class="muted small">未选择词缀</span>`;
}
document.addEventListener("click", (e) => {
  const i = e.target.dataset?.rmstat;
  if (i !== undefined) { S.chosenStats.splice(Number(i), 1); renderChosenStats(); }
});

$("r-stat-search").addEventListener("click", async () => {
  const q = $("r-stat-q").value.trim();
  if (!q) return;
  try {
    const r = await api(`/api/catalog/stats?q=${encodeURIComponent(q)}&limit=8`);
    S.statResults = r.results || [];
    $("r-stat-results").innerHTML = S.statResults.length
      ? S.statResults.map((s, i) => `<button class="btn xs" data-addstat="${i}">${esc(s.display)}
          <span class="muted">[${esc(s.kind)}] ${Math.round(s.score)}</span></button>`).join("")
      : `<span class="muted small">没有匹配的词缀</span>`;
  } catch (err) { toast(`词缀搜索失败：${err.message}`, "err"); }
});
document.addEventListener("click", (e) => {
  const i = e.target.closest("[data-addstat]")?.dataset?.addstat;
  if (i === undefined) return;
  const s = S.statResults[Number(i)];
  if (!s) return;
  const min = $("r-stat-min").value;
  S.chosenStats.push({ stat_id: s.stat_id, display: s.display, min_value: min === "" ? null : Number(min) });
  renderChosenStats();
  $("r-stat-min").value = "";
});

$("r-save").addEventListener("click", async () => {
  const body = collectRuleForm();
  if (!body.query_data.name && !body.query_data.type_name && !body.query_data.stat_groups) {
    return toast("请至少填写物品名、底子名或词缀条件", "warn");
  }
  try {
    if (S.editingRule) {
      await api(`/api/trade/rules/${S.editingRule}`, { method: "PUT", body });
      toast("规则已更新并重启", "ok");
    } else {
      await api("/api/trade/rules", { method: "POST", body });
      toast("规则已创建并启动", "ok");
    }
    resetRuleForm(); loadRules(); loadStatus();
  } catch (err) { toast(`保存失败：${err.message}`, "err"); }
});

$("r-reset").addEventListener("click", resetRuleForm);

$("r-test").addEventListener("click", async () => {
  const body = collectRuleForm();
  $("test-result").innerHTML = `<div class="empty">正在搜索…</div>`;
  try {
    const r = await api("/api/trade/search", { method: "POST", body: { query_data: body.query_data, limit: 10 } });
    const ls = r.listings || [];
    $("test-result").innerHTML = `
      <div class="row" style="margin-bottom:9px">
        <span class="badge blue">共 ${fmt(r.search?.total)} 条命中</span>
        <span class="badge">取回 ${ls.length} 条</span>
        ${r.high_value_mode ? `<span class="badge gold">精准神圣筛选</span>` : ""}
        <span class="muted small">${esc(r.describe || "")}</span>
        ${r.search?.web_url ? `<button class="btn xs" data-open="${esc(r.search.web_url)}">在浏览器打开</button>` : ""}
      </div>
      ${ls.length ? ls.map((l) => hitHtml({ ...l, rule_name: "试搜" })).join("") : `<div class="empty">没有符合条件的挂单</div>`}`;
  } catch (err) {
    $("test-result").innerHTML = `<div class="empty"><span class="big">⚠</span>${esc(err.message)}</div>`;
  }
});

async function loadRules() {
  try {
    const r = await api("/api/trade/rules");
    S.rules = r.rules || [];
    const workers = S.status?.monitor?.workers || [];
    $("rules-count").textContent = `${S.rules.length} 条`;
    $("rules-list").innerHTML = S.rules.length
      ? S.rules.map((rule) => {
        const w = workers.find((x) => x.rule_id === rule.rule_id);
        const state = w?.state || (rule.enabled ? "starting" : "idle");
        const cls = { live: "live", polling: "warn", error: "err", starting: "warn" }[state] || "";
        const label = { live: "Live 推送", polling: "轮询兜底", error: "异常", starting: "启动中", stopped: "已停止", idle: "未启动" }[state] || state;
        return `<div class="hit" style="border-left-color:var(--blue-dim)">
          <div class="body">
            <div class="title"><span class="dot ${cls}"></span> ${esc(rule.name)}</div>
            <div class="meta mono">${esc(rule.describe || "")}</div>
            <div class="meta">${esc(label)}${w ? ` · 事件 ${w.events} · 命中 ${w.hits}${w.degradations ? ` · 降级 ${w.degradations} 次` : ""}` : ""}
              ${w?.last_error ? ` · <span style="color:var(--danger)">${esc(w.last_error.slice(0, 60))}</span>` : ""}</div>
          </div>
          <div class="acts">
            <button class="btn xs" data-toggle="${esc(rule.rule_id)}" data-on="${rule.enabled}">${rule.enabled ? "停止" : "启动"}</button>
            <button class="btn xs" data-edit="${esc(rule.rule_id)}">编辑</button>
            <button class="btn xs danger" data-del="${esc(rule.rule_id)}">删除</button>
          </div></div>`;
      }).join("")
      : `<div class="empty"><span class="big">◎</span>还没有规则 —— 在上方填写条件后点「保存并启动」</div>`;
  } catch (err) { toast(`载入规则失败：${err.message}`, "err"); }
}

document.addEventListener("click", async (e) => {
  const t = e.target;
  if (t.dataset?.toggle) {
    const on = t.dataset.on === "true";
    await api(`/api/trade/rules/${t.dataset.toggle}/toggle?enabled=${!on}`, { method: "POST" });
    loadRules(); loadStatus();
  } else if (t.dataset?.del) {
    if (!confirm("确定删除这条规则？")) return;
    await api(`/api/trade/rules/${t.dataset.del}`, { method: "DELETE" });
    toast("规则已删除", "ok"); loadRules(); loadStatus();
  } else if (t.dataset?.edit) {
    const rule = S.rules.find((r) => r.rule_id === t.dataset.edit);
    if (!rule) return;
    const q = rule.query_data || {};
    S.editingRule = rule.rule_id;
    $("r-name").value = rule.name || "";
    $("r-itemname").value = q.name || "";
    $("r-type").value = q.type_name || "";
    $("r-pmin").value = q.price?.min_price ?? "";
    $("r-pmax").value = q.price?.max_price ?? "";
    $("r-currency").value = q.price?.currency || "divine";
    $("r-ilvl").value = q.ilvl_min ?? "";
    document.querySelectorAll("#r-status input[data-status]").forEach((el) => {
      el.checked = !!(q.status || {})[el.dataset.status];
    });
    S.chosenStats = ((q.stat_groups || [])[0]?.filters || []).map((f) => ({
      stat_id: f.stat_id, display: f.label || f.stat_id, min_value: f.min_value ?? null,
    }));
    renderChosenStats(); updatePriceHint();
    $("r-editing").textContent = `正在编辑：${rule.name}`;
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
});

async function loadCards() {
  try { const r = await api("/api/trade/cards?limit=50"); S.cards = r.cards || []; renderHits(); }
  catch { /* 静默 */ }
}

$("tb-ack-all").addEventListener("click", async () => {
  await api("/api/trade/acknowledge", { method: "POST", body: {} });
  toast("已全部标记为已阅", "ok"); loadCards(); loadStatus();
});
$("tb-refresh").addEventListener("click", () => { loadStatus(); loadCards(); loadRules(); toast("已刷新"); });

/* ================================================================== 金币倒货 */
async function loadGold(force = false) {
  const g = S.cfg?.gold || {};
  $("g-budget").value = g.budget_gold ?? 100000;
  $("g-fee").value = g.npc_fee_pct ?? 20;
  $("g-hops").value = String(g.max_hops ?? 3);
  $("g-minroi").value = g.min_roi_pct ?? 3;
  $("g-sort").value = g.sort_by || "gold_efficiency";
  $("g-liq").value = g.min_liquidity ?? 8;
  await Promise.all([loadRoutes(force), loadRates(force)]);
}

async function loadRoutes(force = false) {
  $("g-routes").innerHTML = `<div class="empty">正在计算…</div>`;
  try {
    const r = await api(`/api/gold/routes?force=${force}`);
    const routes = r.routes || [];
    $("g-count").textContent = `${routes.length} 条`;
    $("g-stats").innerHTML = `
      <div class="stat-box"><div class="label">金币 / 神圣石</div><div class="value gold">${fmt(r.gold_per_divine)}</div>
        <div class="sub">换算基准</div></div>
      <div class="stat-box"><div class="label">投入预算</div><div class="value">${fmt(r.budget_gold)}</div>
        <div class="sub">金币</div></div>
      <div class="stat-box"><div class="label">最佳每万金币收益</div>
        <div class="value ${routes[0]?.gold_efficiency > 0 ? "pos" : "neg"}">${routes[0] ? (routes[0].gold_efficiency > 0 ? "+" : "") + fmt(routes[0].gold_efficiency, 4) : "—"}</div>
        <div class="sub">神圣石 / 万金</div></div>
      <div class="stat-box"><div class="label">汇率更新</div><div class="value" style="font-size:14px">${ago(r.rates_updated_at)}</div>
        <div class="sub">${esc((r.rate_sources || [])[0]?.ok ? "poe2scout 实时" : "内置兜底 / 缓存")}</div></div>`;

    $("g-routes").innerHTML = routes.length
      ? routes.map((rt) => `<div class="route">
          <div class="head">
            <span class="badge ${rt.hops === 2 ? "blue" : "gold"}">${rt.hops} 步</span>
            <span class="path">${esc(rt.path_labels || rt.path)}</span>
            ${rt.liquidity ? `<span class="badge small">流动性 ${fmt(rt.liquidity)}</span>` : `<span class="badge warn">无盘口数据</span>`}
          </div>
          <div class="nums">
            <div>每万金币收益<b class="${rt.gold_efficiency > 0 ? "pos" : "neg"}">${rt.gold_efficiency > 0 ? "+" : ""}${fmt(rt.gold_efficiency, 4)}</b></div>
            <div>ROI<b class="${rt.roi_pct > 0 ? "pos" : "neg"}">${rt.roi_pct > 0 ? "+" : ""}${fmt(rt.roi_pct, 1)}%</b></div>
            <div>净收益<b class="${rt.profit_divine > 0 ? "pos" : "neg"}">${rt.profit_divine > 0 ? "+" : ""}${fmt(rt.profit_divine, 3)} div</b></div>
            <div>投入<b>${fmt(rt.gold_in)} 金</b></div>
          </div>
          <div class="steps">${(rt.steps || []).map((s, i) =>
            `${i + 1}. <b>${esc(s.venue)}</b>：${fmt(s.from_amount, 2)} ${esc(s.from_currency)} → ${fmt(s.to_amount, 4)} ${esc(s.to_currency)}
             <span class="muted">${esc(s.note || "")}</span>`).join("<br>")}</div>
          ${(rt.warnings || []).length ? `<div class="warn-list">⚠ ${rt.warnings.map(esc).join("；")}</div>` : ""}
        </div>`).join("")
      : `<div class="empty"><span class="big">◆</span>当前行情下没有满足 ROI 门槛的路线<br><span class="small">可以调低「最低 ROI」或等待盘口变化</span></div>`;
  } catch (err) {
    $("g-routes").innerHTML = `<div class="empty"><span class="big">⚠</span>${esc(err.message)}</div>`;
  }
}

async function loadRates(force = false) {
  try {
    const r = await api(`/api/gold/rates?force=${force}`);
    $("g-rate-age").textContent = ago(r.updated_at);
    const quotes = (r.quotes || []).filter((q) => q.divine_value > 0).slice(0, 40);
    $("g-rates").innerHTML = `<table><thead><tr><th>通货</th><th class="num">神圣价</th><th class="num">混乱价</th><th class="num">盘口</th><th>来源</th></tr></thead>
      <tbody>${quotes.map((q) => `<tr><td>${esc(q.label || q.key)}</td>
        <td class="num">${fmt(q.divine_value, q.divine_value < 1 ? 5 : 2)}</td>
        <td class="num">${q.chaos_value ? fmt(q.chaos_value, 2) : "—"}</td>
        <td class="num">${q.listed ? fmt(q.listed) : "—"}</td>
        <td><span class="badge small ${q.source === "poe2scout" ? "ok" : "warn"}">${esc(q.source)}</span></td></tr>`).join("")}</tbody></table>`;
  } catch (err) {
    $("g-rates").innerHTML = `<div class="empty">${esc(err.message)}</div>`;
  }
  const npc = S.meta?.npc_gold_prices || {};
  $("g-npc").innerHTML = `<table><thead><tr><th>通货</th><th class="num">金币单价</th><th></th></tr></thead>
    <tbody>${Object.entries(npc).map(([k, v]) => `<tr><td>${esc(k)}</td>
      <td class="num"><input type="number" value="${v}" data-npc="${esc(k)}" style="width:110px;text-align:right"></td>
      <td><button class="btn xs" data-npcsave="${esc(k)}">保存</button></td></tr>`).join("")}</tbody></table>`;
}

document.addEventListener("click", async (e) => {
  const key = e.target.dataset?.npcsave;
  if (!key) return;
  const input = document.querySelector(`input[data-npc="${key}"]`);
  try {
    await api("/api/gold/npc-price", { method: "POST", body: { key, gold_price: Number(input.value) } });
    toast(`${key} 单价已更新`, "ok"); loadRoutes();
  } catch (err) { toast(err.message, "err"); }
});

$("g-calc").addEventListener("click", async () => {
  try {
    await patchConfig({
      gold: {
        budget_gold: Number($("g-budget").value), npc_fee_pct: Number($("g-fee").value),
        max_hops: Number($("g-hops").value), min_roi_pct: Number($("g-minroi").value),
        sort_by: $("g-sort").value, min_liquidity: Number($("g-liq").value),
      },
    });
    await loadConfig();
    await loadRoutes(true);
    toast("已按新参数重新计算", "ok");
  } catch (err) { toast(err.message, "err"); }
});

/* ================================================================== 热键 */
async function loadHotkey() {
  const hk = S.cfg?.hotkey || {};
  $("hk-item").value = hk.item_page || "Alt+W";
  $("hk-mods").value = hk.modifiers_page || "Alt+E";
  $("hk-fill").value = hk.monitor_fill || "Alt+Q";
  $("hk-enabled").checked = !!hk.enabled;
  $("hk-fg").checked = !!hk.only_when_poe_foreground;
  $("hk-restore").checked = !!hk.restore_clipboard;
  $("hk-browser").checked = !!hk.open_browser;
  try {
    const st = await api("/api/hotkey/status");
    $("hk-status").innerHTML = `
      <div class="row" style="margin-bottom:9px">
        <span class="badge ${st.running ? "ok" : st.platform_supported ? "warn" : "err"}">
          <span class="dot ${st.running ? "ok" : "warn"}"></span>${st.running ? "消息循环运行中" : st.platform_supported ? "未启动" : "非 Windows 平台"}</span>
        ${st.platform_supported ? `<span class="badge ${st.poe_foreground ? "ok" : ""}">${st.poe_foreground ? "PoE2 在前台" : "PoE2 不在前台"}</span>` : ""}
        <span class="muted small">${st.only_when_foreground ? "仅游戏前台生效" : "全局生效"}</span>
      </div>
      ${(st.hotkeys || []).map((h) => `<div class="kv"><span class="k">${esc(h.action)}</span>
        <span class="v">${esc(h.combo)} ${h.registered ? '<span class="badge ok small">已注册</span>'
          : `<span class="badge err small">${esc(h.error || "未注册")}</span>`}</span></div>`).join("")}
      ${!st.platform_supported ? `<div class="note warn" style="margin-top:9px">当前是开发机（非 Windows）：全局热键不可用，但下方「手动解析」可完整测试解析与跳转逻辑。打包到 Windows 后热键自动生效。</div>` : ""}`;
  } catch (err) { $("hk-status").innerHTML = `<div class="empty">${esc(err.message)}</div>`; }
}

$("hk-apply").addEventListener("click", async () => {
  try {
    await patchConfig({
      hotkey: {
        enabled: $("hk-enabled").checked, item_page: $("hk-item").value.trim(),
        modifiers_page: $("hk-mods").value.trim(), monitor_fill: $("hk-fill").value.trim(),
        only_when_poe_foreground: $("hk-fg").checked, restore_clipboard: $("hk-restore").checked,
        open_browser: $("hk-browser").checked,
      },
    });
    await loadConfig();
    const r = await api("/api/hotkey/restart", { method: "POST" });
    toast(r.ok ? "热键已重新注册" : "热键未能注册（可能被占用或非 Windows）", r.ok ? "ok" : "warn");
    loadHotkey();
  } catch (err) { toast(err.message, "err"); }
});

async function runHotkey(action) {
  const text = $("hk-text").value.trim();
  $("hk-result").innerHTML = `<div class="empty">解析中…</div>`;
  try {
    const r = await api("/api/hotkey/trigger", { method: "POST", body: { action, text: text || undefined } });
    renderHotkeyResult(r);
  } catch (err) { $("hk-result").innerHTML = `<div class="empty"><span class="big">⚠</span>${esc(err.message)}</div>`; }
}
$("hk-parse-item").addEventListener("click", () => runHotkey("item_page"));
$("hk-parse-mods").addEventListener("click", () => runHotkey("modifiers_page"));

function renderHotkeyResult(r) {
  if (!r?.ok) {
    return ($("hk-result").innerHTML = `<div class="empty"><span class="big">⚠</span>${esc(r?.error || "解析失败")}
      ${r?.raw_preview ? `<div class="log" style="margin-top:9px;text-align:left">${esc(r.raw_preview)}</div>` : ""}</div>`);
  }
  const it = r.item || {}, tg = r.targets || {};
  $("hk-result").innerHTML = `
    <div class="row" style="margin-bottom:10px">
      <span class="badge gold">${esc(it.display_name)}</span>
      <span class="badge">${esc(it.rarity)}</span>
      <span class="badge blue">${esc(it.defence_label)}</span>
      ${it.corrupted ? `<span class="badge err">腐化</span>` : ""}
      ${it.is_english ? `<span class="badge">英文文本</span>` : ""}
      ${it.mixed_language ? `<span class="badge warn">中英混合</span>` : ""}
      <span class="muted small">解析 ${r.parse_ms} ms${r.clipboard_ms ? ` · 剪贴板 ${r.clipboard_ms} ms` : ""}</span>
    </div>
    <div class="grid c2">
      <div>
        <div class="kv"><span class="k">类别</span><span class="v">${esc(it.item_class || "—")}</span></div>
        <div class="kv"><span class="k">底子</span><span class="v">${esc(it.base_type || "—")}</span></div>
        <div class="kv"><span class="k">物品等级</span><span class="v">${it.item_level ?? "—"}</span></div>
        <div class="kv"><span class="k">防御</span><span class="v">护甲 ${it.armour ?? "—"} / 闪避 ${it.evasion ?? "—"} / 能护 ${it.energy_shield ?? "—"}</span></div>
        <div class="kv"><span class="k">品质</span><span class="v">${it.quality != null ? it.quality + "%" : "—"}</span></div>
      </div>
      <div>
        <div class="kv"><span class="k">固定词缀</span><span class="v">${(it.implicit_mods || []).map(esc).join("<br>") || "—"}</span></div>
        <div class="kv"><span class="k">明确词缀</span><span class="v">${(it.explicit_mods || []).map(esc).join("<br>") || "—"}</span></div>
        ${(it.crafted_mods || []).length ? `<div class="kv"><span class="k">工艺</span><span class="v">${it.crafted_mods.map(esc).join("<br>")}</span></div>` : ""}
      </div>
    </div>
    <div class="row" style="margin-top:12px">
      <button class="btn" data-open="${esc(tg.item?.url || "")}">打开物品页</button>
      <button class="btn primary" data-open="${esc(tg.modifiers?.url || "")}">打开做装词缀池</button>
      <button class="btn gold" data-open="${esc(r.trade_url || "")}">市集搜同款</button>
      <div style="flex:1"></div>
      <button class="btn" id="hk-to-rule">回填为监控规则</button>
    </div>
    <div class="note" style="margin-top:10px">
      词缀池页面：<code>${esc(tg.modifiers?.pool_slug || "—")}</code>
      ${tg.modifiers?.note ? ` — ${esc(tg.modifiers.note)}` : ""}
      ${tg.modifiers?.fallback ? ` <span class="badge warn small">退化匹配</span>` : ""}
    </div>
    ${(r.stat_matches || []).length ? `<div class="card" style="margin-top:10px;margin-bottom:0"><h3>词缀对齐结果</h3>
      <table><thead><tr><th>游戏内文本</th><th>对齐到</th><th>stat_id</th><th class="num">分数</th></tr></thead>
      <tbody>${r.stat_matches.map((m) => `<tr><td>${esc(m.source_text)}</td><td>${esc(m.display)}</td>
        <td class="mono small">${esc(m.stat_id)}</td><td class="num">${Math.round(m.score)}</td></tr>`).join("")}</tbody></table></div>` : ""}`;

  const btn = $("hk-to-rule");
  if (btn) btn.addEventListener("click", async () => {
    try {
      const res = await api("/api/hotkey/to-rule", { method: "POST", body: { index: 0, create: true } });
      toast("已创建监控规则并启动", "ok");
      loadRules(); loadStatus();
    } catch (err) { toast(err.message, "err"); }
  });
}

/* ================================================================== 词库 */
async function loadCatalogStatus() {
  try {
    const st = await api("/api/catalog/status");
    $("cat-status").innerHTML = `
      <div class="grid c4" style="margin-bottom:10px">
        <div class="stat-box"><div class="label">物品条目</div><div class="value blue">${fmt(st.items)}</div></div>
        <div class="stat-box"><div class="label">词缀条目</div><div class="value blue">${fmt(st.stats)}</div></div>
        <div class="stat-box"><div class="label">通货条目</div><div class="value gold">${fmt(st.currencies)}</div></div>
        <div class="stat-box"><div class="label">构建时间</div><div class="value" style="font-size:14px">${ago(st.built_at)}</div></div>
      </div>
      ${(st.sources || []).length ? `<table><thead><tr><th>服务器</th><th>数据</th><th>来源</th><th class="num">条数</th><th>说明</th></tr></thead>
        <tbody>${st.sources.map((s) => `<tr><td>${esc(s.realm)}</td><td>${esc(s.kind)}</td>
          <td><span class="badge small ${s.source === "network" ? "ok" : s.source === "empty" ? "err" : "warn"}">${esc(s.source)}</span></td>
          <td class="num">${fmt(s.count)}</td><td class="muted small">${esc(s.error || "—")}</td></tr>`).join("")}</tbody></table>`
        : `<div class="muted small">词库尚未加载完成</div>`}`;
  } catch (err) { $("cat-status").innerHTML = `<div class="empty">${esc(err.message)}</div>`; }
}

$("cat-refresh").addEventListener("click", async () => {
  $("cat-status").innerHTML = `<div class="empty">正在拉取三端词库（首次可能需要一会儿）…</div>`;
  try { await api("/api/catalog/refresh?force=true", { method: "POST" }); toast("词库已刷新", "ok"); loadCatalogStatus(); }
  catch (err) { toast(`刷新失败：${err.message}`, "err"); loadCatalogStatus(); }
});

$("cat-item-go").addEventListener("click", async () => {
  const q = $("cat-item-q").value.trim();
  if (!q) return;
  $("cat-item-res").innerHTML = `<div class="empty">搜索中…</div>`;
  try {
    const sub = $("cat-subtype").value;
    const r = await api(`/api/catalog/items?q=${encodeURIComponent(q)}&limit=20${sub ? `&subtype=${sub}` : ""}`);
    $("cat-item-res").innerHTML = (r.results || []).length
      ? `<table><thead><tr><th>显示名</th><th>英文</th><th>繁中</th><th>子类型</th><th class="num">分数</th></tr></thead>
        <tbody>${r.results.map((x) => `<tr><td><b>${esc(x.display)}</b>${x.unique ? ' <span class="badge gold small">独特</span>' : ""}</td>
          <td class="small">${esc(x.name_en || "—")}</td><td class="small">${esc(x.name_tw || "—")}</td>
          <td><span class="badge small">${esc(x.subtype)}</span></td>
          <td class="num">${Math.round(x.score)}</td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">没有匹配结果${$("cat-subtype").value ? "（子类型护栏可能已拦截跨类匹配）" : ""}</div>`;
  } catch (err) { $("cat-item-res").innerHTML = `<div class="empty">${esc(err.message)}</div>`; }
});

$("cat-stat-go").addEventListener("click", async () => {
  const q = $("cat-stat-q").value.trim();
  if (!q) return;
  $("cat-stat-res").innerHTML = `<div class="empty">搜索中…</div>`;
  try {
    const kind = $("cat-stat-kind").value;
    const r = await api(`/api/catalog/stats?q=${encodeURIComponent(q)}&limit=20${kind ? `&kinds=${kind}` : ""}`);
    $("cat-stat-res").innerHTML = (r.results || []).length
      ? `<table><thead><tr><th>词缀</th><th>英文</th><th>类型</th><th class="num">分数</th></tr></thead>
        <tbody>${r.results.map((x) => `<tr><td><b>${esc(x.display)}</b></td><td class="small">${esc(x.text_en || "—")}</td>
          <td><span class="badge small">${esc(x.kind)}</span></td><td class="num">${Math.round(x.score)}</td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">没有匹配结果</div>`;
  } catch (err) { $("cat-stat-res").innerHTML = `<div class="empty">${esc(err.message)}</div>`; }
});

["cat-item-q", "cat-stat-q", "r-stat-q"].forEach((id) => {
  const el = $(id);
  if (el) el.addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    ({ "cat-item-q": "cat-item-go", "cat-stat-q": "cat-stat-go", "r-stat-q": "r-stat-search" })[id] &&
      $({ "cat-item-q": "cat-item-go", "cat-stat-q": "cat-stat-go", "r-stat-q": "r-stat-search" }[id]).click();
  });
});

/* ================================================================== 浮窗 */
async function loadOverlay() {
  const o = S.cfg?.overlay || {}, n = S.cfg?.notify || {};
  $("ov-x").value = o.x ?? 40; $("ov-y").value = o.y ?? 40;
  $("ov-w").value = o.width ?? 430; $("ov-h").value = o.height ?? 132;
  $("ov-op").value = o.opacity ?? 92; $("ov-op-val").textContent = `${o.opacity ?? 92}%`;
  $("ov-font").value = o.font_size ?? 13;
  $("ov-enabled").checked = !!o.enabled; $("ov-hc").checked = !!o.high_contrast;
  $("ov-ct").checked = !!o.click_through_idle; $("ov-top").checked = o.always_on_top !== false;
  $("nf-style").value = n.sound_style || "gold_bell";
  $("nf-vol").value = n.volume ?? 70; $("nf-vol-val").textContent = `${n.volume ?? 70}%`;
  $("nf-throttle").value = n.throttle_seconds ?? 2;
  $("nf-sound").checked = !!n.sound_enabled; $("nf-toast").checked = !!n.windows_toast;
  $("nf-discord").value = n.discord_webhook || "";
  renderOverlayState();
  try {
    const info = await api("/api/notify/sound-info");
    $("nf-info").textContent = `当前音效：${info.tones.map((t) => `${Math.round(t.freq)}Hz`).join(" → ")}，时长 ${info.duration}s，${fmt(info.bytes)} 字节内存波形（${info.sample_rate}Hz 采样）`;
  } catch { /* 忽略 */ }
}

async function renderOverlayState() {
  try {
    const st = await api("/api/overlay/state");
    $("ov-state").textContent = st.platform_supported
      ? `${st.running ? "运行中" : "未启动"} · ${st.total ? `${st.index}/${st.total}` : "无卡片"}`
      : "非 Windows：仅预览";
    const c = st.card;
    $("ov-preview").innerHTML = c
      ? `<div class="overlay-preview">
          <div class="op-top"><span class="op-price">${esc(c.price)}</span><span class="op-title">${esc(c.title)}</span></div>
          <div class="op-meta">${esc(c.rule_name || "")}${c.seller ? ` · ${esc(c.seller)}` : ""}${c.state === "polling" ? " · 轮询兜底" : c.state === "live" ? " · Live" : ""}</div>
          ${(c.mods || []).length ? `<div class="op-mods">${c.mods.map(esc).join(" | ")}</div>` : ""}
          <div class="op-bar">
            <button class="btn xs" data-ack="${esc(c.listing_id)}">已阅</button>
            <button class="btn xs" data-open="${esc(c.web_url || "")}">直达市集</button>
            <span class="pager">${st.total > 1 ? `◀ ${st.index}/${st.total} ▶` : `${st.index}/${st.total}`}</span>
          </div></div>`
      : `<div class="overlay-preview"><div class="op-meta" style="text-align:center;padding:16px 0">监控中 · 暂无命中</div></div>`;
    if (!st.platform_supported && st.error) {
      $("ov-preview").innerHTML += `<div class="note warn" style="margin-top:9px">${esc(st.error)}</div>`;
    }
  } catch { /* 忽略 */ }
}

$("ov-op").addEventListener("input", (e) => ($("ov-op-val").textContent = `${e.target.value}%`));
$("nf-vol").addEventListener("input", (e) => ($("nf-vol-val").textContent = `${e.target.value}%`));
$("ov-prev").addEventListener("click", async () => { await api("/api/overlay/navigate", { method: "POST", body: { delta: -1 } }); renderOverlayState(); });
$("ov-next").addEventListener("click", async () => { await api("/api/overlay/navigate", { method: "POST", body: { delta: 1 } }); renderOverlayState(); });
["show", "hide", "clear", "restart"].forEach((a) => {
  const el = $(`ov-${a}`);
  if (el) el.addEventListener("click", async () => {
    await api("/api/overlay/control", { method: "POST", body: { action: a } });
    renderOverlayState(); toast(`浮窗：${a}`);
  });
});

$("ov-apply").addEventListener("click", async () => {
  try {
    await patchConfig({
      overlay: {
        enabled: $("ov-enabled").checked, x: Number($("ov-x").value), y: Number($("ov-y").value),
        width: Number($("ov-w").value), height: Number($("ov-h").value), opacity: Number($("ov-op").value),
        high_contrast: $("ov-hc").checked, click_through_idle: $("ov-ct").checked,
        always_on_top: $("ov-top").checked, font_size: Number($("ov-font").value),
      },
    });
    await loadConfig(); toast("浮窗设置已应用", "ok"); renderOverlayState();
  } catch (err) { toast(err.message, "err"); }
});

$("nf-apply").addEventListener("click", async () => {
  try {
    await patchConfig({
      notify: {
        sound_enabled: $("nf-sound").checked, volume: Number($("nf-vol").value),
        sound_style: $("nf-style").value, throttle_seconds: Number($("nf-throttle").value),
        windows_toast: $("nf-toast").checked, discord_webhook: $("nf-discord").value.trim(),
      },
    });
    await loadConfig(); toast("通知设置已保存", "ok"); loadOverlay();
  } catch (err) { toast(err.message, "err"); }
});

$("nf-preview").addEventListener("click", async () => {
  try {
    const r = await api("/api/notify/preview", { method: "POST", body: { style: $("nf-style").value, volume: Number($("nf-vol").value) } });
    toast(r.played ? `已播放（${r.backend}）` : `未播放：${r.reason}`, r.played ? "ok" : "warn");
  } catch (err) { toast(err.message, "err"); }
});

$("nf-test-discord").addEventListener("click", async () => {
  try {
    await patchConfig({ notify: { discord_webhook: $("nf-discord").value.trim() } });
    const r = await api("/api/notify/test-discord", { method: "POST" });
    toast(r.sent ? "Discord 测试消息已发送" : `发送失败：${r.reason}`, r.sent ? "ok" : "err");
  } catch (err) { toast(err.message, "err"); }
});

/* ================================================================== 网络 */
async function loadNetwork() {
  const n = S.cfg?.network || {};
  document.querySelectorAll("#net-modes button").forEach((b) =>
    b.classList.toggle("on", b.dataset.mode === n.mode));
  $("net-manual").value = n.manual_url || "";
  $("net-ports").value = (n.probe_ports || []).join(", ");
  $("net-ipv4").checked = !!n.force_ipv4;
  $("net-localhost").checked = !!n.normalize_localhost;
  $("net-tls").checked = n.verify_tls !== false;
  $("net-manual").disabled = n.mode !== "manual";
  try {
    const r = await api("/api/network/resolve");
    $("net-resolve").innerHTML = `
      <div class="kv"><span class="k">当前档位</span><span class="v">${esc(r.mode)}</span></div>
      <div class="kv"><span class="k">解析来源</span><span class="v">${esc(r.source)}</span></div>
      <div class="kv"><span class="k">代理地址</span><span class="v">${esc(r.proxy_url || "直连（不使用代理）")}</span></div>
      <div class="kv"><span class="k">说明</span><span class="v">${esc(r.detail || "—")}</span></div>`;
  } catch (err) { $("net-resolve").innerHTML = `<div class="empty">${esc(err.message)}</div>`; }
}

document.querySelectorAll("#net-modes button").forEach((btn) => {
  btn.addEventListener("click", async () => {
    try {
      await patchConfig({ network: { mode: btn.dataset.mode } });
      await loadConfig(); loadNetwork();
      toast(`已切换到「${btn.textContent}」`, "ok");
    } catch (err) { toast(err.message, "err"); }
  });
});

$("net-apply").addEventListener("click", async () => {
  try {
    const ports = $("net-ports").value.split(/[,，\s]+/).map(Number).filter((n) => n > 0 && n < 65536);
    await patchConfig({
      network: {
        manual_url: $("net-manual").value.trim(), probe_ports: ports,
        force_ipv4: $("net-ipv4").checked, normalize_localhost: $("net-localhost").checked,
        verify_tls: $("net-tls").checked,
      },
    });
    await loadConfig(); loadNetwork(); toast("网络设置已应用", "ok");
  } catch (err) { toast(err.message, "err"); }
});

$("net-diag").addEventListener("click", async () => {
  $("net-diag-res").innerHTML = `<div class="empty">正在诊断（最多约 10 秒）…</div>`;
  try {
    const r = await api("/api/network/diagnose", { method: "POST" });
    $("net-diag-res").innerHTML = `
      <div class="note ${r.healthy === r.total ? "" : "warn"}"><b>诊断结论</b>：${esc(r.verdict)}</div>
      <table><thead><tr><th>目标</th><th>状态</th><th class="num">延迟</th><th>说明</th></tr></thead>
      <tbody>${(r.probes || []).map((p) => `<tr><td>${esc(p.name)}</td>
        <td><span class="badge ${p.ok ? "ok" : "err"}">${p.ok ? `HTTP ${p.status}` : "失败"}</span></td>
        <td class="num">${p.latency_ms != null ? p.latency_ms + " ms" : "—"}</td>
        <td class="muted small">${esc(p.error || "正常")}</td></tr>`).join("")}</tbody></table>`;
  } catch (err) { $("net-diag-res").innerHTML = `<div class="empty"><span class="big">⚠</span>${esc(err.message)}</div>`; }
});

/* ================================================================== 设置 */
function loadSettings() {
  const c = S.cfg; if (!c) return;
  const sel = $("s-realm");
  sel.innerHTML = (S.meta?.realms || []).map((r) =>
    `<option value="${esc(r.key)}">${esc(r.label)}</option>`).join("");
  sel.value = c.trade.realm;
  $("s-league").value = c.trade.league || "";
  $("s-sess").value = "";
  $("s-sess-state").textContent = c.trade.poesessid_set
    ? `已设置（${c.trade.poesessid}）。留空则保持不变。`
    : "仅保存在本地 data/config.json，不会上传任何服务器。";
  $("s-poll").value = c.trade.poll_interval;
  $("s-maxfetch").value = c.trade.max_fetch_per_round;
  $("s-dedupe").value = c.trade.dedupe_ttl_hours;
  $("s-renotify").value = c.trade.unseen_renotify_minutes;
  $("s-live").checked = !!c.trade.prefer_live;
  $("s-fallback").checked = !!c.trade.poll_fallback_on_error;
  $("s-reserve").value = Math.round(c.rate_limit.reserve_ratio * 100);
  $("s-reserve-val").textContent = `${Math.round(c.rate_limit.reserve_ratio * 100)}%`;
  $("s-interval").value = c.rate_limit.min_interval;
  $("s-yield").checked = !!c.rate_limit.yield_on_browser;
  $("s-lang").value = c.catalog.primary_lang;
  $("s-fuzzy").value = c.catalog.fuzzy_threshold;
  $("s-fuzzy-val").textContent = c.catalog.fuzzy_threshold;
  $("s-refresh").value = c.catalog.auto_refresh_hours;
  $("s-guard").checked = !!c.catalog.enforce_subtype_guard;
  $("s-opencc").checked = !!c.catalog.enable_opencc;
  $("s-slang").checked = !!c.catalog.enable_slang_alias;
  $("s-tray").checked = !!c.desktop.minimize_to_tray;
  $("s-trim").checked = !!c.desktop.trim_memory_on_minimize;
  $("s-single").checked = !!c.desktop.single_instance;
  $("s-paths").innerHTML = `数据目录：<code>${esc(S.meta?.data_dir || "—")}</code><br>日志目录：<code>${esc(S.meta?.log_dir || "—")}</code>`;

  const subSel = $("cat-subtype");
  if (subSel && subSel.options.length <= 1) {
    const subs = ["crossbow", "bow", "wand", "sceptre", "staff", "quarterstaff", "spear", "flail",
      "sword", "axe", "mace", "dagger", "claw", "quiver", "focus", "shield", "buckler",
      "helmet", "body_armour", "gloves", "boots", "ring", "amulet", "belt", "jewel", "flask", "currency"];
    subSel.innerHTML = `<option value="">不限子类型</option>` +
      subs.map((s) => `<option value="${s}">${s}</option>`).join("");
  }
}

$("s-reserve").addEventListener("input", (e) => ($("s-reserve-val").textContent = `${e.target.value}%`));
$("s-fuzzy").addEventListener("input", (e) => ($("s-fuzzy-val").textContent = e.target.value));
$("s-sess-show").addEventListener("click", () => {
  const el = $("s-sess");
  el.type = el.type === "password" ? "text" : "password";
});
$("s-league-detect").addEventListener("click", async () => {
  const btn = $("s-league-detect");
  const tip = $("s-league-state");
  btn.disabled = true;
  tip.textContent = "正在从官方拉取赛季列表…";
  try {
    const r = await api("/api/trade/leagues");
    if (!r.ok) { tip.textContent = `✗ 检测失败：${r.reason}`; return; }
    if (!r.leagues || !r.leagues.length) { tip.textContent = "官方未返回任何赛季"; return; }
    const cur = $("s-league").value.trim();
    if (!cur || r.stale) {
      // 当前填写的不在官方列表里 —— 多半是过期赛季，自动改成第一个正式联赛
      const pick = r.leagues.find((l) => !l.startsWith("HC ")) || r.leagues[0];
      $("s-league").value = pick;
      tip.textContent = `✓ 已自动切换到当前赛季「${pick}」（原填写的「${cur || "空"}」官方列表里没有）`;
    } else {
      tip.textContent = `✓ 当前赛季「${cur}」有效。官方可选：${r.leagues.join(" / ")}`;
    }
  } catch (err) {
    tip.textContent = `✗ 检测失败：${err.message}`;
  } finally {
    btn.disabled = false;
  }
});

$("s-sess-check").addEventListener("click", async () => {
  const val = $("s-sess").value.trim();
  try {
    if (val) { await patchConfig({ trade: { poesessid: val } }); await loadConfig(); }
    const r = await api("/api/trade/session");
    toast(r.ok ? `会话可用（${r.realm}）` : `不可用：${r.reason}`, r.ok ? "ok" : "err");
    $("s-sess-state").textContent = r.ok ? "✓ 会话验证通过" : `✗ ${r.reason}`;
  } catch (err) { toast(err.message, "err"); }
});

$("s-save").addEventListener("click", async () => {
  const patch = {
    trade: {
      realm: $("s-realm").value, league: $("s-league").value.trim(),
      poll_interval: Number($("s-poll").value), max_fetch_per_round: Number($("s-maxfetch").value),
      dedupe_ttl_hours: Number($("s-dedupe").value), unseen_renotify_minutes: Number($("s-renotify").value),
      prefer_live: $("s-live").checked, poll_fallback_on_error: $("s-fallback").checked,
    },
    rate_limit: {
      reserve_ratio: Number($("s-reserve").value) / 100, min_interval: Number($("s-interval").value),
      yield_on_browser: $("s-yield").checked,
    },
    catalog: {
      primary_lang: $("s-lang").value, fuzzy_threshold: Number($("s-fuzzy").value),
      auto_refresh_hours: Number($("s-refresh").value), enforce_subtype_guard: $("s-guard").checked,
      enable_opencc: $("s-opencc").checked, enable_slang_alias: $("s-slang").checked,
    },
    desktop: {
      minimize_to_tray: $("s-tray").checked, trim_memory_on_minimize: $("s-trim").checked,
      single_instance: $("s-single").checked,
    },
  };
  const sess = $("s-sess").value.trim();
  if (sess) patch.trade.poesessid = sess;
  try {
    await patchConfig(patch); await loadConfig(); loadSettings();
    toast("设置已保存，相关模块已热重载", "ok");
  } catch (err) { toast(`保存失败：${err.message}`, "err"); }
});

/* ================================================================== 加载 */
async function loadConfig() { S.cfg = await api("/api/config"); }
async function loadStatus() {
  try { S.status = await api("/api/status"); renderDash(); } catch { /* 静默 */ }
}

/* ------------------------------------------------------------------ SSE */
function connectSSE() {
  if (S.es) S.es.close();
  const es = new EventSource("/api/events");
  S.es = es;

  es.onopen = () => { $("sb-conn").innerHTML = '<span style="color:var(--ok)">●</span> 已连接'; };
  es.onerror = () => {
    $("sb-conn").innerHTML = '<span style="color:var(--danger)">●</span> 连接中断，重试中…';
  };

  const on = (type, fn) => es.addEventListener(type, (e) => {
    try { fn(JSON.parse(e.data)); } catch { /* 忽略 */ }
  });

  on("hello", (d) => { S.status = d.status; renderDash(); pushLog("已连接到后端事件流", "ok-line"); });
  on("hits", (d) => {
    const n = (d.cards || []).length;
    const top = d.top?.price?.display || "";
    pushLog(`命中 ${n} 条 · 规则「${d.rule_name}」· 最低价 ${top}`, "hit-line");
    toast(`命中 ${n} 条：${top}`, "ok");
    loadCards(); loadStatus(); renderOverlayState();
  });
  on("worker_state", (d) => {
    const s = d.status || {};
    const label = { live: "Live 已连接", polling: "降级为轮询兜底", error: "异常", starting: "启动中", stopped: "已停止" }[s.state] || s.state;
    pushLog(`规则 ${s.rule_id}：${label}${s.detail ? ` — ${s.detail}` : ""}`,
      s.state === "error" ? "err-line" : s.state === "live" ? "ok-line" : "");
    loadStatus(); loadRules();
  });
  on("catalog_loading", () => pushLog("正在拉取三端词库…"));
  on("catalog_ready", (d) => {
    pushLog(`词库就绪：${d.stats?.items} 物品 / ${d.stats?.stats} 词缀`, "ok-line");
    loadStatus(); loadCatalogStatus();
  });
  on("catalog_error", (d) => pushLog(`词库加载失败：${d.error}`, "err-line"));
  on("rates_ready", (d) => pushLog(`汇率就绪：1 神圣 ≈ ${fmt(d.gold_per_divine)} 金币`, "ok-line"));
  on("acknowledged", () => { loadCards(); loadStatus(); renderOverlayState(); });
  on("acknowledged_all", () => { loadCards(); loadStatus(); renderOverlayState(); });
  on("hotkey_result", (d) => {
    const r = d.record || {};
    pushLog(r.ok ? `热键查询：${r.item?.display_name}（${r.parse_ms}ms）` : `热键失败：${r.error}`,
      r.ok ? "ok-line" : "err-line");
    if (r.ok && $("page-hotkey").classList.contains("active")) renderHotkeyResult(r);
    renderOverlayState();
  });
  on("rule_started", (d) => { pushLog(`规则已启动：${d.rule?.name}`, "ok-line"); loadRules(); });
  on("rule_stopped", () => loadRules());
  on("config_changed", () => { pushLog("配置已热更新"); loadConfig().then(loadStatus); });
  on("whisper_copied", () => toast("密语已复制到剪贴板", "ok"));
}

async function boot() {
  try {
    [S.cfg, S.meta] = await Promise.all([api("/api/config"), api("/api/meta")]);
    renderStatusFilters();
    loadSettings();
    updatePriceHint();
    await loadStatus();
    await Promise.all([loadRules(), loadCards()]);
    connectSSE();
    setInterval(loadStatus, 5000);
    setInterval(() => ($("sb-time").textContent = new Date().toLocaleTimeString("zh-CN", { hour12: false })), 1000);
    pushLog("界面初始化完成");
  } catch (err) {
    toast(`初始化失败：${err.message}`, "err");
    $("sb-conn").innerHTML = '<span style="color:var(--danger)">●</span> 初始化失败';
  }
}

boot();
