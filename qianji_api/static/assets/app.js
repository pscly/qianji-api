/* 钱迹账单台 · 前端主程序
   结构：工具 → 状态 → API → 启动/登录 → 路由 → 各视图渲染 → 明细抽屉/表单 → 交互 */
(function () {
  'use strict';

  /* ================= 工具 ================= */
  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));

  const moneyFmt = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const money = (v) => (v == null || v === '' || Number.isNaN(Number(v)) ? '—' : moneyFmt.format(Number(v)));
  const yuan = (v) => '¥' + money(v);
  const signed = (v) => (Number(v) > 0 ? '+' : '') + money(v);
  const pct = (v) => (v == null ? '—' : (Number(v) > 0 ? '+' : '') + Number(v).toFixed(1) + '%');

  const pad = (n) => String(n).padStart(2, '0');
  const toDate = (ts) => {
    const d = new Date(Number(ts) * 1000);
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  };
  const toDateTime = (ts) => {
    const d = new Date(Number(ts) * 1000);
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  };
  const relative = (ts) => {
    if (!ts) return '—';
    const diff = Date.now() / 1000 - Number(ts);
    if (diff < 60) return '刚刚';
    if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
    if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
    if (diff < 86400 * 7) return Math.floor(diff / 86400) + ' 天前';
    return toDate(ts);
  };
  const todayISO = () => toDate(Date.now() / 1000);
  const monthStart = (d) => new Date(d.getFullYear(), d.getMonth(), 1);

  function toast(message, tone) {
    const host = $('#toasts');
    const el = document.createElement('div');
    el.className = 'toast ' + (tone || '');
    el.textContent = message;
    host.appendChild(el);
    setTimeout(() => el.classList.add('in'), 10);
    setTimeout(() => {
      el.classList.remove('in');
      setTimeout(() => el.remove(), 240);
    }, tone === 'err' ? 4600 : 2600);
  }

  const TYPE = { 0: '支出', 1: '收入', 2: '转账', 3: '不计入' };
  const typeName = (t) => TYPE[Number(t)] || '其他';
  const typeTone = (t) => ({ 0: 'exp', 1: 'inc', 2: 'tr', 3: 'muted' }[Number(t)] || 'muted');

  /* ================= 状态 ================= */
  const state = {
    view: 'overview',
    meta: null,
    bookId: null,
    order: 'time_desc',
    page: 0,
    pageSize: Number(localStorage.getItem('qj-pageSize') || 50),
    rows: [],
    total: 0,
    selected: new Set(),
    filters: {},
    range: 'month',
    privacy: localStorage.getItem('qj-privacy') === '1',
    health: null,
    overview: null,
    budgetMonths: [],
    auditPage: 0,
    loaded: {},
    ovMonth: null,
    trendSpan: localStorage.getItem('qj-trend-span') || 'year12',
    trendGran: localStorage.getItem('qj-trend-gran') || 'month',
    insights: null,
    budget: null,
    auditTotal: null,
    aiConversations: null,
    catLegend: [],
  };

  /* ================= API ================= */
  async function api(path, opts) {
    const headers = Object.assign({ Accept: 'application/json' }, (opts && opts.headers) || {});
    const key = localStorage.getItem('qj-key');
    if (key) headers['X-API-Key'] = key;
    if (opts && opts.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
    const res = await fetch(path, Object.assign({ credentials: 'same-origin' }, opts || {}, { headers }));
    let data = null;
    const text = await res.text();
    try { data = text ? JSON.parse(text) : null; } catch (e) { data = null; }
    if (!res.ok) {
      const msg = (data && (data.error || data.detail || data.em)) || `HTTP ${res.status}`;
      const err = new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function qs(params) {
    const p = new URLSearchParams();
    Object.keys(params).forEach((k) => {
      const v = params[k];
      if (v === null || v === undefined || v === '') return;
      p.set(k, v);
    });
    return p.toString();
  }

  /* ================= 登录 / 启动 ================= */
  let gateMode = 'login';

  function showGate(opts) {
    const o = opts || {};
    gateMode = o.needKey ? 'key' : 'login';
    $('#gate').hidden = false;
    $('#keyStep').hidden = gateMode !== 'key';
    $('#emailStep').hidden = gateMode === 'key';
    $('#passStep').hidden = gateMode === 'key';
    $('#gateTitle').textContent = gateMode === 'key' ? '输入访问密钥' : '登录钱迹账号';
    $('#gateSub').textContent = gateMode === 'key'
      ? '这个服务设置了 QIANJI_API_KEY，先验证密钥'
      : (o.offline ? '上游暂时不可用，也可以先看已缓存的账单' : '账号密码只用于换取同步 token，保存在本机 /data');
    $('#gateErr').hidden = !o.err;
    if (o.err) $('#gateErr').textContent = o.err;
    $('#gateSubmit').textContent = gateMode === 'key' ? '验证' : '登录';
    $('#gateOffline').hidden = gateMode === 'key';
    setTimeout(() => (gateMode === 'key' ? $('#gateKey') : $('#gateEmail')).focus(), 80);
  }

  function hideGate() { $('#gate').hidden = true; }

  async function submitGate() {
    const err = $('#gateErr');
    err.hidden = true;
    const btn = $('#gateSubmit');
    btn.disabled = true;
    try {
      if (gateMode === 'key') {
        const key = $('#gateKey').value.trim();
        if (!key) throw new Error('请输入访问密钥');
        localStorage.setItem('qj-key', key);
        await api('/api/v1/auth/session', { method: 'POST' });
        const h = await api('/api/v1/health');
        if (!h.logged_in && !h.cached_bills) {
          showGate({ needLogin: true });
          return;
        }
        hideGate();
        await start();
        return;
      }
      const email = $('#gateEmail').value.trim();
      const password = $('#gatePassword').value;
      if (!email || !password) throw new Error('邮箱和密码都要填');
      btn.textContent = '登录中…';
      await api('/api/v1/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) });
      $('#gatePassword').value = '';
      hideGate();
      toast('登录成功，正在同步账单…', 'ok');
      await start();
      api('/api/v1/sync', { method: 'POST' }).then(() => refreshAll()).catch(() => {});
    } catch (e) {
      err.hidden = false;
      err.textContent = (gateMode === 'key' ? '密钥不正确：' : '登录失败：') + e.message;
      if (gateMode === 'key') localStorage.removeItem('qj-key');
    } finally {
      btn.disabled = false;
      btn.textContent = gateMode === 'key' ? '验证' : '登录';
    }
  }

  async function enterOffline() {
    hideGate();
    await start();
  }

  async function boot() {
    applyTheme(localStorage.getItem('qj-theme') || 'dark');
    bindChrome();
    try {
      const h = await api('/api/v1/health');
      state.health = h;
      if (!h.logged_in && !h.cached_bills) {
        showGate({});
        return;
      }
      hideGate();
      await start();
    } catch (e) {
      if (e.status === 401) {
        showGate({ needKey: true });
        return;
      }
      showGate({ err: '服务连接失败：' + e.message, offline: true });
    }
  }

  async function start() {
    await loadMeta();
    updateAccount(state.health);
    const initial = (location.hash || '').replace('#', '');
    state.view = VIEW_META[initial] ? initial : 'overview';
    setView(state.view, true);
  }

  async function refreshAll() {
    await loadMeta(true);
    renderView(state.view);
  }

  async function loadMeta(force) {
    try {
      state.meta = await api('/api/v1/meta' + (force ? '?refresh=true' : ''));
      fillSelects();
      const h = await api('/api/v1/health');
      state.health = h;
      updateAccount(h);
    } catch (e) {
      if (e.status === 401) { showGate({}); return; }
      toast('元数据加载失败：' + e.message, 'err');
    }
  }

  function updateAccount(h) {
    if (!h) return;
    const name = h.email ? h.email.split('@')[0] : (h.logged_in ? '已登录' : '离线');
    $('#accountName').textContent = name;
    $('#accountSub').textContent = h.logged_in ? '已连接钱迹' : (h.cached_bills ? '离线缓存' : '未登录');
    $('#accountAvatar').textContent = (name || '·').slice(0, 1).toUpperCase();
    $('#footCached').textContent = h.cached_bills != null ? h.cached_bills : '—';
    $('#footSync').textContent = h.last_sync_at ? relative(h.last_sync_at) : '—';
    $('#navBillCount').textContent = h.cached_bills ? (h.cached_bills > 999 ? '999+' : h.cached_bills) : '';
  }

  /* ================= 导航 ================= */
  const VIEW_META = {
    overview: ['概览', '本月收支与资产的全景'],
    bills: ['账单', '按条件筛选、查看与修改'],
    analysis: ['分析', '分类、趋势、习惯与异常'],
    budget: ['预算', '额度与已用的执行情况'],
    history: ['操作历史', '每次修改都留快照'],
    ai: ['AI 助手', '问账单、看花费、出建议'],
  };

  function setView(view, silent) {
    if (!VIEW_META[view]) view = 'overview';
    state.view = view;
    $$('.view').forEach((el) => { el.hidden = el.dataset.view !== view; });
    $$('.nav-item[data-view]').forEach((el) => el.classList.toggle('on', el.dataset.view === view));
    const [title, sub] = VIEW_META[view];
    $('#viewTitle').textContent = title;
    $('#viewSub').textContent = sub;
    document.body.dataset.view = view;
    $('#topbarActions').classList.toggle('hide-on-ai', view === 'ai');
    if (location.hash !== '#' + view) history.replaceState(null, '', '#' + view);
    if (!silent) renderView(view);
    else renderView(view, true);
    if (view === 'ai' && window.AI) {
      // 回到 AI 页：清掉未读点
      try { window.AI.open(); } catch (e) { /* noop */ }
    }
  }

  const renderers = {
    overview: renderOverview,
    bills: renderBills,
    analysis: renderAnalysis,
    budget: renderBudget,
    history: renderHistory,
    ai: () => window.AI && window.AI.open(),
  };

  function renderView(view, lazy) {
    try {
      renderers[view] && renderers[view](lazy);
    } catch (e) {
      console.error(e);
      toast('渲染失败：' + e.message, 'err');
    }
  }

  /* ================= 选择框 ================= */
  function fillSelects() {
    const meta = state.meta || {};
    const books = meta.books || [];
    const cats = meta.categories || [];
    const assets = meta.assets || [];

    const bookSel = $('#fBook');
    bookSel.innerHTML = '<option value="">全部账本</option>' + books.map((b) =>
      `<option value="${esc(b.bookid)}">${esc(b.name || b.bookid)}</option>`).join('');

    const typeSel = $('#fType');
    typeSel.innerHTML = '<option value="">全部类型</option>' + [0, 1, 2, 3].map((t) => `<option value="${t}">${TYPE[t]}</option>`).join('');

    const cateSel = $('#fCate');
    // 钱迹每个账本各有一套分类，同名不同 ID；下拉按名称合并，value 存整组 ID
    const catGroups = new Map();
    cats.forEach((c) => {
      const name = String(c.name || '').trim();
      if (!name) return;
      const key = `${c.type == null ? '' : c.type}|${name}`;
      if (!catGroups.has(key)) catGroups.set(key, { name, type: c.type, ids: [] });
      const g = catGroups.get(key);
      if (!g.ids.includes(String(c.id))) g.ids.push(String(c.id));
    });
    const catList = Array.from(catGroups.values())
      .sort((a, b) => a.name.localeCompare(b.name, 'zh'));
    state.catGroups = catList;
    cateSel.innerHTML = '<option value="">全部分类</option>' + catList
      .map((g) => {
        const suffix = Number(g.type) === 1 ? '（收入）' : '';
        const multi = g.ids.length > 1 ? ` (${g.ids.length})` : '';
        return `<option value="${esc(g.ids.join(','))}">${esc(g.name)}${suffix}${multi}</option>`;
      })
      .join('');

    const assetSel = $('#fAsset');
    assetSel.innerHTML = '<option value="">全部资产</option>' + assets
      .map((a) => `<option value="${esc(a.id)}">${esc(a.name)}</option>`).join('');

    api('/api/v1/tags').then((r) => {
      const tagSel = $('#fTag');
      const items = (r.items || []).map((t) => (typeof t === 'string' ? t : t.name || t.tag)).filter(Boolean);
      tagSel.innerHTML = '<option value="">全部标签</option>' + items.map((t) => `<option value="${esc(t)}">${esc(t)}</option>`).join('');
    }).catch(() => {});

    const ovMonth = $('#ovMonth');
    const now = new Date();
    const months = [];
    // 近 24 个月：跨年对比时能选到去年同期
    for (let i = 0; i < 24; i++) {
      const d = new Date(now.getFullYear(), now.getMonth() - i, 1);
      months.push(`${d.getFullYear()}-${pad(d.getMonth() + 1)}`);
    }
    // 保留用户正在看的月份（fillSelects 会因刷新被重新调用）
    const keep = state.ovMonth && months.includes(state.ovMonth) ? state.ovMonth : monthKey();
    ovMonth.innerHTML = months.map((m) => `<option value="${m}">${m.replace('-', ' 年 ')} 月</option>`).join('');
    ovMonth.value = keep;
    state.ovMonth = keep;
  }

  /* ---------- 图表点击下钻 ---------- */
  function gotoBills(opts) {
    const o = opts || {};
    setView('bills');
    const card = $('#filtersCard');
    if (card) card.hidden = false;
    $('#btnAdvanced') && $('#btnAdvanced').classList.add('on');
    $('#fSince').value = o.since || '';
    $('#fUntil').value = o.until || '';
    let cateVal = '';
    if (o.cateids && o.cateids.length) cateVal = o.cateids.join(',');
    else if (o.cateid != null) cateVal = String(o.cateid);
    const sel = $('#fCate');
    if (cateVal && !$(`option[value="${cateVal}"]`, sel)) {
      const want = String(cateVal).split(',').filter(Boolean);
      const wantSet = new Set(want);
      const opts = $$('option', sel).filter((op) => op.value);
      // ① 成员完全一致（顺序不同） ② 选项是这组 ID 的超集（下钻只带一个账本的 ID 时也能落到合并项）
      const exact = opts.find((op) => {
        const ids = op.value.split(',').filter(Boolean);
        return ids.length === wantSet.size && ids.every((v) => wantSet.has(v));
      });
      const superset = exact || opts.find((op) => {
        const ids = op.value.split(',').filter(Boolean);
        return want.every((v) => ids.includes(v));
      });
      cateVal = superset ? superset.value : '';
    }
    sel.value = cateVal;
    $('#fQ').value = '';
    state.range = '';
    state.page = 0;
    $$('#quickRow .chip[data-range]').forEach((c) => c.classList.remove('on'));
    loadBills();
    window.Charts && window.Charts.hideTip();
    if (o.note) toast(o.note, 'ok');
  }

  function monthBounds(month) {
    const m = String(month || '').match(/^(\d{4})-(\d{1,2})$/);
    if (!m) return null;
    const y = Number(m[1]);
    const mo = Number(m[2]);
    const last = new Date(y, mo, 0).getDate();
    return { since: `${y}-${pad(mo)}-01`, until: `${y}-${pad(mo)}-${pad(last)}` };
  }

  function drillMonth(month) {
    const b = monthBounds(month);
    if (!b) return;
    gotoBills({ since: b.since, until: b.until, note: `已切到账单：${month}` });
  }

  function drillCategory(item, month, range) {
    const b = range ? { since: range.since, until: range.until } : monthBounds(month);
    const ids = item && Array.isArray(item.cateids) && item.cateids.length
      ? item.cateids
      : (item && item.cateid != null ? [item.cateid] : null);
    gotoBills({
      since: b ? b.since : '',
      until: b ? b.until : '',
      cateids: ids,
      cateid: ids && ids.length === 1 ? ids[0] : null,
      note: ids ? `已按分类「${item.name || ''}」筛选` : '已切到账单',
    });
  }

  function drillDay(year, month, day) {
    const d = `${year}-${pad(month)}-${pad(day)}`;
    gotoBills({ since: d, until: d, note: `已切到 ${d} 的账单` });
  }

  /* ---------- 侧栏悬停预览：图标上悬浮即可看数据 ---------- */
  let navTipEl = null;
  let navTipTimer = null;
  let navTipOwner = null;

  function navTipHost() {
    if (navTipEl && navTipEl.isConnected) return navTipEl;
    navTipEl = document.getElementById('nav-tip');
    if (!navTipEl) {
      navTipEl = document.createElement('div');
      navTipEl.id = 'nav-tip';
      navTipEl.setAttribute('role', 'tooltip');
      navTipEl.setAttribute('aria-hidden', 'true');
      document.body.appendChild(navTipEl);
    }
    return navTipEl;
  }

  function navRows(view) {
    const ov = state.overview || {};
    const tm = ov.this_month || {};
    const ins = state.insights || {};
    const bud = state.budget || {};
    const meta = state.meta || {};
    const rows = {
      overview: [
        ['净资产', yuan(ov.net_worth != null ? ov.net_worth : (ov.assets_total || 0) - (ov.debt_total || 0))],
        ['本月支出', yuan(tm.expense)],
        ['本月收入', yuan(tm.income)],
        ['账单总数', `${ov.cached_bills || 0} 条`],
      ],
      bills: [
        ['缓存账单', `${ov.cached_bills || 0} 条`],
        ['本月笔数', `${tm.count || 0} 笔`],
        ['账本', `${(meta.books || []).length} 个`],
        ['最近同步', ov.last_sync_at ? relative(ov.last_sync_at) : '—'],
      ],
      analysis: [
        ['本月日均', yuan(ins.month_daily_avg)],
        ['环比上月', ins.mom_change_pct == null ? '—' : pct(ins.mom_change_pct)],
        ['本月最大单笔', ins.biggest_month_expense ? yuan(ins.biggest_month_expense.money) : '—'],
        ['异常支出', `${(ins.anomalies || []).length} 笔`],
      ],
      budget: bud.total_budget != null
        ? [
            ['预算总额', yuan(bud.total_budget)],
            ['已用', yuan(bud.total_used)],
            ['剩余', yuan(bud.total_remaining)],
            ['使用率', bud.total_used_pct == null ? '—' : bud.total_used_pct + '%'],
          ]
        : [['预算', '本月未设预算']],
      history: [
        ['修改记录', state.auditTotal == null ? '—' : `${state.auditTotal} 条`],
        ['可撤销', '带快照的记录可直接回滚'],
      ],
      ai: [
        ['当前模型', (() => {
          const el = $('#aiModel');
          if (el && el.selectedOptions && el.selectedOptions[0]) return el.selectedOptions[0].textContent.trim();
          return 'DeepSeek V4.1 Flash';
        })()],
        ['历史对话', state.aiConversations == null ? '—' : `${state.aiConversations} 个`],
        ['知识库', (function () {
          const k = window.QJ && window.QJ.state && window.QJ.state.knowledge;
          if (k && k.bill_count) return `${k.bill_count} 条`;
          return state.overview && state.overview.cached_bills ? `${state.overview.cached_bills} 条账单` : '—';
        })()],
      ],
    };
    return rows[view] || [];
  }

  const NAV_HINT = {
    overview: '本月收支、净资产与最近账单',
    bills: '筛选、查看、修改与批量操作',
    analysis: '分类、趋势、习惯与异常',
    budget: '预算额度 vs 实际支出',
    history: '每次修改都留快照',
    ai: '问账单、看花费、出建议',
  };

  function showNavTip(el) {
    const view = el.dataset.view;
    if (!view) return;
    const tip = navTipHost();
    const rows = navRows(view);
    const badge = el.querySelector('svg') ? '' : '';
    tip.innerHTML = `
      <div class="nt-head"><b>${esc(VIEW_META[view] ? VIEW_META[view][0] : view)}</b>${badge}<i>点击打开</i></div>
      <div class="nt-sub">${esc(NAV_HINT[view] || '')}</div>
      <div class="nt-rows">${rows.map(([k, v]) => `<span><em>${esc(k)}</em><b>${esc(v)}</b></span>`).join('')}</div>`;
    tip.classList.add('is-show');
    tip.setAttribute('aria-hidden', 'false');
    const r = el.getBoundingClientRect();
    const w = tip.offsetWidth || 220;
    const h = tip.offsetHeight || 120;
    const pad = 8;
    let x = r.right + 10;
    if (x + w > window.innerWidth - pad) x = Math.max(pad, r.left - w - 10);
    let y = r.top + r.height / 2 - h / 2;
    // 贴顶时可下移，但不要压住顶栏标题（顶栏 64px）
    y = Math.min(Math.max(72, y), window.innerHeight - h - pad);
    tip.style.left = Math.round(x) + 'px';
    tip.style.top = Math.round(y) + 'px';
    navTipOwner = el;
    el.setAttribute('aria-describedby', 'nav-tip');
  }

  function hideNavTip() {
    clearTimeout(navTipTimer);
    navTipTimer = null;
    if (navTipOwner) navTipOwner.removeAttribute('aria-describedby');
    navTipOwner = null;
    if (navTipEl) {
      navTipEl.classList.remove('is-show');
      navTipEl.setAttribute('aria-hidden', 'true');
    }
  }

  function bindNavTips() {
    $$('.nav-item[data-view]').forEach((el) => {
      el.addEventListener('mouseenter', () => {
        clearTimeout(navTipTimer);
        navTipTimer = setTimeout(() => showNavTip(el), 140);
      });
      el.addEventListener('mouseleave', hideNavTip);
      el.addEventListener('focus', () => showNavTip(el));
      el.addEventListener('blur', hideNavTip);
      el.addEventListener('click', hideNavTip);
    });
    window.addEventListener('scroll', hideNavTip, { passive: true, capture: true });
    window.addEventListener('resize', hideNavTip, { passive: true });
  }

  /* ================= 概览 ================= */
  async function renderOverview(lazy) {
    if (lazy) return loadOverview();
    return loadOverview();
  }

  async function loadOverview() {
    const book = state.bookId;
    const bq = book != null ? `?book_id=${encodeURIComponent(book)}` : '';
    try {
      const [ov, trend, ins, budget, recent] = await Promise.all([
        api('/api/v1/stats/overview' + bq),
        api('/api/v1/stats/trend?months=12' + (book != null ? '&book_id=' + book : '')),
        api('/api/v1/stats/insights' + bq).catch(() => null),
        api('/api/v1/budget').catch(() => null),
        api('/api/v1/bills?limit=8&order=time_desc' + (book != null ? '&book_id=' + book : '')).catch(() => ({ items: [] })),
      ]);

      state.overview = ov;
      state.insights = ins || null;
      state.budget = budget || null;
      const funds = ov.assets_total || 0;
      const debt = ov.debt_total || 0;
      const net = ov.net_worth != null ? ov.net_worth : funds - debt;
      $('#ovNetWorth').textContent = yuan(net);
      $('#ovAssets').textContent = yuan(funds);
      $('#ovDebt').textContent = yuan(debt);
      $('#ovNetWorthSub').textContent = debt > 0 ? '资产 − 负债' : '全部账户余额合计';
      $('#heroDelta').textContent = `净资产 ${net >= 0 ? '为正' : '为负'}`;
      $('#heroDelta').className = 'hero-badge ' + (net >= 0 ? 'ok' : 'bad');
      $('#ovRange').textContent = ov.cached_bills ? `共 ${ov.cached_bills} 条账单 · 同步于 ${relative(ov.last_sync_at)}` : '本地还没有账单缓存';

      const months = trend.items || [];
      if (state.overview) state.overview._months = months;

      const tm = ov.this_month || {};
      const tmPrev = months.length > 1 ? months[months.length - 2] : null;
      const ovMonth = $('#ovMonth').value || monthKey();
      state.ovMonth = ovMonth;
      // 概览卡展示的月份就是下拉框里选中的月份（不是刷新后强行回到本月）
      $('#ovMonthLabel').textContent = ovMonth.replace('-', ' 年 ') + ' 月';
      $('#ovExpense').textContent = yuan(tm.expense);
      $('#ovIncome').textContent = yuan(tm.income);
      $('#ovNet').textContent = signed(tm.net);
      const dayOfMonth = new Date().getDate();
      $('#ovDaily').textContent = yuan((tm.expense || 0) / Math.max(1, dayOfMonth));
      $('#ovCount').textContent = (tm.count || 0) + ' 笔';
      if (tmPrev) {
        const prevExp = tmPrev.expense || 0;
        const mom = prevExp ? ((tm.expense || 0) - prevExp) / prevExp * 100 : null;
        $('#ovMom').textContent = mom == null ? '—' : pct(mom);
        $('#ovMom').className = mom == null ? '' : (mom > 0 ? 'exp' : 'inc');
      } else if (ins && ins.mom_change_pct != null) {
        $('#ovMom').textContent = pct(ins.mom_change_pct);
      }

      const budgetItems = (budget && budget.items) || [];
      const totalBudget = (budget && budget.total_budget) || 0;
      if (totalBudget > 0) {
        $('#ovBudgetLine').hidden = false;
        const used = budget.total_used || 0;
        const p = Math.min(100, (used / totalBudget) * 100);
        $('#ovBudgetText').textContent = `${yuan(used)} / ${yuan(totalBudget)}`;
        $('#ovBudgetFill').style.width = p + '%';
        $('#ovBudgetFill').className = p >= 100 ? 'over' : p >= 80 ? 'near' : '';
      } else {
        $('#ovBudgetLine').hidden = true;
      }

      renderTrend(); // 趋势 / 净资产曲线 / 支出构成 都由这里按当前跨度 + 月份驱动
      if (ovMonth !== monthKey()) applyMonthSummary(ovMonth);

      renderBillList($('#ovRecent'), recent.items || []);

      if (ins) {
        const catNames = (state.meta && state.meta.category_names) || {};
        $('#ovStreak').textContent = (ins.streak_days || 0) + ' 天';
        $('#ovBiggest').textContent = ins.biggest_month_expense ? yuan(ins.biggest_month_expense.money) : '—';
        $('#ovMom').className = ins.mom_change_pct == null ? '' : (ins.mom_change_pct > 0 ? 'exp' : 'inc');
        $('#ovBooks').textContent = (state.meta && state.meta.books ? state.meta.books.length : 0) + ' 个';
        const anomalies = ins.anomalies || [];
        $('#ovAnomaly').innerHTML = anomalies.slice(0, 2).map((a) =>
          `<div class="anomaly-item"><b>${yuan(a.money)}</b><span>${esc(a.remark || catNames[a.cateid] || '异常支出')}</span><i>${toDate(a.time)}</i></div>`).join('');
      }

      window.AI && window.AI.updateCard && window.AI.updateCard();
    } catch (e) {
      if (e.status === 401) { showGate({}); return; }
      toast('概览加载失败：' + e.message, 'err');
    }
  }

  /* 分类图例：悬停高亮该分类，点击直接筛该分类账单 */
  function renderCatLegend(items, month, range) {
    const host = $('#ovCatLegend');
    if (!host) return;
    if (!items.length) {
      host.innerHTML = '<li class="muted">本月还没有支出记录</li>';
      return;
    }
    const total = items.reduce((sum, c) => sum + (Number(c.amount) || 0), 0) || 1;
    host.innerHTML = items.map((c, i) => `
      <li class="legend-row" data-i="${i}" tabindex="0" role="button"
          title="${esc(c.name)}：点击查看这个分类的账单">
        <i class="dot c${i % 8}"></i>
        <span>${esc(c.name)}</span>
        <em>${((Number(c.amount) || 0) / total * 100).toFixed(1)}%</em>
        <b>${yuan(c.amount)}</b>
      </li>`).join('');
    $$('.legend-row', host).forEach((row) => {
      const item = items[Number(row.dataset.i)];
      const go = () => drillCategory(item, month, range);
      row.addEventListener('click', go);
      row.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); }
      });
    });
  }

  /* ---------- 概览趋势：近一周 / 近一月 / 近 3 月 / 近 12 月 ---------- */
  const TREND_META = {
    lastweek: { title: '上周', days: 'lastweek', grans: ['day'], def: 'day' },
    week: { title: '本周', days: 'week', grans: ['day'], def: 'day' },
    lastmonth: { title: '上月', days: 'lastmonth', grans: ['day', 'week'], def: 'day' },
    month: { title: '本月', days: 'month', grans: ['day', 'week'], def: 'day' },
    quarter: { title: '近 3 月', days: 'quarter', grans: ['day', 'week', 'month'], def: 'week' },
    year: { title: '今年', days: 'year', grans: ['week', 'month'], def: 'month' },
    year12: { title: '近 12 月', days: 'year12', grans: ['week', 'month'], def: 'month' },
  };
  const GRAN_LABEL = { day: '按天', week: '按周', month: '按月' };

  function isoOf(d) {
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  }

  function startOfWeek(d) {
    const x = new Date(d.getFullYear(), d.getMonth(), d.getDate());
    x.setDate(x.getDate() - ((x.getDay() + 6) % 7));
    return x;
  }

  /* 各种跨度对应的起止日期（自然周 / 自然月 / 自然年，其余按天数往前推） */
  /* 区间只到「今天」为止：本月/本周/今年这类还没过完的周期，
     不再把未来日期画进图表（以前会出现 12/20 这种还没到的空柱子）。 */
  function spanRange(kind) {
    const now = new Date();
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const clampToday = (e) => (e > today ? today : e);
    if (kind === 'lastweek') {
      const s = startOfWeek(today);
      s.setDate(s.getDate() - 7);
      const e = new Date(s.getFullYear(), s.getMonth(), s.getDate() + 6);
      return { since: isoOf(s), until: isoOf(e), complete: true };
    }
    if (kind === 'lastmonth') {
      const s = new Date(now.getFullYear(), now.getMonth() - 1, 1);
      const e = new Date(now.getFullYear(), now.getMonth(), 0);
      return { since: isoOf(s), until: isoOf(e), complete: true };
    }
    if (kind === 'week') {
      const s = startOfWeek(today);
      const full = new Date(s.getFullYear(), s.getMonth(), s.getDate() + 6);
      return { since: isoOf(s), until: isoOf(clampToday(full)), complete: full <= today };
    }
    if (kind === 'month') {
      const s = new Date(now.getFullYear(), now.getMonth(), 1);
      const full = new Date(now.getFullYear(), now.getMonth() + 1, 0);
      return { since: isoOf(s), until: isoOf(clampToday(full)), complete: full <= today };
    }
    // 'YYYY-MM'：概览「本月收支」选的任意月份。已结束的月份给整月，当月截到今天，未来月份截到月初（无数据）
    if (/^\d{4}-\d{2}$/.test(String(kind))) {
      const p = String(kind).split('-').map(Number);
      const s = new Date(p[0], p[1] - 1, 1);
      const full = new Date(p[0], p[1], 0);
      const startKey = `${pad(p[0])}-${pad(p[1])}`;
      const todayKey = monthKey();
      if (startKey > todayKey) return { since: isoOf(s), until: isoOf(s), complete: false };
      return { since: isoOf(s), until: isoOf(full > today ? today : full), complete: full <= today };
    }
    if (kind === 'year') {
      return { since: `${now.getFullYear()}-01-01`, until: isoOf(today), complete: false };
    }
    if (kind === 'year12') {
      const s = new Date(now.getFullYear(), now.getMonth() - 11, 1);
      return { since: isoOf(s), until: isoOf(today), complete: false };
    }
    // quarter：含本月在内往前 3 个自然月，同样截到今天
    const s = new Date(now.getFullYear(), now.getMonth() - 2, 1);
    return { since: isoOf(s), until: isoOf(today), complete: false };
  }

  /* 净资产曲线：跟随趋势卡的跨度 / 粒度 */
  function renderSpark(items, meta) {
    const host = $('#ovSpark');
    if (!host) return;
    if (!items || !items.length) {
      host.innerHTML = '<div class="chart-empty">这段区间还没有账单</div>';
      return;
    }
    const series = items.map((d) => Number(d.expense) || 0);
    const total = series.reduce((a, b) => a + b, 0);
    Charts.spark(host, series, {
      height: 68,
      labels: items.map((d) => d.label || d.month),
      valueLabel: '支出',
      summaryLabel: `${meta.title}支出`,
      onPick: (p) => {
        const it = items[p.index] || {};
        if (it.since && it.until) {
          gotoBills({ since: it.since, until: it.until, note: `已切到 ${it.title || it.label} 的账单` });
        }
      },
    });
  }

  /* 支出构成：跟随趋势卡的区间（分类占比按区间聚，不再固定本月） */
  function renderDonutFor(range, meta, book) {
    const host = $('#ovDonut');
    if (!host) return;
    const token = trendRenderToken;
    api('/api/v1/stats/by-category?since=' + range.since + '&until=' + range.until
      + (book != null ? '&book_id=' + book : ''))
      .then((r) => {
        if (token !== trendRenderToken) return;
        const items = (r.items || []).filter((c) => Number(c.type) === 0 && Number(c.amount) > 0);
        // 超过 8 项时把长尾并成「其它」：环形图合计必须等于区间总支，不能只统计前 8 名
        const MAX_SLICES = 8;
        let top = items.slice(0, MAX_SLICES);
        if (items.length > MAX_SLICES) {
          const rest = items.slice(MAX_SLICES);
          const sum = rest.reduce((acc, c) => acc + (Number(c.amount) || 0), 0);
          const count = rest.reduce((acc, c) => acc + (Number(c.count) || 0), 0);
          top = top.concat([{
            name: `其它 ${rest.length} 项`,
            amount: Math.round(sum * 100) / 100,
            count,
            type: 0,
            cateids: rest.flatMap((c) => c.cateids || (c.cateid != null ? [c.cateid] : [])),
          }]);
        }
        Charts.donut(host, top, {
          size: 180,
          totalLabel: `${meta.title}合计`,
          onPick: (p) => {
            if (p.type === 'total') {
              gotoBills({ since: range.since, until: range.until, note: `已切到 ${meta.title} 的账单` });
            } else {
              drillCategory(p.item, null, range);
            }
          },
        });
        renderCatLegend(top.slice(0, 6), null, range);
        const hint = $('#ovCatHint');
        if (hint) hint.textContent = `${meta.title}分类占比`;
      })
      .catch(() => {
        if (token !== trendRenderToken) return;
        host.innerHTML = '<div class="chart-empty">分类数据加载失败</div>';
      });
  }

  let trendRenderToken = 0;

  /* 本月收支卡切月：只更新卡片本身（金额、日均、笔数、预算进度）+ 环形图。
     下方趋势由 renderTrend() 统一刷新，这里不再碰（以前这里会把环图重置成本月分类，和趋势不同步） */
  function applyMonthSummary(m) {
    const reqMonth = () => ($('#ovMonth') ? ($('#ovMonth').value || monthKey()) : monthKey());
    if (m !== reqMonth()) return;
    api('/api/v1/stats/monthly?month=' + encodeURIComponent(m)).then((r) => {
      if (m !== reqMonth()) return; // 请求返回前又切了月份：丢弃旧响应
      $('#ovMonthLabel').textContent = m.replace('-', ' 年 ') + ' 月';
      $('#ovExpense').textContent = yuan(r.expense);
      $('#ovIncome').textContent = yuan(r.income);
      $('#ovNet').textContent = signed(r.net);
      $('#ovCount').textContent = (r.count || 0) + ' 笔';
      const y = Number(m.slice(0, 4));
      const mo = Number(m.slice(5, 7));
      const now = new Date();
      const isCur = m === monthKey();
      const dim = isCur ? now.getDate() : new Date(y, mo, 0).getDate();
      $('#ovDaily').textContent = yuan((r.expense || 0) / Math.max(1, dim));
      // 预算进度跟着月份
      api('/api/v1/budget?year=' + y + '&month=' + mo).then((b) => {
        const totalBudget = (b && b.total_budget) || 0;
        if (totalBudget > 0) {
          $('#ovBudgetLine').hidden = false;
          const used = b.total_used || 0;
          const p = Math.min(100, (used / totalBudget) * 100);
          $('#ovBudgetText').textContent = `${yuan(used)} / ${yuan(totalBudget)}`;
          $('#ovBudgetFill').style.width = p + '%';
          $('#ovBudgetFill').className = p >= 100 ? 'over' : p >= 80 ? 'near' : '';
        } else {
          $('#ovBudgetLine').hidden = true;
        }
      }).catch(() => {});
    }).catch((e) => toast('月度汇总失败：' + e.message, 'err'));
  }

  /* 本月收支卡里选中的月份（YYYY-MM）。没选过或是当月时视为「正在看本月」，
     下方趋势用「本月 / 今年 / 近 12 月」这些自然周期档；选了别的月份就固定用该月。 */
  function ovMonthKey() {
    const v = $('#ovMonth') ? $('#ovMonth').value : '';
    return /^\d{4}-\d{2}$/.test(v || '') ? v : monthKey();
  }

  /* 当前生效的趋势跨度：{ key, title, days, grans, def }
     - 上方月份是本月（或没选）时，趋势就是用户自己选的跨度，默认「近 12 月」到本月
     - 上方月份选了别的月份时，趋势锚定到那个月：
         本月       → 该月整月（当月截到今天）
         上月       → 该月上一个月
         今年       → 该月所在年份
         近 12 月   → 截至该月的近 12 个自然月
       近 3 月 / 本周 / 上周 是相对「今天」的滚动窗口，与月份无关，保持原样 */
  function currentTrendMeta() {
    const ovMonth = ovMonthKey();
    const isCur = ovMonth === monthKey();
    const spanKey = TREND_META[state.trendSpan] ? state.trendSpan : 'year12';
    const base = TREND_META[spanKey];
    const label = ovMonth.replace('-', ' 年 ') + ' 月';
    if (!isCur) {
      const y = Number(ovMonth.slice(0, 4));
      if (spanKey === 'month') return { key: 'month', title: label, days: ovMonth, grans: ['day', 'week'], def: 'day' };
      if (spanKey === 'lastmonth') {
        const p = shiftMonth(ovMonth, -1);
        return { key: 'lastmonth', title: `上月（${p.replace('-', ' 年 ')} 月）`, days: p, grans: ['day', 'week'], def: 'day' };
      }
      if (spanKey === 'year') return { key: 'year', title: `${y} 年`, days: 'year', anchor: y, grans: ['week', 'month'], def: 'month' };
      if (spanKey === 'year12') return { key: 'year12', title: `近 12 月 · 至 ${label}`, days: 'year12', anchor: ovMonth, grans: ['week', 'month'], def: 'month' };
    }
    return { key: spanKey, title: base.title, days: base.days === 'month' ? ovMonth : base.days, grans: base.grans, def: base.def };
  }

  function shiftMonth(month, delta) {
    const [y, m] = String(month).split('-').map(Number);
    const d = new Date(y, m - 1 + delta, 1);
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}`;
  }

  /* 把趋势跨度换成实际的 since/until 区间 */
  function spanRangeFor(meta) {
    const now = new Date();
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    if (meta.days === 'year' && meta.anchor) {
      // 年份锚定到上方月份：整年，若包含今天则截到今天，未来年份只剩一天（无数据）
      const s = new Date(meta.anchor, 0, 1);
      const full = new Date(meta.anchor, 11, 31);
      return { since: isoOf(s), until: isoOf(full > today ? today : full), complete: full <= today };
    }
    if (meta.days === 'year12' && meta.anchor) {
      const s = shiftMonth(meta.anchor, -11);
      const e = monthEndOf(meta.anchor);
      const eDate = new Date(e + 'T00:00:00');
      return {
        since: `${s}-01`,
        until: eDate > today ? isoOf(today) : e,
        complete: eDate <= today,
      };
    }
    return spanRange(meta.days);
  }

  function monthEndOf(month) {
    const [y, m] = String(month).split('-').map(Number);
    const last = new Date(y, m, 0);
    return isoOf(last);
  }

  /* 趋势卡自带的「跨度」按钮点下去就是看自然周期（与上方月份选择脱钩，回到默认当期） */
  function renderTrend() {
    const token = ++trendRenderToken;
    const meta = currentTrendMeta();
    meta.ovMonth = ovMonthKey();
    const spanKey = meta.key;
    // 粒度：不被该跨度允许时回落到默认粒度
    let gran = meta.grans.includes(state.trendGran) ? state.trendGran : meta.def;
    state.trendGran = gran;
    const host = $('#ovTrend');
    const title = $('#ovTrendTitle');
    const sub = $('#ovTrendSub');
    const range = spanRangeFor(meta);
    const reqMonth = meta.ovMonth;
    if (title) title.textContent = meta.title;
    if (sub) {
      const partial = !range.complete;
      sub.textContent = `${GRAN_LABEL[gran]} · 悬停看数据，点击看明细`
        + (partial ? ` · 截至 ${range.until.slice(5).replace('-', '/')}` : '');
    }

    // 「本月」按钮在选了历史月份时改写成「该月」（如 10 月），避免标题/按钮字面错位
    const monthBtn = $('#ovSpanMonth');
    if (monthBtn) {
      const ovm = meta.ovMonth || ovMonthKey();
      monthBtn.textContent = spanKey === 'month' && ovm !== monthKey()
        ? ovm.slice(5, 7).replace(/^0/, '') + ' 月' : '本月';
    }
    $$('#ovTrendRange button').forEach((b) => {
      const on = b.dataset.span === spanKey;
      b.classList.toggle('on', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    $$('#ovTrendGran button').forEach((b) => {
      const allowed = meta.grans.includes(b.dataset.gran);
      b.disabled = !allowed;
      b.classList.toggle('hidden', !allowed);
      const on = b.dataset.gran === gran;
      b.classList.toggle('on', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });

    const book = state.bookId;
    api('/api/v1/stats/daily?since=' + range.since + '&until=' + range.until
      + (book != null ? '&book_id=' + book : ''))
      .then((r) => {
        if (token !== trendRenderToken) return;
        if (reqMonth !== ovMonthKey()) return; // 月份已变：等新的请求结果
        const byDay = {};
        (r.items || []).forEach((d) => { byDay[String(d.date)] = d; });
        const items = buildBuckets(range, gran, byDay);
        Charts.trend(host, items, { onPick: trendPick, summaryLabel: `${meta.title}支出` });
        // 净资产曲线与支出构成跟随同一跨度 / 粒度
        renderSpark(items, meta);
        renderDonutFor(range, meta, book);
      })
      .catch(() => {
        if (token !== trendRenderToken) return;
        if (host) {
          host.removeAttribute('data-chart-ready');
          host.innerHTML = '<div class="chart-empty">趋势数据加载失败</div>';
        }
        window.Charts && window.Charts.hideTip();
      });
  }

  /* 把逐日数据装成日 / 周 / 月三种桶（区间两端按实际边界裁剪，不越界） */
  function buildBuckets(range, gran, byDay) {
    const items = [];
    const sumRange = (s, e) => {
      let exp = 0;
      let inc = 0;
      const cur = new Date(s.getFullYear(), s.getMonth(), s.getDate());
      while (cur <= e) {
        const d = byDay[isoOf(cur)];
        if (d) { exp += Number(d.expense) || 0; inc += Number(d.income) || 0; }
        cur.setDate(cur.getDate() + 1);
      }
      return { exp: Math.round(exp * 100) / 100, inc: Math.round(inc * 100) / 100 };
    };

    if (gran === 'day') {
      const cur = new Date(range.since + 'T00:00:00');
      const end = new Date(range.until + 'T00:00:00');
      while (cur <= end) {
        const key = isoOf(cur);
        const d = byDay[key];
        items.push({
          label: `${cur.getMonth() + 1}/${cur.getDate()}`,
          title: key,
          month: key,
          expense: (d && d.expense) || 0,
          income: (d && d.income) || 0,
          since: key,
          until: key,
        });
        cur.setDate(cur.getDate() + 1);
      }
      return items;
    }

    if (gran === 'week') {
      const rangeStart = new Date(range.since + 'T00:00:00');
      const rangeEnd = new Date(range.until + 'T00:00:00');
      let cur = startOfWeek(rangeStart);
      while (cur <= rangeEnd) {
        const wEnd = new Date(cur.getFullYear(), cur.getMonth(), cur.getDate() + 6);
        const s = cur < rangeStart ? rangeStart : cur;
        const e = wEnd > rangeEnd ? rangeEnd : wEnd;
        const { exp, inc } = sumRange(s, e);
        items.push({
          label: `${cur.getMonth() + 1}/${cur.getDate()}`,
          title: `${isoOf(cur)} ~ ${isoOf(wEnd)}`,
          month: isoOf(cur),
          expense: exp,
          income: inc,
          since: isoOf(s),
          until: isoOf(e),
        });
        cur = new Date(cur.getFullYear(), cur.getMonth(), cur.getDate() + 7);
      }
      return items;
    }

    // month
    const rangeStart = new Date(range.since + 'T00:00:00');
    const rangeEnd = new Date(range.until + 'T00:00:00');
    let cur = new Date(rangeStart.getFullYear(), rangeStart.getMonth(), 1);
    while (cur <= rangeEnd) {
      const mStart = new Date(cur.getFullYear(), cur.getMonth(), 1);
      const mEnd = new Date(cur.getFullYear(), cur.getMonth() + 1, 0);
      const s = mStart < rangeStart ? rangeStart : mStart;
      const e = mEnd > rangeEnd ? rangeEnd : mEnd;
      const { exp, inc } = sumRange(s, e);
      const key = `${cur.getFullYear()}-${pad(cur.getMonth() + 1)}`;
      items.push({
        label: `${pad(cur.getMonth() + 1)}月`,
        title: key,
        month: key,
        expense: exp,
        income: inc,
        since: isoOf(s),
        until: isoOf(e),
      });
      cur = new Date(cur.getFullYear(), cur.getMonth() + 1, 1);
    }
    return items;
  }

  function trendPick(p) {
    if (!p) return;
    if (p.since && p.until) {
      const same = p.since === p.until;
      gotoBills({
        since: p.since,
        until: p.until,
        note: same ? `已切到 ${p.since} 的账单` : `已切到 ${p.since} ~ ${p.until} 的账单`,
      });
      return;
    }
    if (p.month) drillMonth(p.month);
  }

  function monthKey() {
    const d = new Date();
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}`;
  }

  function monthStartISO() {
    const d = new Date();
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-01`;
  }

  function monthEndISO() {
    const d = new Date();
    const last = new Date(d.getFullYear(), d.getMonth() + 1, 0);
    return toDate(last / 1000);
  }

  function renderBillList(host, items) {
    if (!host) return;
    if (!items.length) {
      host.innerHTML = '<li class="muted-row">还没有账单，点右上角「记一笔」开始</li>';
      return;
    }
    host.innerHTML = items.map((b) => {
      const cats = (state.meta && state.meta.category_names) || {};
      const assets = (state.meta && state.meta.asset_names) || {};
      const tone = typeTone(b.type);
      return `<li class="bill-row" data-id="${esc(b.id)}">
        <span class="bill-dot ${tone}"></span>
        <span class="bill-main">
          <b>${esc(b.remark || cats[b.cateid] || typeName(b.type))}</b>
          <i>${toDateTime(b.time)} · ${esc(assets[b.assetid] || '')}</i>
        </span>
        <span class="bill-amount ${tone}">${Number(b.type) === 1 ? '+' : '-'}${money(b.money)}</span>
      </li>`;
    }).join('');
    $$('.bill-row', host).forEach((row) => row.addEventListener('click', () => openBill(row.dataset.id)));
  }

  /* ================= 账单 ================= */
  function currentFilters() {
    const f = {};
    const since = $('#fSince').value;
    const until = $('#fUntil').value;
    if (since) f.since = since;
    if (until) f.until = until;
    if ($('#fBook').value) f.book_id = $('#fBook').value;
    if ($('#fType').value !== '') f.type = $('#fType').value;
    const cateVal = $('#fCate').value;
    if (cateVal) {
      const ids = String(cateVal).split(',').filter(Boolean);
      if (ids.length > 1) f.cateids = ids.join(',');
      else f.cateid = ids[0];
    }
    if ($('#fAsset').value) f.assetid = $('#fAsset').value;
    if ($('#fTag').value) f.tag = $('#fTag').value;
    if ($('#fQ').value.trim()) f.q = $('#fQ').value.trim();
    if ($('#fMin').value) f.min_amount = $('#fMin').value;
    if ($('#fMax').value) f.max_amount = $('#fMax').value;
    return f;
  }

  function applyRange(range) {
    const now = new Date();
    let since = '', until = '';
    if (range === 'month') { since = toDate(monthStart(now) / 1000); }
    else if (range === 'lastMonth') {
      const s = new Date(now.getFullYear(), now.getMonth() - 1, 1);
      const e = new Date(now.getFullYear(), now.getMonth(), 0);
      since = toDate(s / 1000); until = toDate(e / 1000);
    } else if (range === 'week') {
      const d = new Date(now); const day = (d.getDay() + 6) % 7; d.setDate(d.getDate() - day);
      since = toDate(d / 1000);
    } else if (range === 'today') { since = until = todayISO(); }
    else if (range === 'year') { since = `${now.getFullYear()}-01-01`; }
    $('#fSince').value = since;
    $('#fUntil').value = until;
    state.range = range;
    state.page = 0;
    $$('#quickRow .chip[data-range]').forEach((c) => c.classList.toggle('on', c.dataset.range === range));
    loadBills();
  }

  async function renderBills() {
    if (state.range && !$('#fSince').value && !$('#fUntil').value) applyRange(state.range);
    else loadBills();
  }

  async function loadBills() {
    const filters = currentFilters();
    state.filters = filters;
    const params = Object.assign({}, filters, {
      limit: state.pageSize,
      offset: state.page * state.pageSize,
      order: state.order,
    });
    const tbody = $('#billBody');
    tbody.innerHTML = skeletonRows(6);
    try {
      const [list, sum] = await Promise.all([
        api('/api/v1/bills?' + qs(params)),
        api('/api/v1/stats/filtered?' + qs(filters)).catch(() => null),
      ]);
      state.rows = list.items || [];
      state.total = list.total || 0;
      renderBillTable();
      $('#pagerInfo').textContent = state.total
        ? `${state.page * state.pageSize + 1}–${state.page * state.pageSize + state.rows.length} / ${state.total}`
        : '0 条';
      if (sum) {
        $('#smCount').textContent = sum.count != null ? sum.count : state.total;
        $('#smExpense').textContent = yuan(sum.expense);
        $('#smIncome').textContent = yuan(sum.income);
        $('#smNet').textContent = signed(sum.net);
        $('#smNet').className = Number(sum.net) >= 0 ? 'inc' : 'exp';
      }
      const totalPages = Math.ceil(state.total / state.pageSize) || 1;
      $('#btnPrev').disabled = state.page <= 0;
      $('#btnNext').disabled = state.page + 1 >= totalPages;
      updateExport();
    } catch (e) {
      tbody.innerHTML = '';
      if (e.status === 401) { showGate({}); return; }
      toast('账单加载失败：' + e.message, 'err');
    }
  }

  function skeletonRows(n) {
    return Array.from({ length: n }).map(() =>
      '<tr class="sk"><td colspan="10"><span class="sk-line"></span></td></tr>').join('');
  }

  function renderBillTable() {
    const tbody = $('#billBody');
    const cats = (state.meta && state.meta.category_names) || {};
    const assets = (state.meta && state.meta.asset_names) || {};
    const books = (state.meta && state.meta.book_names) || {};
    const bookMap = {};
    ((state.meta && state.meta.books) || []).forEach((b) => { bookMap[b.bookid] = b.name; });
    $('#billEmpty').hidden = state.rows.length > 0;
    $('#billTable').hidden = state.rows.length === 0;
    tbody.innerHTML = state.rows.map((b) => {
      const tone = typeTone(b.type);
      const tags = ((b.extra || {}).tags) || [];
      const checked = state.selected.has(String(b.id)) ? 'checked' : '';
      return `<tr data-id="${esc(b.id)}" class="${checked ? 'sel' : ''}">
        <td class="col-check"><input type="checkbox" class="row-check" ${checked}></td>
        <td class="mono">${toDateTime(b.time)}</td>
        <td><span class="tag type-${tone}">${typeName(b.type)}</span></td>
        <td class="num ${tone}">${Number(b.type) === 0 ? '-' : Number(b.type) === 1 ? '+' : ''}${money(b.money)}</td>
        <td>${esc(cats[b.cateid] || '')}</td>
        <td>${esc(assets[b.assetid] || '')}</td>
        <td class="remark" title="${esc(b.remark || '')}">${esc(b.remark || '')}</td>
        <td>${tags.slice(0, 2).map((t) => `<span class="mini-tag">${esc(t)}</span>`).join('')}</td>
        <td>${esc(bookMap[b.bookid] || '')}</td>
        <td class="col-ops"><button class="row-edit" title="编辑">编辑</button></td>
      </tr>`;
    }).join('');

    $$('#billBody tr[data-id]').forEach((tr) => {
      tr.addEventListener('click', (e) => {
        if (e.target.closest('.row-check') || e.target.closest('.row-edit')) return;
        openBill(tr.dataset.id);
      });
      const chk = $('.row-check', tr);
      chk.addEventListener('change', () => {
        const id = String(tr.dataset.id);
        if (chk.checked) state.selected.add(id); else state.selected.delete(id);
        tr.classList.toggle('sel', chk.checked);
        syncBatchBar();
      });
      $('.row-edit', tr).addEventListener('click', (ev) => {
        ev.stopPropagation();
        const bill = state.rows.find((b) => String(b.id) === String(tr.dataset.id));
        if (bill) openEdit(bill);
        else openBill(tr.dataset.id, true);
      });
    });
    syncBatchBar();
  }

  function updateExport() {
    const fmt = $('#exportFmt').value;
    const q = Object.assign({}, state.filters, { format: fmt });
    $('#btnExport').href = '/api/v1/export?' + qs(q);
  }

  function syncBatchBar() {
    const n = state.selected.size;
    $('#batchBar').hidden = n === 0;
    $('#selCount').textContent = n;
  }

  /* ================= 分析 ================= */
  async function renderAnalysis() {
    try {
      const [ins, cats, bal, week, trend] = await Promise.all([
        api('/api/v1/stats/insights'),
        api('/api/v1/stats/by-category?since=' + encodeURIComponent(`${new Date().getFullYear()}-01-01`)),
        api('/api/v1/balance'),
        api('/api/v1/stats/weekday'),
        api('/api/v1/stats/trend?months=12'),
      ]);
      const catNames = (state.meta && state.meta.category_names) || {};
      $('#inStreak').textContent = (ins.streak_days || 0) + ' 天';
      $('#inDaily').textContent = yuan(ins.month_daily_avg || 0);
      $('#inMom').textContent = pct(ins.mom_change_pct);
      $('#inMom').className = ins.mom_change_pct == null ? '' : (ins.mom_change_pct > 0 ? 'exp' : 'inc');
      $('#inBiggest').textContent = ins.biggest_month_expense ? yuan(ins.biggest_month_expense.money) : '—';
      $('#inBiggestSub').textContent = ins.biggest_month_expense
        ? `${ins.biggest_month_expense.remark || catNames[ins.biggest_month_expense.cateid] || '—'} · ${toDate(ins.biggest_month_expense.time)}`
        : '本月还没有支出';
      $('#inDays').textContent = (ins.record_days || 0) + ' 天';

      const anomalies = ins.anomalies || [];
      $('#anomalyPanel').hidden = anomalies.length === 0;
      $('#anomalyBox').innerHTML = anomalies.map((a) =>
        `<div class="anomaly-item"><b>${yuan(a.money)}</b><span>${esc(a.remark || catNames[a.cateid] || '异常支出')}</span><i>${toDate(a.time)} · ${a.ratio ? a.ratio + '×' : ''}</i></div>`).join('');

      $('#catRangeHint').textContent = `${new Date().getFullYear()} 年至今`;
      Charts.bars($('#catBars'), (cats.items || []).filter((c) => Number(c.type) === 0).slice(0, 12).map((c) => ({ name: c.name, amount: c.amount })), { tone: 'exp' });

      const funds = (bal.funds || []).concat(bal.credits || []);
      Charts.bars($('#assetBars'), funds.map((a) => ({ name: a.name, amount: a.money })), { tone: 'brand' });
      Charts.week($('#weekChart'), (week.items || []).map((d) => ({ name: d.name, amount: d.expense })), {
        onPick: () => {}, // 星期没有对应筛选接口：点击只做固定高亮
      });
      Charts.trend($('#anTrend'), trend.items || [], { onPick: (p) => drillMonth(p.month) });
    } catch (e) {
      if (e.status === 401) { showGate({}); return; }
      toast('分析加载失败：' + e.message, 'err');
    }
  }

  /* ================= 预算 ================= */
  async function renderBudget() {
    try {
      const months = await api('/api/v1/budget/months');
      state.budgetMonths = months.items || [];
      const sel = $('#budgetMonth');
      const list = state.budgetMonths.length ? state.budgetMonths : [{ year: new Date().getFullYear(), month: new Date().getMonth() + 1 }];
      sel.innerHTML = list.map((m) => `<option value="${m.year}-${m.month}">${m.year} 年 ${m.month} 月</option>`).join('');
      const now = new Date();
      const current = list.find((m) => m.year === now.getFullYear() && m.month === now.getMonth() + 1);
      sel.value = current ? `${current.year}-${current.month}` : `${list[0].year}-${list[0].month}`;
      await loadBudget();
    } catch (e) {
      toast('预算加载失败：' + e.message, 'err');
    }
  }

  async function loadBudget() {
    const [y, m] = ($('#budgetMonth').value || '').split('-').map(Number);
    const host = $('#budgetBody');
    host.innerHTML = '<div class="skeleton"></div>';
    try {
      const r = await api(`/api/v1/budget?year=${y}&month=${m}`);
      const items = r.items || [];
      if (!items.length) {
        host.innerHTML = `<div class="empty-state"><div class="empty-icon">◎</div><b>这个月没有预算</b><span>预算来自钱迹客户端，用 import-local 导入后即可显示</span></div>`;
        return;
      }
      const head = `<div class="budget-sum">
        <div><span>预算总额</span><b>${yuan(r.total_budget)}</b></div>
        <div><span>已用</span><b class="exp">${yuan(r.total_used)}</b></div>
        <div><span>剩余</span><b class="${r.total_remaining < 0 ? 'exp' : 'inc'}">${yuan(r.total_remaining)}</b></div>
        <div><span>使用率</span><b>${r.total_used_pct == null ? '—' : r.total_used_pct + '%'}</b></div>
      </div>`;
      host.innerHTML = head + items.map((i) => {
        const used = i.used != null ? i.used : 0;
        const p = Math.min(100, i.used_pct || 0);
        const status = i.status || 'ok';
        const book = ((state.meta && state.meta.books) || []).find((b) => String(b.bookid) === String(i.book_id));
        return `<div class="budget-row ${status}">
          <div class="budget-row-head">
            <span class="budget-name">${esc(book ? book.name : '账本 ' + i.book_id)}<i>${i.scope === 'total' ? '总预算' : '分类预算'}</i></span>
            <span class="budget-nums">${yuan(used)} / ${yuan(i.budget)}<b>${i.used_pct == null ? '' : i.used_pct + '%'}</b></span>
          </div>
          <div class="track"><i class="${status}" style="width:${p}%"></i></div>
        </div>`;
      }).join('');
      await renderPace(y, m, r.total_budget || 0, r.total_used || 0);
    } catch (e) {
      host.innerHTML = `<div class="empty-state"><b>加载失败</b><span>${esc(e.message)}</span></div>`;
    }
  }

  /* 本月支出节奏：累计曲线 vs 预算线 + 剩余每日可用 */
  async function renderPace(year, month, budgetTotal, used) {
    const lastDay = new Date(year, month, 0).getDate();
    const since = `${year}-${pad(month)}-01`;
    const until = `${year}-${pad(month)}-${pad(lastDay)}`;
    try {
      const r = await api(`/api/v1/stats/daily?since=${since}&until=${until}`);
      const items = r.items || [];
      const byDay = {};
      items.forEach((d) => { byDay[Number(String(d.date).slice(-2))] = Number(d.expense) || 0; });
      const now = new Date();
      const isCurrent = now.getFullYear() === year && now.getMonth() + 1 === month;
      const elapsed = isCurrent ? now.getDate() : lastDay;
      const cum = [];
      let acc = 0;
      for (let d = 1; d <= elapsed; d++) { acc += byDay[d] || 0; cum.push(round2(acc)); }
      const avg = acc / Math.max(1, elapsed);
      const forecast = avg * lastDay;
      const leftDays = Math.max(0, lastDay - elapsed);
      const remaining = Math.max(0, budgetTotal - acc);
      const safe = leftDays > 0 ? remaining / leftDays : remaining;

      $('#paceDays').textContent = `${elapsed} / ${lastDay} 天`;
      $('#paceAvg').textContent = yuan(avg);
      $('#paceForecast').textContent = yuan(forecast);
      $('#paceSafe').textContent = leftDays > 0 ? yuan(safe) + ' / 天' : '本月已结束';
      const badge = $('#paceBadge');
      if (budgetTotal > 0) {
        if (forecast > budgetTotal) {
          badge.textContent = `按当前节奏将超支 ${yuan(forecast - budgetTotal)}`;
          badge.className = 'pace-badge over';
        } else {
          badge.textContent = `节奏安全，月底约余 ${yuan(budgetTotal - forecast)}`;
          badge.className = 'pace-badge ok';
        }
      } else {
        badge.textContent = '本月未设预算';
        badge.className = 'pace-badge';
      }
      Charts.pace($('#paceChart'), {
        cum,
        budget: budgetTotal,
        onPick: (p) => drillDay(year, month, p.day),
      });
    } catch (e) {
      $('#paceChart').innerHTML = `<div class="chart-empty">节奏数据加载失败：${esc(e.message)}</div>`;
    }
  }

  function round2(v) { return Math.round((Number(v) || 0) * 100) / 100; }

  /* ================= 历史 ================= */
  async function renderHistory() {
    const limit = 30;
    try {
      const r = await api(`/api/v1/audit?limit=${limit}&offset=${state.auditPage * limit}`);
      const items = r.items || [];
      $('#auditEmpty').hidden = items.length > 0;
      $('#auditBody').innerHTML = items.map((a) => {
        const action = ACTION[a.action] || a.action;
        const before = a.before || {};
        const after = a.after || {};
        const amount = after.money != null ? after.money : before.money;
        return `<tr>
          <td class="mono">${toDateTime(a.created_at)}</td>
          <td><span class="tag ${a.action === 'create' ? 'inc' : a.action === 'delete' ? 'exp' : 'tr'}">${esc(action)}</span></td>
          <td class="mono small">${esc(String(a.bill_id || '').slice(-10))}</td>
          <td>${amount != null ? yuan(amount) : '—'} ${after.remark ? esc(String(after.remark).slice(0, 24)) : ''}</td>
          <td class="col-ops">${a.action === 'update' || a.action === 'delete' ? `<button class="row-edit" data-undo="${esc(a.bill_id)}">撤销</button>` : ''}</td>
        </tr>`;
      }).join('');
      $$('#auditBody [data-undo]').forEach((b) => b.addEventListener('click', () => undoBill(b.dataset.undo)));
      state.auditTotal = r.total || 0;
      $('#auditPagerInfo').textContent = `第 ${state.auditPage + 1} 页 · 共 ${r.total || 0} 条`;
      $('#auditPrev').disabled = state.auditPage <= 0;
      $('#auditNext').disabled = (state.auditPage + 1) * limit >= (r.total || 0);
    } catch (e) {
      toast('历史加载失败：' + e.message, 'err');
    }
  }

  const ACTION = { create: '新增', update: '修改', delete: '删除', restore: '恢复', undo: '撤销' };

  /* ================= 账单明细抽屉 ================= */
  let drawerEl = null;

  async function openBill(id, editMode) {
    drawerEl = $('#drawer');
    $('#drawerRoot').hidden = false;
    requestAnimationFrame(() => $('#drawerRoot').classList.add('in'));
    drawerEl.innerHTML = '<div class="drawer-loading"><span class="sk-line"></span></div>';
    try {
      const [detail, audit] = await Promise.all([
        api('/api/v1/bills/' + encodeURIComponent(id)),
        api('/api/v1/audit?bill_id=' + encodeURIComponent(id) + '&limit=5').catch(() => ({ items: [] })),
      ]);
      const bill = detail.item || detail.bill || detail;
      renderDrawer(bill, audit.items || []);
      if (editMode) setTimeout(() => openEdit(bill), 120);
    } catch (e) {
      drawerEl.innerHTML = `<div class="drawer-inner"><div class="empty-state"><b>加载失败</b><span>${esc(e.message)}</span></div></div>`;
    }
  }

  function renderDrawer(bill, audit) {
    const cats = (state.meta && state.meta.category_names) || {};
    const assets = (state.meta && state.meta.asset_names) || {};
    const tone = typeTone(bill.type);
    const tags = ((bill.extra || {}).tags) || [];
    const images = bill.images || [];
    const auditRows = (audit || []).map((a) => `<li><span>${esc(ACTION[a.action] || a.action)}</span><b>${toDateTime(a.created_at)}</b></li>`).join('');
    const hasUndo = (audit || []).some((a) => a.action === 'update' || a.action === 'delete');
    drawerEl.innerHTML = `
      <div class="drawer-inner">
        <header class="drawer-head">
          <span class="tag type-${tone}">${typeName(bill.type)}</span>
          <button class="icon-btn sm" id="drawerClose" title="关闭">×</button>
        </header>
        <div class="drawer-amount ${tone}">${Number(bill.type) === 1 ? '+' : Number(bill.type) === 0 ? '-' : ''}${money(bill.money)}</div>
        <div class="drawer-sub">${esc(bill.remark || cats[bill.cateid] || '无备注')}</div>
        <dl class="kv">
          <div><dt>时间</dt><dd class="mono">${toDateTime(bill.time)}</dd></div>
          <div><dt>分类</dt><dd>${esc(cats[bill.cateid] || '—')}</dd></div>
          <div><dt>资产</dt><dd>${esc(assets[bill.assetid] || '—')}</dd></div>
          <div><dt>标签</dt><dd>${tags.length ? tags.map((t) => `<span class="mini-tag">${esc(t)}</span>`).join('') : '—'}</dd></div>
          <div><dt>账单 ID</dt><dd class="mono small">${esc(bill.id)}</dd></div>
        </dl>
        ${images.length ? `<div class="drawer-section"><h3>凭证图片</h3><div class="thumbs">${images.map((k) =>
          `<button class="thumb" data-img="${esc(k)}"><img src="/api/v1/image/${encodeURIComponent(k)}?style=small" loading="lazy" alt=""></button>`).join('')}</div></div>` : ''}
        ${auditRows ? `<div class="drawer-section"><h3>修改记录</h3><ul class="audit-mini">${auditRows}</ul></div>` : ''}
        <div class="drawer-actions">
          <button class="btn" id="drawerEdit">编辑</button>
          ${hasUndo ? '<button class="btn" id="drawerUndo">撤销上次修改</button>' : ''}
          <button class="btn danger" id="drawerDelete">删除</button>
        </div>
      </div>`;
    $('#drawerClose').onclick = closeDrawer;
    $('#drawerEdit').onclick = () => openEdit(bill);
    if (hasUndo) $('#drawerUndo').onclick = () => undoBill(bill.id);
    $('#drawerDelete').onclick = () => deleteBill(bill.id);
    $$('.thumb', drawerEl).forEach((t) => t.addEventListener('click', () => openLightbox(t.dataset.img)));
  }

  function closeDrawer() {
    const root = $('#drawerRoot');
    if (!root || root.hidden) return; // 没打开过就别动，Esc 空按也不该报错
    root.classList.remove('in');
    setTimeout(() => {
      root.hidden = true;
      if (drawerEl) drawerEl.innerHTML = '';
    }, 200);
  }

  function openLightbox(key) {
    $('#lightbox').hidden = false;
    $('#lbImg').src = `/api/v1/image/${encodeURIComponent(key)}?style=origin`;
    $('#lbCap').textContent = key;
  }

  /* ================= 弹窗 ================= */
  function openModal(html, opts) {
    const root = $('#modalRoot');
    root.hidden = false;
    const modal = $('#modal');
    modal.className = 'modal ' + ((opts && opts.wide) ? 'wide' : '');
    modal.innerHTML = html;
    requestAnimationFrame(() => root.classList.add('in'));
    const close = () => closeModal();
    const x = $('.modal-x', modal);
    if (x) x.onclick = close;
    return modal;
  }

  function closeModal() {
    const root = $('#modalRoot');
    root.classList.remove('in');
    setTimeout(() => { root.hidden = true; $('#modal').innerHTML = ''; }, 180);
  }

  function confirmDialog(title, text, okText, danger) {
    return new Promise((resolve) => {
      const m = openModal(`
        <header class="modal-head"><h2>${esc(title)}</h2><button class="icon-btn sm modal-x">×</button></header>
        <div class="modal-body"><p class="confirm-text">${esc(text)}</p></div>
        <footer class="modal-foot">
          <button class="btn" data-act="cancel">取消</button>
          <button class="btn ${danger ? 'danger' : 'primary'}" data-act="ok">${esc(okText || '确定')}</button>
        </footer>`);
      $('[data-act="cancel"]', m).onclick = () => { closeModal(); resolve(false); };
      $('[data-act="ok"]', m).onclick = () => { closeModal(); resolve(true); };
      $('.modal-x', m).onclick = () => { closeModal(); resolve(false); };
    });
  }

  /* ================= 新建 / 编辑 ================= */
  function formOptions(type, bookId) {
    const meta = state.meta || {};
    const cats = (meta.categories || []).filter((c) => String(c.type) === String(type)
      && (bookId == null || String(c.bookid) === String(bookId)));
    const assets = meta.assets || [];
    return { cats, assets };
  }

  function billForm(bill) {
    const isEdit = !!bill;
    const type = isEdit ? Number(bill.type) : 0;
    const bookId = isEdit ? bill.bookid : -1;
    const { cats, assets } = formOptions(type, bookId);
    const tags = ((bill && bill.extra && bill.extra.tags) || []).join(', ');
    return `
      <header class="modal-head"><h2>${isEdit ? '编辑账单' : '记一笔'}</h2><button class="icon-btn sm modal-x">×</button></header>
      <div class="modal-body">
        <div class="seg" id="formType">
          ${[0, 1, 2].map((t) => `<button type="button" data-type="${t}" class="${type === t ? 'on' : ''}">${TYPE[t]}</button>`).join('')}
        </div>
        <label class="field big"><span>金额</span><input id="fMoney" type="number" step="0.01" min="0" value="${isEdit ? esc(bill.money) : ''}" placeholder="0.00" autocomplete="off"></label>
        <div class="form-grid">
          <label class="field"><span>分类</span><select id="fCateId">${cats.map((c) => `<option value="${esc(c.id)}" ${isEdit && String(c.id) === String(bill.cateid) ? 'selected' : ''}>${esc(c.name)}</option>`).join('')}</select></label>
          <label class="field"><span>资产</span><select id="fAssetId">${assets.map((a) => `<option value="${esc(a.id)}" ${isEdit && String(a.id) === String(bill.assetid) ? 'selected' : ''}>${esc(a.name)}</option>`).join('')}</select></label>
          <label class="field"><span>账本</span><select id="fBookId">${((state.meta && state.meta.books) || []).map((b) => `<option value="${esc(b.bookid)}" ${String(b.bookid) === String(bookId) ? 'selected' : ''}>${esc(b.name)}</option>`).join('')}</select></label>
          <label class="field"><span>时间</span><input id="fTime" type="datetime-local" value="${isEdit ? toDateTime(bill.time).replace(' ', 'T') : new Date().toISOString().slice(0, 16)}"></label>
        </div>
        <label class="field"><span>备注</span><input id="fRemark" value="${isEdit ? esc(bill.remark || '') : ''}" maxlength="200" placeholder="比如：午饭、地铁"></label>
        <label class="field"><span>标签（逗号分隔）</span><input id="fTags" value="${esc(tags)}" placeholder="可选"></label>
        <div class="preview-box" id="formPreview" hidden></div>
      </div>
      <footer class="modal-foot">
        <button class="btn" data-act="cancel">取消</button>
        <button class="btn primary" data-act="save">${isEdit ? '保存' : '新增'}</button>
      </footer>`;
  }

  function openCreate() {
    const m = openModal(billForm(null));
    const cancel = $('[data-act="cancel"]', m);
    cancel.onclick = closeModal;
    $$('#formType button', m).forEach((b) => b.addEventListener('click', () => {
      $$('#formType button', m).forEach((x) => x.classList.toggle('on', x === b));
      const bookId = Number($('#fBookId', m).value);
      const { cats } = formOptions(Number(b.dataset.type), bookId);
      $('#fCateId', m).innerHTML = cats.map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join('');
    }));
    $('#fBookId', m).addEventListener('change', () => {
      const t = Number(($('#formType .on', m) || {}).dataset ? $('#formType .on', m).dataset.type : 0);
      const { cats } = formOptions(t, Number($('#fBookId', m).value));
      $('#fCateId', m).innerHTML = cats.map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join('');
    });
    $('[data-act="save"]', m).onclick = async () => {
      const body = {
        money: Number($('#fMoney', m).value),
        type: Number(($('#formType .on', m) || { dataset: { type: '0' } }).dataset.type),
        cateid: $('#fCateId', m).value,
        assetid: $('#fAssetId', m).value,
        book_id: Number($('#fBookId', m).value),
        bill_time: ($('#fTime', m).value || '').replace('T', ' ') || undefined,
        remark: $('#fRemark', m).value,
        tags: $('#fTags', m).value.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
      };
      if (!body.money || body.money <= 0) return toast('金额要大于 0', 'err');
      try {
        const preview = await api('/api/v1/bills?dry_run=true', {
          method: 'POST',
          body: JSON.stringify(body),
          headers: { 'Idempotency-Key': 'ui-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8) },
        });
        const pv = preview.preview || preview.would_create || preview;
        const ok = await confirmDialog('确认新增这笔账单？',
          `${typeName(body.type)} ¥${money(body.money)} · ${(preview.note || '预览通过')}`, '确认新增');
        if (!ok) return;
        await api('/api/v1/bills', {
          method: 'POST',
          body: JSON.stringify(body),
          headers: { 'Idempotency-Key': 'ui-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8) },
        });
        toast('已新增', 'ok');
        closeModal();
        refreshAll();
      } catch (e) {
        toast('新增失败：' + e.message, 'err');
      }
    };
  }

  function openEdit(bill) {
    const m = openModal(billForm(bill));
    $('[data-act="cancel"]', m).onclick = closeModal;
    $$('#formType button', m).forEach((b) => b.addEventListener('click', () => {
      $$('#formType button', m).forEach((x) => x.classList.toggle('on', x === b));
    }));
    $('[data-act="save"]', m).onclick = async () => {
      const patch = {
        money: Number($('#fMoney', m).value),
        type: Number(($('#formType .on', m) || { dataset: { type: '0' } }).dataset.type),
        cateid: Number($('#fCateId', m).value),
        assetid: Number($('#fAssetId', m).value),
        book_id: Number($('#fBookId', m).value),
        bill_time: ($('#fTime', m).value || '').replace('T', ' '),
        remark: $('#fRemark', m).value,
        tags: $('#fTags', m).value.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
      };
      if (!patch.money || patch.money <= 0) return toast('金额要大于 0', 'err');
      try {
        const preview = await api(`/api/v1/bills/${encodeURIComponent(bill.id)}?dry_run=true`, {
          method: 'PATCH', body: JSON.stringify(patch),
        });
        const changes = (preview.changes || preview.diff || []);
        const text = changes.length
          ? changes.map((c) => `${c.field}: ${c.from ?? '—'} → ${c.to ?? '—'}`).join('\n')
          : (preview.note || '字段已确认，将提交修改');
        const ok = await confirmDialog('确认保存修改？', text, '保存');
        if (!ok) return;
        await api(`/api/v1/bills/${encodeURIComponent(bill.id)}`, { method: 'PATCH', body: JSON.stringify(patch) });
        toast('已保存', 'ok');
        closeModal();
        closeDrawer();
        refreshAll();
      } catch (e) {
        toast('保存失败：' + e.message, 'err');
      }
    };
  }

  /* ================= 删除 / 撤销 ================= */
  async function deleteBill(id) {
    const ok = await confirmDialog('删除这笔账单？', '会同步删除上游数据，并记入审计，可从审计恢复。', '删除', true);
    if (!ok) return;
    try {
      await api(`/api/v1/bills/${encodeURIComponent(id)}`, { method: 'DELETE' });
      toast('已删除', 'ok');
      closeDrawer();
      refreshAll();
    } catch (e) { toast('删除失败：' + e.message, 'err'); }
  }

  async function undoBill(id) {
    try {
      const preview = await api(`/api/v1/bills/${encodeURIComponent(id)}/undo?dry_run=true`, { method: 'POST' });
      const ok = await confirmDialog('撤销对这笔账单的修改？', preview.note || '会恢复到上一次快照', '撤销');
      if (!ok) return;
      await api(`/api/v1/bills/${encodeURIComponent(id)}/undo`, { method: 'POST' });
      toast('已撤销', 'ok');
      closeDrawer();
      refreshAll();
    } catch (e) { toast('撤销失败：' + e.message, 'err'); }
  }

  async function batchPatch(field, value) {
    const ids = Array.from(state.selected);
    if (!ids.length) return;
    const patch = {};
    patch[field] = value;
    try {
      const preview = await api('/api/v1/bills/batch?dry_run=true', {
        method: 'POST', body: JSON.stringify({ ids, patch }),
      });
      const ok = await confirmDialog(`批量修改 ${ids.length} 笔？`, preview.note || '会按同一组字段提交', '提交');
      if (!ok) return;
      await api('/api/v1/bills/batch', { method: 'POST', body: JSON.stringify({ ids, patch }) });
      toast('已提交', 'ok');
      state.selected.clear();
      refreshAll();
    } catch (e) { toast('批量修改失败：' + e.message, 'err'); }
  }

  async function bulkDelete() {
    const ids = Array.from(state.selected);
    if (!ids.length) return;
    const ok = await confirmDialog(
      `删除选中的 ${ids.length} 笔账单？`,
      '会同步删除上游数据，并记入审计日志（可在「操作历史」里恢复）。',
      '删除',
      true,
    );
    if (!ok) return;
    try {
      const r = await api('/api/v1/bills/batch-delete', { method: 'POST', body: JSON.stringify({ ids }) });
      const missing = (r.missing || []).length;
      const deleted = r.deleted != null ? r.deleted : ids.length - missing;
      toast(missing ? `已删除 ${deleted} 笔，${missing} 笔本地找不到` : `已删除 ${deleted} 笔`, missing ? 'err' : 'ok');
      state.selected.clear();
      refreshAll();
    } catch (e) {
      toast('批量删除失败：' + e.message, 'err');
    }
  }

  function openBulkPicker(kind) {
    const meta = state.meta || {};
    let options = [];
    if (kind === 'cateid') options = (meta.categories || []).map((c) => ({ v: c.id, label: c.name }));
    if (kind === 'assetid') options = (meta.assets || []).map((a) => ({ v: a.id, label: a.name }));
    const m = openModal(`
      <header class="modal-head"><h2>批量修改</h2><button class="icon-btn sm modal-x">×</button></header>
      <div class="modal-body">
        ${kind === 'tags'
          ? '<label class="field"><span>新标签（逗号分隔）</span><input id="bulkVal" placeholder="例如：报销,出差"></label>'
          : `<label class="field"><span>选择</span><select id="bulkVal">${options.map((o) => `<option value="${esc(o.v)}">${esc(o.label)}</option>`).join('')}</select></label>`}
      </div>
      <footer class="modal-foot"><button class="btn" data-act="cancel">取消</button><button class="btn primary" data-act="ok">应用</button></footer>`);
    $('[data-act="cancel"]', m).onclick = closeModal;
    $('.modal-x', m).onclick = closeModal;
    $('[data-act="ok"]', m).onclick = () => {
      const raw = $('#bulkVal', m).value;
      const val = kind === 'tags' ? raw.split(/[,，]/).map((s) => s.trim()).filter(Boolean) : Number(raw);
      closeModal();
      batchPatch(kind, val);
    };
  }

  /* ================= 主题 / 隐私 ================= */
  function applyTheme(mode) {
    const dark = mode === 'dark' || (mode === 'auto' && matchMedia('(prefers-color-scheme: dark)').matches);
    document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light');
    localStorage.setItem('qj-theme', mode);
    // 图表颜色跟随主题，需要重绘
    if (state.loaded.overview) {
      renderers[state.view] && renderers[state.view](true);
    }
  }

  function applyPrivacy() {
    document.body.classList.toggle('privacy', state.privacy);
    localStorage.setItem('qj-privacy', state.privacy ? '1' : '0');
    const label = $('#btnPrivacy span');
    if (label) label.textContent = state.privacy ? '显示金额' : '隐藏金额';
  }

  /* ================= 绑定 ================= */
  function bindChrome() {
    bindNavTips();
    $$('.nav-item[data-view]').forEach((el) => el.addEventListener('click', () => {
      setView(el.dataset.view);
      document.body.classList.remove('sidebar-open');
    }));
    $$('[data-goto]').forEach((el) => el.addEventListener('click', () => setView(el.dataset.goto)));

    $('#btnSidebar').onclick = (e) => {
      e.stopPropagation();
      const open = document.body.classList.toggle('sidebar-open');
      $('#btnSidebar').setAttribute('aria-expanded', open ? 'true' : 'false');
    };
    // 点侧栏外部关闭（捕获阶段拦住，避免误触到下面被遮住的按钮）
    document.addEventListener('click', (e) => {
      if (!document.body.classList.contains('sidebar-open')) return;
      if (e.target.closest && (e.target.closest('#sidebar') || e.target.closest('#btnSidebar'))) return;
      e.preventDefault();
      e.stopPropagation();
      closeSidebar();
    }, true);
    // 手机上用底部抽屉时锁住背景滚动，关闭后恢复
    function closeSidebar() {
      document.body.classList.remove('sidebar-open');
      const b = $('#btnSidebar');
      if (b) b.setAttribute('aria-expanded', 'false');
    }
    window.addEventListener('resize', () => {
      if (window.innerWidth > 900) closeSidebar();
    });
    window.__qjCloseSidebar = closeSidebar;
    $('#btnAdd').onclick = openCreate;
    $('#btnOpenAi').onclick = () => setView('ai');
    $('#btnTheme').onclick = () => {
      clearTimeout(window.__themeTimer);
      window.__themeTimer = setTimeout(() => {
        const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
        applyTheme(next);
      }, 180);
    };
    $('#btnTheme').ondblclick = () => {
      clearTimeout(window.__themeTimer);
      applyTheme('auto');
      toast('跟随系统主题');
    };
    $('#btnPrivacy').onclick = () => { state.privacy = !state.privacy; applyPrivacy(); };
    // 概览洞察卡：点一下去看对应明细
    $$('#ovInsights [data-insight]').forEach((card) => {
      card.addEventListener('click', () => {
        const kind = card.dataset.insight;
        if (kind === 'streak') { setView('analysis'); return; }
        const b = monthBounds(state.ovMonth || monthKey());
        if (kind === 'biggest') {
          gotoBills({ since: b && b.since, until: b && b.until, note: '已切到本月账单，可按金额排序' });
          state.order = 'amount_desc';
          return;
        }
        gotoBills({ since: b && b.since, until: b && b.until, note: '已切到本月账单' });
      });
    });
    $('#btnMore').onclick = openMore;
    $('#accountBtn').onclick = openAccount;

    $('#btnSync').onclick = async (ev) => {
      const btn = ev.currentTarget;
      btn.classList.add('busy');
      try {
        const r = await api('/api/v1/sync', { method: 'POST' });
        toast(`同步完成：新增 ${r.added != null ? r.added : '?'} 条`, 'ok');
        await refreshAll();
      } catch (e) {
        toast('同步失败：' + e.message, 'err');
      } finally {
        btn.classList.remove('busy');
      }
    };

    // 账单页
    $('#filtersCard').hidden = true;
    $('#btnAdvanced').onclick = () => {
      const card = $('#filtersCard');
      card.hidden = !card.hidden;
      $('#btnAdvanced').classList.toggle('on', !card.hidden);
    };
    $$('#quickRow .chip[data-range]').forEach((c) => c.addEventListener('click', () => applyRange(c.dataset.range)));
    ['#fSince', '#fUntil', '#fBook', '#fType', '#fCate', '#fAsset', '#fTag', '#fMin', '#fMax'].forEach((sel) => {
      $(sel).addEventListener('change', () => { state.page = 0; loadBills(); });
    });
    let qTimer = null;
    $('#fQ').addEventListener('input', () => {
      clearTimeout(qTimer);
      qTimer = setTimeout(() => { state.page = 0; loadBills(); }, 320);
    });
    $('#btnReset').onclick = () => {
      ['#fSince', '#fUntil', '#fBook', '#fType', '#fCate', '#fAsset', '#fTag', '#fQ', '#fMin', '#fMax'].forEach((s) => { $(s).value = ''; });
      state.range = '';
      $$('#quickRow .chip[data-range]').forEach((c) => c.classList.remove('on'));
      state.page = 0;
      loadBills();
    };
    $('#exportFmt').addEventListener('change', updateExport);
    $('#btnExport').addEventListener('click', updateExport);
    $('#pageSize').value = String(state.pageSize);
    $('#pageSize').addEventListener('change', (e) => {
      state.pageSize = Number(e.target.value);
      localStorage.setItem('qj-pageSize', String(state.pageSize));
      state.page = 0;
      loadBills();
    });
    $('#btnPrev').onclick = () => { if (state.page > 0) { state.page--; loadBills(); } };
    $('#btnNext').onclick = () => { state.page++; loadBills(); };
    $('#chkAll').addEventListener('change', (e) => {
      state.rows.forEach((b) => {
        if (e.target.checked) state.selected.add(String(b.id)); else state.selected.delete(String(b.id));
      });
      renderBillTable();
    });
    $('#thTime').onclick = () => {
      state.order = state.order === 'time_desc' ? 'time_asc' : 'time_desc';
      state.page = 0; loadBills();
    };
    $('#thAmount').onclick = () => {
      state.order = state.order === 'amount_desc' ? 'amount_asc' : 'amount_desc';
      state.page = 0; loadBills();
    };
    $('#btnBulkClear').onclick = () => { state.selected.clear(); renderBillTable(); };
    $('#btnBulkCate').onclick = () => openBulkPicker('cateid');
    $('#btnBulkAsset').onclick = () => openBulkPicker('assetid');
    $('#btnBulkTag').onclick = () => openBulkPicker('tags');
    $('#btnBulkDelete').onclick = bulkDelete;
    $('#budgetMonth').addEventListener('change', loadBudget);
    $('#auditPrev').onclick = () => { if (state.auditPage > 0) { state.auditPage--; renderHistory(); } };
    $('#auditNext').onclick = () => { state.auditPage++; renderHistory(); };
    $$('#ovTrendRange button').forEach((b) => b.addEventListener('click', () => {
      const span = b.dataset.span;
      if (!TREND_META[span]) return;
      // 上方月份是历史月时点跨度：先回到本月，再看这个跨度。
      // 正在看本月时，跨度按钮本身就是自然周期，区间天然一致
      const cur = monthKey();
      if ($('#ovMonth').value !== cur) {
        $('#ovMonth').value = cur;
        state.ovMonth = cur;
        applyMonthSummary(cur);
      }
      if (span === state.trendSpan) { window.Charts && window.Charts.hideTip(); renderTrend(); return; }
      state.trendSpan = span;
      localStorage.setItem('qj-trend-span', span);
      // 先清理旧提示再渲染，避免同步切回后把重绘自愈出来的 tooltip 误隐藏
      window.Charts && window.Charts.hideTip();
      renderTrend();
    }));
    $$('#ovTrendGran button').forEach((b) => b.addEventListener('click', () => {
      const gran = b.dataset.gran;
      if (!gran || gran === state.trendGran || b.disabled) return;
      state.trendGran = gran;
      localStorage.setItem('qj-trend-gran', gran);
      window.Charts && window.Charts.hideTip();
      renderTrend();
    }));
    $('#ovMonth').addEventListener('change', () => {
      const m = $('#ovMonth').value;
      state.ovMonth = m;
      // 下方趋势卡跟着月份走：跨度按钮保持当前选择，但区间锚定到所选月
      applyMonthSummary(m);
      window.Charts && window.Charts.hideTip();
      renderTrend();
    });

    $('#drawerMask').onclick = closeDrawer;
    $('#modalMask').onclick = closeModal;
    $('#lbClose').onclick = () => { $('#lightbox').hidden = true; };
    $('#lightbox').onclick = (e) => { if (e.target.id === 'lightbox') $('#lightbox').hidden = true; };

    $('#gateSubmit').onclick = submitGate;
    $('#gateOffline').onclick = enterOffline;
    ['#gateKey', '#gatePassword'].forEach((s) => $(s).addEventListener('keydown', (e) => { if (e.key === 'Enter') submitGate(); }));
    $('#gateEmail').addEventListener('keydown', (e) => { if (e.key === 'Enter') $('#gatePassword').focus(); });

    document.addEventListener('keydown', (e) => {
      if (e.target.matches('input, textarea, select')) {
        if (e.key === 'Escape') e.target.blur();
        return;
      }
      if (e.key === '/') { e.preventDefault(); setView('bills'); $('#fQ').focus(); }
      if (e.key === 'Escape') {
        closeDrawer(); closeModal(); $('#lightbox').hidden = true;
        if (window.__qjCloseSidebar) window.__qjCloseSidebar();
      }
      if (e.key === 'n' && !e.metaKey && !e.ctrlKey) openCreate();
      if (e.key === 'a' && (e.metaKey || e.ctrlKey) && state.view === 'bills') {
        e.preventDefault();
        state.rows.forEach((b) => state.selected.add(String(b.id)));
        renderBillTable();
      }
    });

    window.addEventListener('resize', () => {
      clearTimeout(window.__rz);
      window.__rz = setTimeout(() => { renderers[state.view] && renderers[state.view](true); }, 220);
    });
    window.addEventListener('hashchange', () => {
      const v = location.hash.replace('#', '');
      if (VIEW_META[v] && v !== state.view) setView(v);
    });
    applyPrivacy();
  }

  function openMore() {
    const m = openModal(`
      <header class="modal-head"><h2>更多</h2><button class="icon-btn sm modal-x">×</button></header>
      <div class="modal-body menu-list">
        <button data-act="backup">立即备份账单库</button>
        <button data-act="import">从本机客户端库导入预算</button>
        <a href="/api" target="_blank" rel="noopener">API 文档</a>
        <a href="/docs" target="_blank" rel="noopener">Swagger</a>
        <a href="/openapi.json" target="_blank" rel="noopener">openapi.json</a>
      </div>`);
    $('.modal-x', m).onclick = closeModal;
    $('[data-act="backup"]', m).onclick = async () => {
      try { await api('/api/v1/backup', { method: 'POST' }); toast('已备份', 'ok'); closeModal(); }
      catch (e) { toast('备份失败：' + e.message, 'err'); }
    };
    $('[data-act="import"]', m).onclick = async () => {
      try {
        const r = await api('/api/v1/import/local', { method: 'POST' });
        toast(`导入完成：${r.bills || 0} 条账单`, 'ok');
        closeModal(); refreshAll();
      } catch (e) { toast('导入失败：' + e.message, 'err'); }
    };
  }

  function openAccount() {
    const h = state.health || {};
    const m = openModal(`
      <header class="modal-head"><h2>账户</h2><button class="icon-btn sm modal-x">×</button></header>
      <div class="modal-body">
        <dl class="kv">
          <div><dt>邮箱</dt><dd>${esc(h.email || '未登录')}</dd></div>
          <div><dt>状态</dt><dd>${h.logged_in ? '已连接' : '离线 / 未登录'}</dd></div>
          <div><dt>缓存账单</dt><dd>${h.cached_bills || 0} 条</dd></div>
          <div><dt>最近同步</dt><dd>${h.last_sync_at ? relative(h.last_sync_at) : '—'}</dd></div>
        </dl>
      </div>
      <footer class="modal-foot"><button class="btn" data-act="switch">换个账号</button><button class="btn danger" data-act="logout">退出登录</button></footer>`);
    $('.modal-x', m).onclick = closeModal;
    $('[data-act="switch"]', m).onclick = () => { closeModal(); showGate({}); };
    $('[data-act="logout"]', m).onclick = async () => {
      const ok = await confirmDialog('退出登录？', '会清空本服务保存的钱迹凭据，下次需要重新输入账号密码。', '退出', true);
      if (!ok) return;
      try {
        await api('/api/v1/auth/logout', { method: 'POST' });
        toast('已退出', 'ok');
        location.reload();
      } catch (e) { toast('退出失败：' + e.message, 'err'); }
    };
  }

  /* ================= 对外暴露 ================= */
  window.QJ = {
    api, qs, state, toast, setView, money, yuan, esc, toDate, toDateTime, relative,
    refreshAll, loadOverview, openBill, closeDrawer, showGate, monthKey,
    legend: renderCatLegend, drillCategory, drillMonth, drillDay, bindNavTips,
    renderTrend,
  };

  document.addEventListener('DOMContentLoaded', boot);
  if (document.readyState !== 'loading') boot();
})();
