/* AI 助手页：多会话并行 + 后台流式 + 工具调用可视化 + 知识库
 *
 * 会话模型（关键设计）
 * - 每个会话有独立的 DOM 容器（.chat-stream）与独立的流式请求，
 *   切走页面或切到别的会话都不会中断、也不会串台：
 *   容器只是从 #aiMessages 上摘下（仍留在内存里继续写 DOM），回来再接上。
 * - 侧栏 AI 图标用一个小圆点表达状态：生成中脉冲、完成未读常亮、读过消失。
 */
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
    usage: null,
    knowledge: null,
    stick: true,          // 当前会话是否跟随底部
    sessions: new Map(),  // key -> session
    activeKey: null,
    draftSeq: 0,
    maxIdle: 8,           // 内存里最多保留几个空闲会话
  };

  const QUICK = [
    '这个月钱都花哪儿了？给我前三类',
    '最近三个月支出趋势怎么样，哪个月最费钱',
    '帮我找出这个月的异常支出',
    '预算还剩多少，哪里快超了',
    '最近三个月哪类支出增长最快？',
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

  /* ---------- 滚动跟随 ---------- */
  const FOLLOW_PAD = 72;

  function nearBottom(box, pad) {
    if (!box) return true;
    return box.scrollHeight - box.scrollTop - box.clientHeight <= (pad == null ? FOLLOW_PAD : pad);
  }

  function updateJump() {
    const btn = $('#btnAiJump');
    const box = $('#aiMessages');
    if (!btn || !box) return;
    const st = active();
    const show = !nearBottom(box);
    btn.hidden = !show;
    btn.classList.toggle('has-new', show && !!(st && st.running));
    const label = $('span', btn);
    if (label) label.textContent = (st && st.running && show) ? '有新内容 · 回到底部' : '回到底部';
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
    const box = $('#aiMessages');
    if (!box || !S.stick) return;
    box.scrollTop = box.scrollHeight;
  }

  function bindScroll() {
    const box = $('#aiMessages');
    if (!box || box.dataset.followBound) return;
    box.dataset.followBound = '1';
    box.addEventListener('scroll', () => {
      S.stick = nearBottom(box);
      updateJump();
    }, { passive: true });
  }

  /* ---------- 会话（每个会话一个常驻 DOM 容器） ---------- */
  function active() {
    return S.activeKey ? S.sessions.get(S.activeKey) : null;
  }

  function makeSession(key, cid) {
    const el = document.createElement('div');
    el.className = 'chat-stream';
    el.dataset.key = key;
    const st = {
      key,
      cid: cid || null,
      history: [],
      el,
      running: false,
      controller: null,
      unread: false,
      loaded: false,
      createdAt: Date.now(),
    };
    renderWelcome(st);
    S.sessions.set(key, st);
    return st;
  }

  function renderWelcome(st) {
    st.el.innerHTML = `
      <div class="ai-welcome">
        <div class="ai-orb"></div>
        <h3>把钱花在哪儿，我帮你看清楚</h3>
        <p>我读过你的账单库，可以直接回答收支、分类、趋势与预算。</p>
        <div class="ai-suggest"></div>
      </div>`;
    const box = $('.ai-suggest', st.el);
    box.innerHTML = QUICK.slice(0, 3).map((q) => `<button class="suggest-chip">${esc(q)}</button>`).join('');
    $$('.suggest-chip', box).forEach((b) => b.addEventListener('click', () => {
      setActive(st.key);
      $('#aiInput').value = b.textContent;
      send();
    }));
  }

  function detachActive() {
    const box = $('#aiMessages');
    const st = active();
    if (st && st.el.parentNode === box) box.removeChild(st.el);
  }

  function setActive(key, opts) {
    const o = opts || {};
    if (S.activeKey === key && !o.force) return active();
    let st = S.sessions.get(key);
    if (!st) {
      st = makeSession(key, null);
    }
    detachActive();
    S.activeKey = key;
    $('#aiMessages').appendChild(st.el);
    st.unread = false;
    S.stick = true;
    requestAnimationFrame(() => scrollBottom(true));
    syncComposer();
    updateBadge();
    loadHistory();
    pruneSessions();
    return st;
  }

  /* 输入区状态跟着当前会话走：别的会话在生成也能发新消息 */
  function syncComposer() {
    const st = active();
    const running = !!(st && st.running);
    $('#btnAiSend').disabled = running;
    $('#btnAiStop').hidden = !running;
    $('#aiHint').textContent = running ? '这个会话正在生成…（可以切到别的会话继续问）' : 'Enter 发送 · Shift+Enter 换行';
  }

  /* 侧栏小圆点：生成中脉冲 / 完成未读常亮 / 读过隐藏 */
  function updateBadge() {
    const dot = $('#aiNavDot');
    const nav = $('.nav-item[data-view="ai"]');
    let running = 0;
    let unread = 0;
    S.sessions.forEach((st) => {
      if (st.running) running++;
      if (st.unread && !st.running) unread++;
    });
    if (dot) {
      dot.hidden = running === 0 && unread === 0;
      dot.classList.toggle('is-run', running > 0);
      dot.classList.toggle('is-done', running === 0 && unread > 0);
      dot.title = running > 0 ? `${running} 个会话正在生成` : (unread > 0 ? `${unread} 个会话已回复` : '');
    }
    if (nav) nav.classList.toggle('is-running', running > 0);
    // 页面标题也带个提示，切到别的标签页也能看见
    const base = '钱迹账单台';
    document.title = running > 0 ? `● ${base}` : (unread > 0 ? `• ${base}` : base);
  }

  function pruneSessions() {
    if (S.sessions.size <= S.maxIdle) return;
    const idle = Array.from(S.sessions.values())
      .filter((st) => !st.running && st.key !== S.activeKey)
      .sort((a, b) => a.createdAt - b.createdAt);
    while (S.sessions.size > S.maxIdle && idle.length) {
      const st = idle.shift();
      if (st.el.parentNode) st.el.parentNode.removeChild(st.el);
      S.sessions.delete(st.key);
    }
  }

  /* ---------- 历史列表 ---------- */
  async function loadHistory() {
    const host = $('#aiHistoryList');
    if (!host) return;
    const { api } = Q();
    try {
      const r = await api('/api/v1/ai/conversations?limit=6');
      const items = r.items || [];
      if (window.QJ && QJ.state) QJ.state.aiConversations = items.length;
      const cur = active();
      if (!items.length) {
        host.innerHTML = '<p class="muted">还没有对话，问一句就开始了</p>';
        return;
      }
      host.innerHTML = items.map((c) => {
        const loc = Array.from(S.sessions.values()).find((s) => s.cid === c.conversation_id);
        const badge = loc && loc.running ? '<em class="h-run" title="正在生成"></em>' : (loc && loc.unread ? '<em class="h-new" title="有新回复"></em>' : '');
        return `
        <button class="history-item${cur && cur.cid === c.conversation_id ? ' on' : ''}" data-id="${esc(c.conversation_id)}" type="button">
          <span class="h-title">${esc(c.title || '未命名对话')}${badge}</span>
          <span class="h-meta">${Q().relative(c.updated_at)} · ${c.messages || 0} 条</span>
        </button>`;
      }).join('');
      $$('.history-item', host).forEach((el) => {
        el.addEventListener('click', () => loadConversation(el.dataset.id));
      });
    } catch (e) {
      host.innerHTML = `<p class="muted">历史读取失败：${esc(e.message)}</p>`;
    }
  }

  function fmtTokens(n) {
    if (n >= 1e9) return (n / 1e9).toFixed(2) + 'B';
    if (n >= 1e6) return (n / 1e6).toFixed(2) + 'M';
    if (n >= 1e3) return (n / 1e3).toFixed(1) + 'k';
    return String(n);
  }

  function updateCard() {
    const modelEl = $('#aiCardModel');
    if (modelEl && S.model) modelEl.textContent = modelLabel(S.model);
    const knowEl = $('#aiCardKnowledge');
    if (knowEl && S.knowledge && S.knowledge.available) knowEl.textContent = `${S.knowledge.bill_count || 0} 条`;
  }

  /* ---------- 知识库 ---------- */
  async function loadKnowledge(refresh) {
    const { api } = Q();
    try {
      const k = await api('/api/v1/ai/knowledge' + (refresh ? '?refresh=true' : ''));
      S.knowledge = k;
      if (window.QJ && QJ.state) QJ.state.knowledge = k;
      const host = $('#aiKnow');
      if (!k.available) {
        host.innerHTML = `<p class="muted">${esc(k.error || '本地还没有账单缓存')}</p>`;
        return;
      }
      $('#aiKnowAt').textContent = `${k.bill_count} 条 · ${k.generated_at ? k.generated_at.slice(11, 16) : ''}`;
      updateCard();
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

  /* ---------- 新建 / 切换会话 ---------- */
  function newConversation() {
    const st = makeSession(`draft:${++S.draftSeq}`, null);
    setActive(st.key, { force: true });
    $('#sessionDrawer').hidden = true;
    $('#aiInput').focus();
  }

  async function loadConversation(id) {
    const { api } = Q();
    // 已经在内存里（可能在后台生成）：直接切过去，不重新拉取
    const exist = Array.from(S.sessions.values()).find((s) => s.cid === id);
    if (exist) {
      setActive(exist.key, { force: true });
      $('#sessionDrawer').hidden = true;
      return;
    }
    try {
      const r = await api('/api/v1/ai/conversations/' + encodeURIComponent(id));
      const st = makeSession('conv:' + id, id);
      st.el.innerHTML = '';
      (r.items || []).forEach((m) => {
        if (m.role === 'user') {
          appendUser(st, m.content);
          st.history.push({ role: 'user', content: m.content });
        } else if (m.role === 'assistant') {
          appendAssistant(st, m.content);
          st.history.push({ role: 'assistant', content: m.content });
        }
      });
      st.loaded = true;
      setActive(st.key, { force: true });
      $('#sessionDrawer').hidden = true;
      requestAnimationFrame(() => scrollBottom(true));
    } catch (e) {
      Q().toast('会话读取失败：' + e.message, 'err');
    }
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

  /* ---------- 气泡（都写进目标会话的容器，与当前可见与否无关） ---------- */
  function appendUser(st, text) {
    const el = document.createElement('div');
    el.className = 'msg user';
    el.innerHTML = `<div class="bubble">${esc(text)}</div>`;
    st.el.appendChild(el);
    if (st.key === S.activeKey) { follow(); updateJump(); }
  }

  function appendAssistant(st, text) {
    const el = document.createElement('div');
    el.className = 'msg assistant';
    el.innerHTML = `<div class="avatar">AI</div><div class="bubble"><div class="md">${md(text || '')}</div></div>`;
    st.el.appendChild(el);
    if (st.key === S.activeKey) { follow(); updateJump(); }
    return el;
  }

  function appendPending(st) {
    const el = document.createElement('div');
    el.className = 'msg assistant pending';
    el.innerHTML = `<div class="avatar">AI</div><div class="bubble">
      <details class="reasoning" hidden><summary><span class="rlabel">思考过程</span><i>展开</i></summary><div class="rtext"></div></details>
      <div class="tool-strip"></div>
      <div class="md"><span class="typing"><i></i><i></i><i></i></span></div>
      <div class="usage-line" hidden></div>
    </div>`;
    st.el.appendChild(el);
    if (st.key === S.activeKey) { follow(); updateJump(); }
    return el;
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

  function appendToolRow(st, bubble, name, args) {
    const strip = $('.tool-strip', bubble);
    const row = document.createElement('div');
    row.className = 'tool-row';
    row.innerHTML = `<span class="tool-dot"></span><b>${esc(TOOL_LABEL[name] || name)}</b><i>${esc(summarizeArgs(args))}</i><span class="tool-state">执行中…</span>`;
    strip.appendChild(row);
    strip.hidden = false;
    if (st.key === S.activeKey) { follow(); updateJump(); }
    return row;
  }

  /* ---------- 发送（按会话独立，可并行） ---------- */
  async function send() {
    const st = active();
    if (!st || st.running) return;
    const { toast } = Q();
    const input = $('#aiInput');
    const text = input.value.trim();
    if (!text) return;
    input.value = '';
    input.style.height = 'auto';
    const welcome = $('.ai-welcome', st.el);
    if (welcome) welcome.remove();

    st.running = true;
    st.unread = false;
    S.stick = true;
    syncComposer();
    updateBadge();
    updateJump();

    appendUser(st, text);
    const bubble = appendPending(st);
    const mdBox = $('.md', bubble);
    const reasoningBox = $('.reasoning', bubble);
    const rtext = $('.rtext', bubble);
    const usageLine = $('.usage-line', bubble);
    mdBox.innerHTML = '<span class="typing"><i></i><i></i><i></i></span>';

    const messages = st.history.slice(-12).concat([{ role: 'user', content: text }]);
    const controller = new AbortController();
    st.controller = controller;
    let acc = '';
    let reasoning = '';
    let paintTimer = null;
    const paint = () => {
      mdBox.innerHTML = md(acc);
      if (st.key === S.activeKey) { follow(); updateJump(); }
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
        body: JSON.stringify({ messages, model: S.model, conversation_id: st.cid }),
        signal: controller.signal,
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
          let data = '';
          chunk.split('\n').forEach((line) => {
            if (line.startsWith('data:')) data += line.slice(5).trim();
          });
          if (!data) return;
          let payload = null;
          try { payload = JSON.parse(data); } catch (e) { return; }
          handleEvent(payload, { st, bubble, mdBox, reasoningBox, rtext, usageLine });
          if (payload.type === 'start' && payload.conversation_id) {
            // 首次对话拿到正式 id：会话键从 draft 迁移到 conv，避免重复建会话
            if (st.cid !== payload.conversation_id) {
              st.cid = payload.conversation_id;
              const oldKey = st.key;
              st.key = 'conv:' + payload.conversation_id;
              S.sessions.delete(oldKey);
              S.sessions.set(st.key, st);
              if (S.activeKey === oldKey) S.activeKey = st.key;
              st.el.dataset.key = st.key;
            }
          }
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
        st.history.push({ role: 'user', content: text });
        st.history.push({ role: 'assistant', content: acc });
        st.loaded = true;
      } else if (!mdBox.textContent.trim()) {
        mdBox.innerHTML = '<span class="muted">（没有返回内容，换个问法试试）</span>';
      }
    } catch (e) {
      if (paintTimer) { clearTimeout(paintTimer); paintTimer = null; }
      if (e.name === 'AbortError') {
        mdBox.innerHTML = md(acc || '（已停止）');
        if (acc) {
          st.history.push({ role: 'user', content: text });
          st.history.push({ role: 'assistant', content: acc });
        }
      } else {
        mdBox.innerHTML = `<span class="err-text">出错了：${esc(e.message)}</span>`;
        toast('AI 调用失败：' + e.message, 'err');
      }
    } finally {
      if (paintTimer) { clearTimeout(paintTimer); paintTimer = null; }
      st.running = false;
      st.controller = null;
      bubble.classList.remove('pending');
      // 不在当前视图 / 不在这个会话 → 记成未读，侧栏图标亮起
      const viewing = document.body.dataset.view === 'ai' && S.activeKey === st.key;
      if (!viewing) st.unread = true;
      if (S.activeKey === st.key) {
        S.stick = true;
        scrollBottom(true);
        syncComposer();
      }
      updateBadge();
      loadHistory();
      if (!viewing && st.unread) {
        // 快速提示：不打断当前操作，只在角落弹一下
        toast('AI 回复已完成，点左侧 AI 助手查看', 'ok');
      }
    }
  }

  function handleEvent(ev, refs) {
    const { st, bubble, mdBox, reasoningBox, rtext, usageLine } = refs;
    if (ev.type === 'start') {
      if (st.key === S.activeKey) $('#aiStatus').textContent = `已连接 · ${modelLabel(ev.model)}`;
    } else if (ev.type === 'delta') {
      // 由 send() 里 80ms 合并重绘
    } else if (ev.type === 'reasoning') {
      reasoningBox.hidden = false;
      rtext.textContent = (rtext.textContent + ev.text).slice(-1200);
    } else if (ev.type === 'tool_call') {
      appendToolRow(st, bubble, ev.name, ev.arguments);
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
      if (st.key === S.activeKey) Q().toast(ev.message || 'AI 调用失败', 'err');
    }
  }

  /* ---------- 模型 ---------- */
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
      updateCard();
      Q().api('/api/v1/ai/model', { method: 'POST', body: JSON.stringify({ model: S.model }) }).catch(() => {});
    });
    $('#btnAiNew').onclick = newConversation;
    const allBtn = $('#btnHistoryAll');
    if (allBtn) allBtn.onclick = toggleSessions;
    $('#btnSessionClose').onclick = () => { $('#sessionDrawer').hidden = true; };
    $('#sessionDrawer').addEventListener('click', (e) => {
      if (e.target.id === 'sessionDrawer') $('#sessionDrawer').hidden = true;
    });
    $('#btnAiStop').onclick = () => {
      const st = active();
      if (st && st.controller) st.controller.abort();
    };
    $('#btnKnowRefresh').onclick = () => loadKnowledge(true);
    const jump = $('#btnAiJump');
    if (jump) jump.onclick = () => {
      S.stick = true;
      const box = $('#aiMessages');
      if (box) box.scrollTo({ top: box.scrollHeight, behavior: 'smooth' });
      updateJump();
    };
    // 离开 AI 页时不清会话：继续在后台跑，回来后原样呈现
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && document.body.dataset.view === 'ai') {
        const st = active();
        if (st) st.unread = false;
        updateBadge();
      }
    });
  }

  /* ---------- 初始化 ---------- */
  async function init() {
    if (S.ready) return;
    S.ready = true;
    const { api } = Q();
    renderQuickAsks();
    bind();
    bindScroll();
    updateJump();
    // 先建一个空白会话，保证输入区可用
    const first = makeSession(`draft:${++S.draftSeq}`, null);
    setActive(first.key, { force: true });
    try {
      const cfg = await api('/api/v1/ai/config');
      S.models = cfg.models || [];
      const known = (id) => !!id && S.models.some((m) => m.id === id);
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
    loadHistory();
    loadKnowledge();
    loadUsageCard();
  }

  /* 概览页的 AI 入口卡：余额撤掉后这里只补模型与知识库，用量仅供内部刷新 */
  async function loadUsageCard() {
    try {
      const u = await Q().api('/api/v1/ai/usage');
      S.usage = u;
    } catch (e) { /* 静默 */ }
  }

  /* ---------- 暴露 ---------- */
  window.AI = {
    init,
    open: function () {
      init();
      const st = active();
      if (st) { st.unread = false; }
      updateBadge();
      setTimeout(() => $('#aiInput').focus(), 120);
    },
    updateCard,
    reload: () => { loadHistory(); loadKnowledge(true); },
    /* 供测试与调试：会话快照 */
    sessions: () => Array.from(S.sessions.values()).map((s) => ({
      key: s.key, cid: s.cid, running: s.running, unread: s.unread,
      bubbles: s.el.querySelectorAll('.msg').length,
    })),
  };

  document.addEventListener('DOMContentLoaded', () => {
    if (window.QJ) init();
  });
})();
