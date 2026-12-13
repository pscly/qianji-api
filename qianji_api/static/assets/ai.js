/* AI 助手页：流式对话 + 工具调用可视化 + 中转站用量 + 知识库 */
(function () {
  'use strict';
  const Q = () => window.QJ;
  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));

  const S = {
    ready: false,
    models: [],
    model: localStorage.getItem('qj-ai-model') || '',
    conversationId: null,
    history: [],
    busy: false,
    controller: null,
    usage: null,
    knowledge: null,
    stick: true,     // 是否跟随到底部：用户往上翻就关掉
    paintTimer: null,
  };

  const QUICK = [
    '这个月钱都花哪儿了？给我前三类',
    '最近三个月支出趋势怎么样，哪个月最费钱',
    '帮我找出这个月的异常支出',
    '预算还剩多少，哪里快超了',
    '我这周和中转站花了多少钱？',
    '月底了，给我三条能立刻执行的省钱建议',
  ];

  /* ---------- 轻量 markdown ---------- */
  function mdTable(block) {
    const rows = block.trim().split('\n').filter((l) => l.trim().startsWith('|'));
    if (rows.length < 2) return null;
    const cells = (line) => line.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
    const head = cells(rows[0]);
    const body = rows.slice(1).filter((r) => !/^[\s|:-]+$/.test(r)).map(cells);
    return `<table class="md-table"><thead><tr>${head.map((h) => `<th>${h}</th>`).join('')}</tr></thead><tbody>${
      body.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
  }

  function md(text) {
    let src = String(text || '');
    const tables = [];
    src = src.replace(/(^|\n)((?:\|[^\n]*\|\s*(?:\n|$))+)/g, (m, pre, block) => {
      const t = mdTable(block);
      if (!t) return m;
      tables.push(t);
      return pre + `@@TABLE${tables.length - 1}@@`;
    });
    let html = esc(src);
    html = html.replace(/```([\s\S]*?)```/g, (_, code) => `<pre class="code">${code.trim()}</pre>`);
    html = html.replace(/`([^`\n]+)`/g, '<code>$1</code>');
    html = html.replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>');
    html = html.replace(/^###\s+(.+)$/gm, '<h4>$1</h4>');
    html = html.replace(/^##\s+(.+)$/gm, '<h3>$1</h3>');
    html = html.replace(/^\s*[-*]\s+(.+)$/gm, '<li>$1</li>');
    html = html.replace(/(<li>[\s\S]*?<\/li>)(?!\s*<li>)/g, '<ul>$1</ul>');
    html = html.replace(/\n{2,}/g, '</p><p>');
    html = html.replace(/@@TABLE(\d+)@@/g, (_, i) => tables[Number(i)] || '');
    return `<p>${html}</p>`.replace(/<p>\s*<\/p>/g, '');
  }

  /* ---------- 滚动跟随：只在用户本来就贴着底部时才自动滚 ---------- */
  const FOLLOW_PAD = 72; // 距底部多少像素内算「贴着底部」

  function nearBottom(box, pad) {
    if (!box) return true;
    return box.scrollHeight - box.scrollTop - box.clientHeight <= (pad == null ? FOLLOW_PAD : pad);
  }

  function updateJump() {
    const btn = $('#btnAiJump');
    const box = $('#aiMessages');
    if (!btn || !box) return;
    const show = !nearBottom(box);
    btn.hidden = !show;
    btn.classList.toggle('has-new', show && S.busy);
    const label = $('span', btn);
    if (label) label.textContent = S.busy && show ? '有新内容 · 回到底部' : '回到底部';
  }

  function scrollBottom(force) {
    const box = $('#aiMessages');
    if (!box) return;
    if (force) S.stick = true;
    if (!S.stick) return;
    box.scrollTop = box.scrollHeight;
    updateJump();
  }

  function follow() {
    // 只在贴底时跟随；绝不在用户上翻时抢滚动
    const box = $('#aiMessages');
    if (!box) return;
    if (!S.stick) return;
    box.scrollTop = box.scrollHeight;
  }

  function bindScroll() {
    const box = $('#aiMessages');
    if (!box || box.dataset.followBound) return;
    box.dataset.followBound = '1';
    box.addEventListener('scroll', () => {
      const atBottom = nearBottom(box);
      // 只有用户主动滚离底部才关闭跟随；滚回底部自动恢复
      S.stick = atBottom;
      updateJump();
    }, { passive: true });
  }

  /* ---------- 初始化 ---------- */
  async function init() {
    if (S.ready) return;
    S.ready = true;
    const { api, toast } = Q();
    renderQuickAsks();
    bind();
    bindScroll();
    updateJump();
    const jump = $('#btnAiJump');
    if (jump) jump.onclick = () => {
      S.stick = true;
      const box = $('#aiMessages');
      if (box) box.scrollTo({ top: box.scrollHeight, behavior: 'smooth' });
      updateJump();
    };
    try {
      const cfg = await api('/api/v1/ai/config');
      S.models = cfg.models || [];
      const known = (id) => !!id && S.models.some((m) => m.id === id);
      // 优先级：服务端记住的（跨设备）→ 本机上次选的 → 服务端默认 → 列表第一个
      const saved = S.model;
      S.model = [cfg.last_model, saved, cfg.default_model, (S.models[0] || {}).id]
        .find((id) => known(id)) || cfg.default_model || '';
      const sel = $('#aiModel');
      sel.innerHTML = S.models.map((m) =>
        `<option value="${esc(m.id)}" title="${esc(m.note || '')}" ${m.id === S.model ? 'selected' : ''}>${esc(m.label || m.id)}</option>`).join('');
      $('#aiStatus').textContent = cfg.enabled
        ? `已连接 ${cfg.host} · ${modelLabel(S.model)}`
        : '未配置 AI 密钥，先在服务端设置 QIANJI_AI_API_KEY';
      $('#aiStatus').classList.toggle('warn', !cfg.enabled);
      if (!cfg.enabled) $('#aiHint').textContent = 'AI 未启用：服务端缺少 QIANJI_AI_API_KEY';
    } catch (e) {
      $('#aiStatus').textContent = 'AI 配置读取失败：' + e.message;
    }
    loadUsage();
    loadKnowledge();
  }

  function modelLabel(id) {
    const m = S.models.find((x) => x.id === id);
    return m ? (m.label || m.id) : id;
  }

  function renderQuickAsks() {
    $('#aiQuickAsks').innerHTML = QUICK.map((q) => `<button class="ask-chip">${esc(q)}</button>`).join('');
    $$('#aiQuickAsks .ask-chip').forEach((b) => b.addEventListener('click', () => {
      $('#aiInput').value = b.textContent;
      send();
    }));
    $('#aiSuggest').innerHTML = QUICK.slice(0, 3).map((q) => `<button class="suggest-chip">${esc(q)}</button>`).join('');
    $$('#aiSuggest .suggest-chip').forEach((b) => b.addEventListener('click', () => {
      $('#aiInput').value = b.textContent;
      send();
    }));
  }

  function bind() {
    const form = $('#aiForm');
    form.addEventListener('submit', (e) => { e.preventDefault(); send(); });
    const input = $('#aiInput');
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
    });
    input.addEventListener('input', () => {
      input.style.height = 'auto';
      input.style.height = Math.min(160, input.scrollHeight) + 'px';
    });
    $('#aiModel').addEventListener('change', (e) => {
      S.model = e.target.value;
      localStorage.setItem('qj-ai-model', S.model);
      $('#aiStatus').textContent = `已连接 · ${modelLabel(S.model)}`;
      // 同步到服务端：换浏览器/设备打开也还是这个模型
      Q().api('/api/v1/ai/model', { method: 'POST', body: JSON.stringify({ model: S.model }) })
        .catch(() => {});
    });
    $('#btnAiNew').onclick = newConversation;
    $('#btnAiHistory').onclick = toggleSessions;
    $('#btnSessionClose').onclick = () => { $('#sessionDrawer').hidden = true; };
    $('#sessionDrawer').addEventListener('click', (e) => {
      if (e.target.id === 'sessionDrawer') $('#sessionDrawer').hidden = true;
    });
    $('#btnAiStop').onclick = () => {
      if (S.controller) S.controller.abort();
    };
    $('#btnUsageRefresh').onclick = () => loadUsage(true);
    $('#btnKnowRefresh').onclick = () => loadKnowledge(true);
  }

  /* ---------- 用量 ---------- */
  async function loadUsage(refresh) {
    const { api } = Q();
    try {
      const u = await api('/api/v1/ai/usage' + (refresh ? '?refresh=true' : ''));
      S.usage = u;
      if (!u.ok) {
        $('#aiBalance').textContent = '—';
        $('#aiBalanceUnit').textContent = u.error ? '' : '';
        $('#aiUsageAt').textContent = u.error || '读取失败';
        return;
      }
      const unit = u.unit === 'CNY' ? '元' : (u.unit || '');
      $('#aiBalance').textContent = Number(u.balance || 0).toLocaleString('zh-CN', { maximumFractionDigits: 2 });
      $('#aiBalanceUnit').textContent = (unit ? unit + ' · ' : '') + '上游口径';
      $('#aiUsageAt').textContent = `${u.plan || '钱包'} · ${u.fetched_at ? u.fetched_at.slice(11, 16) : ''} 更新`;
      const td = u.today || {};
      $('#aiToday').textContent = '$' + Number(td.actual_cost || td.cost || 0).toFixed(4);
      const tt = u.total || {};
      $('#aiTotal').textContent = '$' + Number(tt.actual_cost || tt.cost || 0).toFixed(2);
      const local = u.local || {};
      $('#aiLocal').textContent = `${local.calls || 0} 次 · ${fmtTokens(local.total_tokens || 0)} tokens`;
      const daily = (u.daily || []).map((d) => Number(d.actual_cost || d.cost || 0));
      if (daily.length > 1) window.Charts.spark($('#aiUsageSpark'), daily, { height: 56, unit: '$', labels: (u.daily || []).map((d) => String(d.date || '').slice(5)) });
      updateCard();
    } catch (e) {
      $('#aiUsageAt').textContent = '读取失败：' + e.message;
    }
  }

  function fmtTokens(n) {
    if (n >= 1e9) return (n / 1e9).toFixed(2) + 'B';
    if (n >= 1e6) return (n / 1e6).toFixed(2) + 'M';
    if (n >= 1e3) return (n / 1e3).toFixed(1) + 'k';
    return String(n);
  }

  function updateCard() {
    const u = S.usage;
    if (!u || !u.ok) return;
    const unit = u.unit === 'CNY' ? '元' : '';
    $('#aiCardBalance').textContent = Number(u.balance || 0).toLocaleString('zh-CN', { maximumFractionDigits: 2 }) + ' ' + unit;
    const td = u.today || {};
    $('#aiCardToday').textContent = '$' + Number(td.actual_cost || td.cost || 0).toFixed(3);
  }

  /* ---------- 知识库 ---------- */
  async function loadKnowledge(refresh) {
    const { api } = Q();
    try {
      const k = await api('/api/v1/ai/knowledge' + (refresh ? '?refresh=true' : ''));
      S.knowledge = k;
      const host = $('#aiKnow');
      if (!k.available) {
        host.innerHTML = `<p class="muted">${esc(k.error || '本地还没有账单缓存')}</p>`;
        return;
      }
      $('#aiKnowAt').textContent = `${k.bill_count} 条 · ${k.generated_at ? k.generated_at.slice(11, 16) : ''}`;
      const months = (k.months || []).slice(-2).reverse();
      host.innerHTML = `
        <div class="know-stats">
          <div><span>累计支出</span><b>${Q().yuan(k.all_time_expense)}</b></div>
          <div><span>月均支出</span><b>${Q().yuan(k.avg_month_expense)}</b></div>
        </div>
        <ul class="know-months">
          ${months.map((m) => `<li><span>${m.month}</span><b class="exp">${Q().yuan(m.expense)}</b><i class="inc">${Q().yuan(m.income)}</i></li>`).join('')}
        </ul>
        <div class="know-tags">
          ${(k.top_categories || []).slice(0, 4).map((c) => `<span>${esc(c.category)} <b>${Q().yuan(c.expense)}</b></span>`).join('')}
        </div>`;
    } catch (e) {
      $('#aiKnow').innerHTML = `<p class="muted">知识库读取失败：${esc(e.message)}</p>`;
    }
  }

  /* ---------- 会话 ---------- */
  function newConversation() {
    S.conversationId = null;
    S.history = [];
    $('#aiMessages').innerHTML = '';
    renderWelcome();
    $('#aiInput').focus();
  }

  function renderWelcome() {
    const box = $('#aiMessages');
    box.innerHTML = `
      <div class="ai-welcome" id="aiWelcome">
        <div class="ai-orb"></div>
        <h3>把钱花在哪儿，我帮你看清楚</h3>
        <p>我读过你的账单库，可以直接回答收支、分类、趋势、预算与中转站花费。</p>
        <div class="ai-suggest" id="aiSuggest"></div>
      </div>`;
    $('#aiSuggest').innerHTML = QUICK.slice(0, 3).map((q) => `<button class="suggest-chip">${esc(q)}</button>`).join('');
    $$('#aiSuggest .suggest-chip').forEach((b) => b.addEventListener('click', () => {
      $('#aiInput').value = b.textContent;
      send();
    }));
  }

  async function toggleSessions() {
    const panel = $('#sessionDrawer');
    panel.hidden = !panel.hidden;
    if (panel.hidden) return;
    const { api } = Q();
    const list = $('#sessionList');
    list.innerHTML = '<div class="skeleton"></div>';
    try {
      const r = await api('/api/v1/ai/conversations');
      const items = r.items || [];
      if (!items.length) {
        list.innerHTML = '<p class="muted">还没有历史对话</p>';
        return;
      }
      list.innerHTML = items.map((c) => `
        <div class="session-item" data-id="${esc(c.conversation_id)}">
          <div class="session-text">
            <b>${esc(c.title || '未命名')}</b>
            <i>${Q().relative(c.updated_at)} · ${c.messages} 条</i>
          </div>
          <button class="icon-btn sm" data-del="${esc(c.conversation_id)}" title="删除">×</button>
        </div>`).join('');
      $$('.session-item', list).forEach((el) => {
        el.addEventListener('click', (e) => {
          if (e.target.closest('[data-del]')) return;
          loadConversation(el.dataset.id);
        });
      });
      $$('[data-del]', list).forEach((b) => b.addEventListener('click', async (e) => {
        e.stopPropagation();
        try {
          await api('/api/v1/ai/conversations/' + encodeURIComponent(b.dataset.del), { method: 'DELETE' });
          toggleSessions(); toggleSessions();
        } catch (err) { Q().toast('删除失败：' + err.message, 'err'); }
      }));
    } catch (e) {
      list.innerHTML = `<p class="muted">读取失败：${esc(e.message)}</p>`;
    }
  }

  async function loadConversation(id) {
    const { api } = Q();
    try {
      const r = await api('/api/v1/ai/conversations/' + encodeURIComponent(id));
      S.conversationId = id;
      S.history = [];
      $('#aiMessages').innerHTML = '';
      (r.items || []).forEach((m) => {
        if (m.role === 'user') {
          addUser(m.content);
          S.history.push({ role: 'user', content: m.content });
        } else if (m.role === 'assistant') {
          addAssistant(m.content);
          S.history.push({ role: 'assistant', content: m.content });
        }
      });
      $('#sessionDrawer').hidden = true;
      S.stick = true;
      scrollBottom(true);
    } catch (e) {
      Q().toast('会话读取失败：' + e.message, 'err');
    }
  }

  /* ---------- 渲染气泡 ---------- */
  function addUser(text) {
    const box = $('#aiMessages');
    const el = document.createElement('div');
    el.className = 'msg user';
    el.innerHTML = `<div class="bubble">${esc(text)}</div>`;
    box.appendChild(el);
    follow();
    updateJump();
  }

  function addAssistant(text) {
    const box = $('#aiMessages');
    const el = document.createElement('div');
    el.className = 'msg assistant';
    el.innerHTML = `<div class="avatar">AI</div><div class="bubble"><div class="md">${md(text || '')}</div></div>`;
    box.appendChild(el);
    follow();
    updateJump();
    return el;
  }

  function addPending() {
    const box = $('#aiMessages');
    const el = document.createElement('div');
    el.className = 'msg assistant pending';
    el.innerHTML = `<div class="avatar">AI</div><div class="bubble">
      <details class="reasoning" hidden><summary><span class="rlabel">思考过程</span><i>展开</i></summary><div class="rtext"></div></details>
      <div class="tool-strip"></div>
      <div class="md"><span class="typing"><i></i><i></i><i></i></span></div>
      <div class="usage-line" hidden></div>
    </div>`;
    box.appendChild(el);
    follow();
    updateJump();
    return el;
  }

  function toolRow(bubble, name, args) {
    const strip = $('.tool-strip', bubble);
    const row = document.createElement('div');
    row.className = 'tool-row';
    const label = TOOL_LABEL[name] || name;
    row.innerHTML = `<span class="tool-dot"></span><b>${esc(label)}</b><i>${esc(summarizeArgs(args))}</i><span class="tool-state">执行中…</span>`;
    strip.appendChild(row);
    strip.hidden = false;
    follow();
    updateJump();
    return row;
  }

  const TOOL_LABEL = {
    overview: '查总览',
    query_bills: '查账单明细',
    stats_by_category: '分类聚合',
    stats_trend: '月度趋势',
    stats_daily: '按天聚合',
    insights: '记账洞察',
    budget: '预算执行',
    balance: '资产负债表',
    list_books: '账本列表',
    upstream_usage: '中转站用量',
    knowledge: '读取知识库',
  };

  function summarizeArgs(args) {
    if (!args || !Object.keys(args).length) return '';
    const parts = [];
    ['since', 'until', 'keyword', 'category', 'type', 'months', 'month', 'limit', 'year'].forEach((k) => {
      if (args[k] !== undefined && args[k] !== null && args[k] !== '') parts.push(`${k}=${args[k]}`);
    });
    return parts.join(' · ');
  }

  /* ---------- 发送 ---------- */
  async function send() {
    if (S.busy) return;
    const { api, toast } = Q();
    const input = $('#aiInput');
    const text = input.value.trim();
    if (!text) return;
    input.value = '';
    input.style.height = 'auto';
    S.busy = true;
    S.stick = true;
    $('#btnAiSend').disabled = true;
    $('#btnAiStop').hidden = false;
    $('#aiHint').textContent = '正在生成…';
    const welcome = $('#aiWelcome');
    if (welcome) welcome.remove();
    addUser(text);
    const bubble = addPending();
    const mdBox = $('.md', bubble);
    const reasoningBox = $('.reasoning', bubble);
    const rtext = $('.rtext', bubble);
    const usageLine = $('.usage-line', bubble);
    mdBox.innerHTML = '<span class="typing"><i></i><i></i><i></i></span>';

    const messages = S.history.slice(-12).concat([{ role: 'user', content: text }]);
    S.controller = new AbortController();
    let acc = '';
    let reasoning = '';
    let paintTimer = null;
    const paint = () => {
      mdBox.innerHTML = md(acc);
      follow();
      updateJump();
    };
    const schedulePaint = () => {
      if (paintTimer) return;
      paintTimer = setTimeout(() => { paintTimer = null; paint(); }, 80);
    };

    try {
      const res = await fetch('/api/v1/ai/chat', {
        method: 'POST',
        headers: Object.assign({ 'Content-Type': 'application/json', Accept: 'text/event-stream' },
          (function () { const k = localStorage.getItem('qj-key'); return k ? { 'X-API-Key': k } : {}; })()),
        body: JSON.stringify({ messages, model: S.model, conversation_id: S.conversationId }),
        signal: S.controller.signal,
      });
      if (!res.ok) {
        const t = await res.text();
        throw new Error(t || `HTTP ${res.status}`);
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const chunks = buf.split('\n\n');
        buf = chunks.pop();
        chunks.forEach((chunk) => {
          const lines = chunk.split('\n');
          let event = 'message';
          let data = '';
          lines.forEach((line) => {
            if (line.startsWith('event:')) event = line.slice(6).trim();
            if (line.startsWith('data:')) data += line.slice(5).trim();
          });
          if (!data) return;
          let payload = null;
          try { payload = JSON.parse(data); } catch (e) { return; }
          handleEvent(payload, { bubble, mdBox, reasoningBox, rtext, usageLine });
          if (payload.type === 'start' && payload.conversation_id) S.conversationId = payload.conversation_id;
          if (payload.type === 'delta') {
            acc += payload.text || '';
            schedulePaint();
          }
          if (payload.type === 'reasoning') reasoning += payload.text || '';
        });
      }
      if (paintTimer) { clearTimeout(paintTimer); paintTimer = null; }
      if (acc) {
        paint();
        S.history.push({ role: 'user', content: text });
        S.history.push({ role: 'assistant', content: acc });
      } else if (!mdBox.textContent.trim()) {
        mdBox.innerHTML = '<span class="muted">（没有返回内容，换个问法试试）</span>';
      }
    } catch (e) {
      if (e.name === 'AbortError') {
        mdBox.innerHTML = md(acc || '（已停止）');
        if (acc) {
          S.history.push({ role: 'user', content: text });
          S.history.push({ role: 'assistant', content: acc });
        }
      } else {
        mdBox.innerHTML = `<span class="err-text">出错了：${esc(e.message)}</span>`;
        toast('AI 调用失败：' + e.message, 'err');
      }
    } finally {
      if (paintTimer) { clearTimeout(paintTimer); paintTimer = null; }
      S.busy = false;
      S.controller = null;
      $('#btnAiSend').disabled = false;
      $('#btnAiStop').hidden = true;
      $('#aiHint').textContent = 'Enter 发送 · Shift+Enter 换行';
      bubble.classList.remove('pending');
      scrollBottom();
      updateJump();
      loadUsage();
    }
  }

  function handleEvent(ev, refs) {
    const { bubble, mdBox, reasoningBox, rtext, usageLine } = refs;
    if (ev.type === 'start') {
      $('#aiStatus').textContent = `已连接 · ${modelLabel(ev.model)}`;
    } else if (ev.type === 'delta') {
      // 正文由 send() 里 80ms 合并重绘，避免每来一个字就整段 innerHTML 重排
    } else if (ev.type === 'reasoning') {
      reasoningBox.hidden = false;
      rtext.textContent = (rtext.textContent + ev.text).slice(-1200);
    } else if (ev.type === 'tool_call') {
      toolRow(bubble, ev.name, ev.arguments);
    } else if (ev.type === 'tool_result') {
      const rows = $$('.tool-row', bubble);
      const row = rows[rows.length - 1];
      if (row) {
        row.classList.add('done');
        $('.tool-state', row).textContent = ev.summary || '完成';
      }
    } else if (ev.type === 'usage') {
      const u = ev.usage || {};
      usageLine.hidden = false;
      usageLine.textContent = `${modelLabel(ev.model)} · ${fmtTokens(u.total_tokens || 0)} tokens · ${ev.elapsed || 0}s`;
    } else if (ev.type === 'error') {
      mdBox.innerHTML = `<span class="err-text">${esc(ev.message || '调用失败')}</span>`;
      Q().toast(ev.message || 'AI 调用失败', 'err');
    }
  }

  /* ---------- 暴露 ---------- */
  window.AI = {
    init,
    open: function () { init(); setTimeout(() => $('#aiInput').focus(), 120); },
    updateCard,
    reload: () => { loadUsage(true); loadKnowledge(true); },
  };

  document.addEventListener('DOMContentLoaded', () => {
    if (window.QJ) init();
  });
})();
