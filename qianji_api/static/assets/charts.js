/* 轻量 SVG 图表：不引外部库，容器尺寸变化时由调用方重绘。 */
(function () {
  const NS = 'http://www.w3.org/2000/svg';
  const css = (name, fallback) => {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v || fallback;
  };

  function el(tag, attrs, parent) {
    const node = document.createElementNS(NS, tag);
    for (const k in attrs) node.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(node);
    return node;
  }

  function svg(w, h, ariaLabel) {
    const attrs = {
      viewBox: `0 0 ${w} ${h}`,
      width: '100%',
      height: String(h),
      role: 'img',
      class: 'chart-svg',
    };
    if (ariaLabel) attrs['aria-label'] = ariaLabel;
    return el('svg', attrs);
  }

  function money(v) {
    const n = Number(v || 0);
    const a = Math.abs(n);
    if (a >= 100000) return (n / 10000).toFixed(1) + '万';
    if (a >= 10000) return (n / 10000).toFixed(2) + '万';
    if (a >= 1000) return (n / 1000).toFixed(1) + 'k';
    return String(Math.round(n));
  }

  const fullFmt = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const fineFmt = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 4 });
  function fmtFull(v, signed, unit) {
    const raw = Number(v || 0);
    const abs = Math.abs(raw);
    const prefix = unit == null ? '¥' : unit;
    const zero = prefix === '$' ? '$0.0000' : `${prefix}0.00`;
    if (!Number.isFinite(raw) || abs < 0.00005) return zero;
    const num = (abs < 0.01 ? fineFmt : fullFmt).format(abs);
    if (raw < 0) return `-${prefix}${num}`;
    if (signed && raw > 0) return `+${prefix}${num}`;
    return `${prefix}${num}`;
  }

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  /* ================= 统一悬浮提示与交互基础设施 ================= */
  let tipEl = null;
  let globalBound = false;
  let activeSvg = null;
  let activeClear = null;
  let touchTimer = null;
  let lastTipHtml = '';

  /* 趋势图宿主状态、可观测调试信息与全局指针追踪 */
  const trendDebug = {
    lastIndex: -1,
    lastPoint: null,
    renders: 0,
  };
  const trendHosts = new WeakMap();
  const registeredTrendHosts = new Set();
  let lastGlobalPointer = null;

  function round1(v) {
    return Math.round(v * 10) / 10;
  }

  function clearTrendHost(host, clearInside) {
    const st = trendHosts.get(host);
    if (!st) return;
    if (st.touchTimer) {
      clearTimeout(st.touchTimer);
      st.touchTimer = null;
    }
    if (clearInside && st.lastPoint && st.lastPoint.inside) {
      st.lastPoint = { x: st.lastPoint.x, y: st.lastPoint.y, inside: false };
      trendDebug.lastPoint = { x: st.lastPoint.x, y: st.lastPoint.y, inside: false };
    }
    if (st.current && st.current.clearVisual) {
      st.current.clearVisual();
    }
    if (st.tipEl) {
      st.tipEl.classList.remove('is-show');
      st.tipEl.setAttribute('aria-hidden', 'true');
    }
    if (st.readoutEl && st.current) {
      if (st.lastReadoutHtml !== st.current.summaryHtml) {
        st.readoutEl.innerHTML = st.current.summaryHtml;
        st.lastReadoutHtml = st.current.summaryHtml;
      }
      st.readoutEl.classList.remove('is-active');
    }
    if (st.active) {
      st.active = false;
      trendDebug.lastIndex = -1;
    }
  }

  function hideAllTrendTips(clearInside, exceptHost) {
    registeredTrendHosts.forEach((host) => {
      if (!host.isConnected) {
        registeredTrendHosts.delete(host);
        return;
      }
      if (exceptHost && host === exceptHost) return;
      clearTrendHost(host, clearInside);
    });
  }

  function hideGlobalTip() {
    if (touchTimer) {
      clearTimeout(touchTimer);
      touchTimer = null;
    }
    if (activeClear) {
      const fn = activeClear;
      activeClear = null;
      fn();
    }
    activeSvg = null;
    if (tipEl) {
      tipEl.classList.remove('is-show', 'is-pinned');
      tipEl.setAttribute('aria-hidden', 'true');
    }
  }

  function onViewportChange() {
    hideGlobalTip();
    hideAllTrendTips(true);
  }

  function bindGlobalOnce() {
    if (globalBound) return;
    globalBound = true;
    window.addEventListener('blur', () => {
      lastGlobalPointer = null;
      onViewportChange();
    });
    window.addEventListener('resize', onViewportChange, { passive: true });
    window.addEventListener('scroll', onViewportChange, { capture: true, passive: true });
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        lastGlobalPointer = null;
        onViewportChange();
      }
    });
    document.addEventListener('pointermove', (e) => {
      if (e.pointerType && e.pointerType !== 'mouse') return;
      lastGlobalPointer = { clientX: e.clientX, clientY: e.clientY, ts: Date.now() };
    }, { passive: true });
    document.addEventListener('pointerdown', (e) => {
      if (activeSvg && !activeSvg.contains(e.target)) hideGlobalTip();
      registeredTrendHosts.forEach((host) => {
        if (!host.isConnected) {
          registeredTrendHosts.delete(host);
          return;
        }
        if (!host.contains(e.target)) clearTrendHost(host, false);
      });
    }, { passive: true });
  }

  function getTip() {
    if (tipEl && tipEl.isConnected) return tipEl;
    tipEl = document.getElementById('chart-tip');
    if (!tipEl) {
      tipEl = document.createElement('div');
      tipEl.id = 'chart-tip';
      tipEl.setAttribute('role', 'tooltip');
      tipEl.setAttribute('aria-hidden', 'true');
      document.body.appendChild(tipEl);
    }
    bindGlobalOnce();
    return tipEl;
  }

  function hideTip() {
    hideGlobalTip();
    hideAllTrendTips(false);
  }

  function resetHostTip(host) {
    if (activeSvg && host && host.contains(activeSvg)) hideGlobalTip();
    if (host && trendHosts.has(host)) clearTrendHost(host, false);
  }

  function positionTip(tip, clientX, clientY, isTouch) {
    const pad = 10;
    const gap = isTouch ? 18 : 12;
    const w = tip.offsetWidth || 150;
    const h = tip.offsetHeight || 52;
    const vw = window.innerWidth || document.documentElement.clientWidth || 1024;
    const vh = window.innerHeight || document.documentElement.clientHeight || 768;

    const maxX = Math.max(pad, vw - w - pad);
    const x = Math.min(maxX, Math.max(pad, clientX - w / 2));

    let y = clientY - h - gap;
    if (y < pad) {
      y = clientY + (isTouch ? 20 : 16);
    }
    const maxY = Math.max(pad, vh - h - pad);
    y = Math.min(maxY, Math.max(pad, y));

    tip.style.left = Math.round(x) + 'px';
    tip.style.top = Math.round(y) + 'px';
  }

  function showTip(svgEl, clearFn, html, clientX, clientY, isTouch) {
    hideAllTrendTips(false);
    const tip = getTip();
    if (activeSvg && activeSvg !== svgEl && activeClear) {
      activeClear();
    }
    activeSvg = svgEl;
    activeClear = clearFn;
    if (touchTimer) {
      clearTimeout(touchTimer);
      touchTimer = null;
    }
    if (html !== lastTipHtml) {
      tip.innerHTML = html;
      lastTipHtml = html;
    }
    positionTip(tip, clientX, clientY, isTouch);
    tip.classList.add('is-show');
    tip.setAttribute('aria-hidden', 'false');
    if (isTouch) {
      touchTimer = setTimeout(hideTip, 1800);
    }
  }

  function tipHtml(title, rows, titleDotColor) {
    const dotHead = titleDotColor
      ? `<i class="tip-dot" style="background:${escapeHtml(titleDotColor)}"></i>`
      : '';
    const head = title
      ? `<div class="tip-title">${dotHead}<span class="tip-title-text">${escapeHtml(title)}</span></div>`
      : '';
    const body = rows.map((r) => {
      const dot = r.color
        ? `<i class="tip-dot" style="background:${escapeHtml(r.color)}"></i>`
        : r.dot
          ? `<i class="tip-dot ${r.dot}"></i>`
          : '';
      const rowCls = r.sep ? ' class="tip-sep"' : '';
      const valCls = r.tone ? ` class="${r.tone}"` : '';
      return `<span${rowCls}>${dot}${escapeHtml(r.label)}<b${valCls}>${escapeHtml(r.value)}</b></span>`;
    }).join('');
    return `${head}<div class="tip-rows">${body}</div>`;
  }

  function svgPoint(svgEl, evt, vbW, vbH) {
    const rect = svgEl.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    const scale = Math.min(rect.width / vbW, rect.height / vbH);
    if (!scale) return null;
    const offX = rect.left + (rect.width - vbW * scale) / 2;
    const offY = rect.top + (rect.height - vbH * scale) / 2;
    return {
      x: (evt.clientX - offX) / scale,
      y: (evt.clientY - offY) / scale,
    };
  }

  function bindInteractive(svgEl, hitTarget, onPoint, onClear, onPick) {
    bindGlobalOnce();
    let lastTouch = 0;
    let pinned = false;
    const clearAll = () => {
      pinned = false;
      onClear();
    };

    function handle(e, isTouch) {
      const res = onPoint(e);
      if (!res) {
        if (activeSvg === svgEl) hideTip();
        else onClear();
        return;
      }
      showTip(svgEl, clearAll, res.html, e.clientX, e.clientY, isTouch);
    }

    hitTarget.addEventListener('mousemove', (e) => {
      if (Date.now() - lastTouch < 600) return;
      handle(e, false);
    });

    hitTarget.addEventListener('pointerdown', (e) => {
      if (!e.pointerType || e.pointerType === 'mouse') return;
      lastTouch = Date.now();
      handle(e, true);
    });

    const leave = () => {
      if (pinned) return; // 点击固定后，鼠标移开也保留
      if (Date.now() - lastTouch < 600) return;
      if (activeSvg === svgEl) hideTip();
      else onClear();
    };
    hitTarget.addEventListener('mouseleave', leave);
    svgEl.addEventListener('mouseleave', leave);

    // 点击：桌面端固定 tooltip 并触发下钻；触屏只保留数据，不跳转
    svgEl.addEventListener('click', (e) => {
      if (!onPick) return;
      if (Date.now() - lastTouch < 800) return;
      const res = onPoint(e);
      if (!res || !res.pick) return;
      pinned = true;
      showTip(svgEl, clearAll, res.html, e.clientX, e.clientY, false);
      const tip = getTip();
      tip.classList.add('is-pinned');
      try {
        onPick(res.pick, e);
      } catch (err) {
        // 下钻失败不能影响图表
        if (window.console && console.warn) console.warn('chart pick failed', err);
      }
    });
  }

  function empty(host, text) {
    resetHostTip(host);
    host.innerHTML = `<div class="chart-empty">${text || '暂无数据'}</div>`;
  }

  /* 迷你折线 + 渐变填充 */
  function spark(host, values, opts) {
    if (!host) return;
    resetHostTip(host);
    const o = opts || {};
    const st = bindCardHost(host);
    const width = Math.max(host.clientWidth || 240, 120);
    const height = o.height || 64;
    let series = (values || []).map((v) => Number(v) || 0);
    if (!series.length) {
      st.current = null;
      host.removeAttribute('data-chart-ready');
      return empty(host);
    }
    // 周期刚开始时可能只有 1 天：复制成两点画一条平线，仍然可以悬停看数
    if (series.length === 1) series = [series[0], series[0]];
    const labels = Array.isArray(o.labels) ? o.labels : null;
    const pad = 8;
    const min = Math.min(...series);
    const max = Math.max(...series);
    const span = max - min || 1;
    const stepX = (width - pad * 2) / (series.length - 1);
    const pt = (v, i) => [pad + stepX * i, pad + (height - pad * 2) * (1 - (v - min) / span)];
    const pts = series.map(pt);
    const d = pts.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ');
    const unit = o.unit == null ? '¥' : o.unit;
    const aria = `迷你趋势曲线，共 ${series.length} 个点，最新 ${fmtFull(series[series.length - 1], false, unit)}，范围 ${fmtFull(min, false, unit)} 至 ${fmtFull(max, false, unit)}`;
    const s = svg(width, height, aria);
    s.setAttribute('class', 'chart-svg chart-svg-spark');
    const id = 'sg' + Math.random().toString(36).slice(2, 8);
    const defs = el('defs', {}, s);
    const grad = el('linearGradient', { id, x1: '0', y1: '0', x2: '0', y2: '1' }, defs);
    el('stop', { offset: '0%', 'stop-color': css('--accent', '#6ee7b7'), 'stop-opacity': '0.35' }, grad);
    el('stop', { offset: '100%', 'stop-color': css('--accent', '#6ee7b7'), 'stop-opacity': '0' }, grad);
    const area = `${d} L${pts[pts.length - 1][0].toFixed(1)},${height - pad} L${pts[0][0].toFixed(1)},${height - pad} Z`;
    el('path', { d: area, fill: `url(#${id})` }, s);
    el('path', {
      d, fill: 'none', stroke: css('--accent', '#6ee7b7'), 'stroke-width': '2',
      'stroke-linecap': 'round', 'stroke-linejoin': 'round', class: 'spark-line',
    }, s);
    const last = pts[pts.length - 1];
    const lastDot = el('circle', {
      cx: last[0], cy: last[1], r: '3',
      fill: css('--accent', '#6ee7b7'), class: 'chart-last-dot',
    }, s);

    const guide = el('g', { class: 'chart-guide' }, s);
    const cross = el('line', { x1: 0, y1: 0, x2: 0, y2: height, class: 'chart-crosshair' }, guide);
    const halo = el('circle', { cx: 0, cy: 0, r: '6', class: 'chart-dot-halo' }, guide);
    const dot = el('circle', { cx: 0, cy: 0, r: '3', class: 'chart-dot' }, guide);

    const labelOf = (i) => (labels && labels[i] != null && String(labels[i]) !== '' ? String(labels[i]) : `第 ${i + 1} 个点`);
    const shortLabel = (i) => {
      const raw = labelOf(i);
      const m = String(raw).match(/^\d{4}-(\d{2}-\d{2})$/);
      return m ? m[1] : raw;
    };
    const total = series.reduce((a, b) => a + b, 0);
    const summaryHtml = o.summaryLabel
      ? readoutCustom(o.summaryLabel, [
        { label: '合计', value: fmtFull(total, false, unit) },
        { label: '均', value: fmtFull(total / series.length, false, unit) },
      ])
      : readoutCustom('走势', [
        { label: '合计', value: fmtFull(total, false, unit) },
        { label: '均', value: fmtFull(total / series.length, false, unit) },
      ]);

    let hotIdx = -1;
    let hotHtml = '';
    let hotReadout = '';
    const clearVisual = () => {
      hotIdx = -1;
      hotHtml = '';
      hotReadout = '';
      guide.classList.remove('is-show');
      cross.classList.remove('is-show');
      lastDot.classList.remove('is-dim');
    };

    const hitAt = (clientX, clientY) => {
      const p = svgPoint(s, { clientX, clientY }, width, height);
      if (!p || p.x < -6 || p.x > width + 6 || p.y < -6 || p.y > height + 6) return null;
      const t = (p.x - pad) / Math.max(1, width - pad * 2);
      const idx = Math.max(0, Math.min(series.length - 1, Math.round(t * (series.length - 1))));
      if (idx !== hotIdx) {
        hotIdx = idx;
        const px = pts[idx][0].toFixed(1);
        const py = pts[idx][1].toFixed(1);
        cross.setAttribute('x1', px);
        cross.setAttribute('x2', px);
        halo.setAttribute('cx', px);
        halo.setAttribute('cy', py);
        dot.setAttribute('cx', px);
        dot.setAttribute('cy', py);
        guide.classList.add('is-show');
        cross.classList.add('is-show');
        lastDot.classList.add('is-dim');
        const valueLabel = o.valueLabel || (unit === '$' ? '消耗' : '金额');
        hotHtml = tipHtml(labelOf(idx), [{
          dot: 'accent', label: valueLabel, value: fmtFull(series[idx], false, unit),
        }]);
        hotReadout = readoutCustom(shortLabel(idx), [
          { label: valueLabel, value: fmtFull(series[idx], false, unit), tone: 'accent' },
        ]);
      }
      return {
        index: idx,
        html: hotHtml,
        readout: hotReadout,
        pick: { type: 'point', index: idx, label: labelOf(idx), value: series[idx] },
      };
    };

    host.innerHTML = '';
    host.appendChild(s);
    st.noFloat = false;
    st.current = {
      svg: s, width, height, items: series, summaryHtml, hitAt, clearVisual,
      onPick: (opts && opts.onPick) ? ((pick, evt) => opts.onPick(pick, evt)) : null,
    };
    trendDebug.renders += 1;
    host.setAttribute('data-chart-ready', '1');
    healCardHost(st);
  }

  /* 趋势图专用：卡内浮动 tooltip + 常驻读数行 + 宿主容器级持久事件 */
  function shortReadoutKey(d) {
    const raw = String((d && (d.title || d.month || d.label)) || '');
    const dayMatch = raw.match(/^\d{4}-(\d{2}-\d{2})$/);
    if (dayMatch) return dayMatch[1];
    const weekMatch = raw.match(/^\d{4}-(\d{2}-\d{2})\s*~\s*\d{4}-(\d{2}-\d{2})$/);
    if (weekMatch) return `${weekMatch[1]} ~ ${weekMatch[2]}`;
    return raw;
  }

  function readoutHtml(key, exp, inc) {
    const net = inc - exp;
    const netTone = net > 0.00005 ? 'inc' : net < -0.00005 ? 'exp' : '';
    const netCls = netTone ? ` class="${netTone}"` : '';
    return `<span class="ro-key">${escapeHtml(key)}</span>`
      + `<span class="ro-sep" aria-hidden="true"> · </span>`
      + `<span class="ro-item">支出 <b class="exp">${escapeHtml(fmtFull(exp))}</b></span>`
      + `<span class="ro-sep" aria-hidden="true"> · </span>`
      + `<span class="ro-item">收入 <b class="inc">${escapeHtml(fmtFull(inc))}</b></span>`
      + `<span class="ro-sep" aria-hidden="true"> · </span>`
      + `<span class="ro-item">结余 <b${netCls}>${escapeHtml(fmtFull(net, true))}</b></span>`;
  }

  /* 通用读数行：parts = [{ label, value, tone }] */
  function readoutCustom(key, parts) {
    const body = (parts || []).map((p) => `<span class="ro-sep" aria-hidden="true"> · </span>`
      + `<span class="ro-item">${escapeHtml(p.label)} <b${p.tone ? ` class="${p.tone}"` : ''}>${escapeHtml(p.value)}</b></span>`).join('');
    return `<span class="ro-key">${escapeHtml(key)}</span>${body}`;
  }

  function positionLocalTip(tip, card, clientX, clientY, isTouch) {
    const cardRect = card.getBoundingClientRect();
    const cardW = card.clientWidth || cardRect.width || 320;
    const cardH = card.clientHeight || cardRect.height || 240;
    const scaleX = cardW > 0 && cardRect.width > 0 ? cardRect.width / cardW : 1;
    const scaleY = cardH > 0 && cardRect.height > 0 ? cardRect.height / cardH : 1;
    const px = (clientX - cardRect.left) / scaleX - (card.clientLeft || 0);
    const py = (clientY - cardRect.top) / scaleY - (card.clientTop || 0);

    const pad = 8;
    const gap = isTouch ? 18 : 14;
    const sideGap = 14;
    const w = tip.offsetWidth || 164;
    const h = tip.offsetHeight || 84;

    // 左右翻转 + 夹取在卡片内部
    let x = px + sideGap;
    if (x + w > cardW - pad) {
      x = px - w - sideGap;
    }
    const maxX = Math.max(pad, cardW - w - pad);
    x = Math.min(maxX, Math.max(pad, x));

    // 上下翻转 + 夹取在卡片内部；卡片较矮（如净资产英雄卡）时优先放在光标下方，
    // 避免压住上方标题与读数行
    const preferBelow = cardH < 360;
    let y = preferBelow ? py + (isTouch ? 20 : 12) : py - h - gap;
    if (y + h > cardH - pad) {
      y = py - h - gap;
    }
    if (y < pad) {
      y = py + (isTouch ? 20 : 16);
    }
    const maxY = Math.max(pad, cardH - h - pad);
    y = Math.min(maxY, Math.max(pad, y));

    tip.style.left = Math.round(x) + 'px';
    tip.style.top = Math.round(y) + 'px';
  }

  function ensureTrendCardParts(host, st) {
    const card = (host.closest && host.closest('.card')) || host;
    card.classList.add('chart-trend-card');
    st.card = card;

    if (!st.tipEl || !st.tipEl.isConnected || !card.contains(st.tipEl)) {
      const tip = document.createElement('div');
      tip.className = 'chart-tip chart-tip-local';
      tip.setAttribute('role', 'tooltip');
      tip.setAttribute('aria-hidden', 'true');
      if (host.id) tip.dataset.for = host.id;
      card.appendChild(tip);
      st.tipEl = tip;
      st.lastTipHtml = '';
    }

    const head = card.querySelector('.card-head');
    if (!st.readoutEl || !st.readoutEl.isConnected) {
      const ro = document.createElement('div');
      ro.className = 'chart-readout';
      ro.setAttribute('aria-live', 'polite');
      ro.setAttribute('aria-atomic', 'true');
      if (host.id) ro.dataset.for = host.id;
      if (head) {
        head.classList.add('has-trend-readout');
        head.appendChild(ro);
      } else if (host.parentNode) {
        host.parentNode.insertBefore(ro, host);
      }
      st.readoutEl = ro;
      st.lastReadoutHtml = '';
    } else if (head && !head.contains(st.readoutEl)) {
      head.classList.add('has-trend-readout');
      head.appendChild(st.readoutEl);
    }
  }


  /* 通用：重绘完成后按上次指针位置自愈（趋势/环形/迷你曲线共用） */
  function healCardHost(st) {
    const host = st.host;
    let healed = false;
    const hostRect = host.getBoundingClientRect();
    if (hostRect.width > 0 && hostRect.height > 0) {
      let healX = null;
      let healY = null;
      if (st.lastPoint && st.lastPoint.inside
          && st.lastPoint.x >= 0 && st.lastPoint.x <= hostRect.width
          && st.lastPoint.y >= 0 && st.lastPoint.y <= hostRect.height) {
        healX = hostRect.left + st.lastPoint.x;
        healY = hostRect.top + st.lastPoint.y;
      } else if (!st.lastPoint && lastGlobalPointer
          && lastGlobalPointer.clientX >= hostRect.left && lastGlobalPointer.clientX <= hostRect.right
          && lastGlobalPointer.clientY >= hostRect.top && lastGlobalPointer.clientY <= hostRect.bottom) {
        const topEl = document.elementFromPoint
          ? document.elementFromPoint(lastGlobalPointer.clientX, lastGlobalPointer.clientY)
          : null;
        if (!topEl || host.contains(topEl)) {
          healX = lastGlobalPointer.clientX;
          healY = lastGlobalPointer.clientY;
          st.lastPoint = { x: round1(healX - hostRect.left), y: round1(healY - hostRect.top), inside: true };
          trendDebug.lastPoint = { x: st.lastPoint.x, y: st.lastPoint.y, inside: true };
        }
      }
      if (healX != null && healY != null) {
        healed = st.applyAt(healX, healY, false);
      }
    }
    if (!healed) {
      trendDebug.lastIndex = -1;
      if (st.readoutEl && st.current) {
        const html = st.current.summaryHtml || '';
        if (st.lastReadoutHtml !== html) {
          st.readoutEl.innerHTML = html;
          st.lastReadoutHtml = html;
        }
        st.readoutEl.classList.remove('is-active');
      }
    }
    return healed;
  }

  /* 通用：把一张图升级成「卡内 tooltip + 读数行 + 宿主级持久事件」 */
  function bindCardHost(host) {
    bindGlobalOnce();
    let st = trendHosts.get(host);
    if (st) {
      ensureTrendCardParts(host, st);
      registeredTrendHosts.add(host);
      return st;
    }
    return ensureTrendHostNew(host);
  }

  function ensureTrendHost(host) {
    return bindCardHost(host);
  }

  function ensureTrendHostNew(host) {
    bindGlobalOnce();
    host.classList.add('chart-trend-host');
    const st = {
      host,
      card: null,
      tipEl: null,
      readoutEl: null,
      lastTipHtml: '',
      lastReadoutHtml: '',
      lastPoint: null, // 容器坐标系 { x, y, inside }，重绘后自愈使用
      lastTouch: 0,
      lastPointerMoveTs: 0,
      touchTimer: null,
      active: false,
      current: null,
      applyAt: null,
      noFloat: false,
    };
    trendHosts.set(host, st);
    registeredTrendHosts.add(host);
    ensureTrendCardParts(host, st);

    const recordPoint = (clientX, clientY, inside) => {
      const rect = host.getBoundingClientRect();
      if (!rect.width || !rect.height) return null;
      const pt = {
        x: round1(clientX - rect.left),
        y: round1(clientY - rect.top),
        inside: !!inside,
      };
      st.lastPoint = pt;
      trendDebug.lastPoint = { x: pt.x, y: pt.y, inside: pt.inside };
      return pt;
    };

    const applyAt = (clientX, clientY, isTouch) => {
      const cur = st.current;
      if (!cur || !cur.svg || !cur.svg.isConnected) return false;
      const res = cur.hitAt(clientX, clientY);
      if (!res) {
        clearTrendHost(host, false);
        return false;
      }
      hideGlobalTip();
      hideAllTrendTips(false, host);
      if (st.touchTimer) {
        clearTimeout(st.touchTimer);
        st.touchTimer = null;
      }
      if (st.tipEl && st.card && !st.noFloat) {
        if (res.html !== st.lastTipHtml) {
          st.tipEl.innerHTML = res.html;
          st.lastTipHtml = res.html;
        }
        positionLocalTip(st.tipEl, st.card, clientX, clientY, isTouch);
        st.tipEl.classList.add('is-show');
        st.tipEl.setAttribute('aria-hidden', 'false');
      }
      if (st.readoutEl && res.readout) {
        if (res.readout !== st.lastReadoutHtml) {
          st.readoutEl.innerHTML = res.readout;
          st.lastReadoutHtml = res.readout;
        }
        st.readoutEl.classList.add('is-active');
      }
      st.active = true;
      trendDebug.lastIndex = res.index;
      if (isTouch) {
        st.touchTimer = setTimeout(() => clearTrendHost(host, false), 1800);
      }
      return true;
    };
    st.applyAt = applyAt;

    // 监听直接绑在宿主容器上，而不是被替换的 SVG / 透明 rect 热区上：
    // SVG 重绘时不会丢监听，也规避不同渲染引擎对 SVG <g>/透明 rect 的 pointer-events 差异。
    // 高频鼠标（1000Hz）每帧会送多枚 pointermove：只在下一帧算一次，
    // 避免几十次命中测试/类切换叠在同一帧里造成画面抖。
    let rafPending = false;
    let rafX = 0;
    let rafY = 0;
    const flushMove = () => {
      rafPending = false;
      if (!host.isConnected) return;
      recordPoint(rafX, rafY, true);
      applyAt(rafX, rafY, false);
    };
    host.addEventListener('pointermove', (e) => {
      if (e.pointerType === 'touch') return;
      if (Date.now() - st.lastTouch < 600) return;
      st.lastPointerMoveTs = performance.now();
      rafX = e.clientX;
      rafY = e.clientY;
      if (rafPending) return;
      rafPending = true;
      requestAnimationFrame(flushMove);
    });

    // 兼容只派发 mousemove 的旧环境或合成事件；正常鼠标移动时已由 pointermove 处理则跳过
    host.addEventListener('mousemove', (e) => {
      if (Date.now() - st.lastTouch < 600) return;
      if (performance.now() - st.lastPointerMoveTs < 40) return;
      recordPoint(e.clientX, e.clientY, true);
      applyAt(e.clientX, e.clientY, false);
    });

    host.addEventListener('pointerdown', (e) => {
      const isTouch = e.pointerType !== 'mouse';
      if (isTouch) st.lastTouch = Date.now();
      recordPoint(e.clientX, e.clientY, !isTouch);
      applyAt(e.clientX, e.clientY, isTouch);
    });

    host.addEventListener('pointerleave', (e) => {
      // 触屏抬指后会紧跟着触发 pointerleave(touch)，不能提前打断 1.8 秒的展示
      if (e.pointerType === 'touch') return;
      if (st.lastPoint) {
        st.lastPoint = { x: st.lastPoint.x, y: st.lastPoint.y, inside: false };
        trendDebug.lastPoint = { x: st.lastPoint.x, y: st.lastPoint.y, inside: false };
      }
      clearTrendHost(host, false);
    });

    host.addEventListener('mouseleave', () => {
      if (Date.now() - st.lastTouch < 600) return;
      if (st.lastPoint && st.lastPoint.inside) {
        st.lastPoint = { x: st.lastPoint.x, y: st.lastPoint.y, inside: false };
        trendDebug.lastPoint = { x: st.lastPoint.x, y: st.lastPoint.y, inside: false };
      }
      clearTrendHost(host, false);
    });

    // 桌面点击下钻：保持 opts.onPick 原有语义；触屏 800ms 内只展示数据不跳转
    host.addEventListener('click', (e) => {
      const cur = st.current;
      if (!cur || !cur.onPick || !cur.svg || !cur.svg.isConnected) return;
      if (Date.now() - st.lastTouch < 800) return;
      const res = cur.hitAt(e.clientX, e.clientY);
      if (!res || !res.pick) return;
      try {
        cur.onPick(res.pick, e);
      } catch (_) {
        // 下钻失败不影响图表交互，不输出 console 噪音
      }
    });

    return st;
  }

  /* 分组柱状图：支出 / 收入（支持按天 / 按周 / 按月） */
  function trend(host, items, opts) {
    if (!host) return;
    const st = ensureTrendHost(host);
    // 先清理旧高亮与旧提示，但保留 st.lastPoint 以便重绘完成后立刻自愈
    clearTrendHost(host, false);
    if (!items || !items.length) {
      st.current = null;
      host.removeAttribute('data-chart-ready');
      if (st.readoutEl) {
        st.readoutEl.textContent = '暂无数据';
        st.lastReadoutHtml = '';
        st.readoutEl.classList.remove('is-active');
      }
      return empty(host);
    }

    const width = Math.max(host.clientWidth || 520, 280);
    const height = (opts && opts.height) || 220;
    const padL = 34, padR = 8, padT = 14, padB = 24;
    const innerW = width - padL - padR;
    const innerH = height - padT - padB;
    const max = Math.max(1, ...items.map((d) => Math.max(Number(d.expense) || 0, Number(d.income) || 0)));
    const step = innerW / items.length;
    const barW = Math.max(2, Math.min(13, step * 0.3));
    const last = items[items.length - 1] || {};
    const lastExp = (Number(last.expense) || 0).toFixed(2);
    const lastInc = (Number(last.income) || 0).toFixed(2);
    const lastLabel = last.title || last.month || last.label || '';
    const aria = lastLabel
      ? `收支趋势，共 ${items.length} 项，最新 ${lastLabel} 支出 ${lastExp} 元、收入 ${lastInc} 元`
      : `收支趋势，共 ${items.length} 项`;
    const s = svg(width, height, aria);
    s.setAttribute('class', 'chart-svg chart-svg-trend');

    for (let i = 0; i <= 3; i++) {
      const y = padT + (innerH * i) / 3;
      el('line', { x1: padL, y1: y, x2: width - padR, y2: y, stroke: css('--line', '#242a33'), 'stroke-width': '1' }, s);
      const t = el('text', { x: 4, y: y + 4, fill: css('--muted', '#8b94a3'), 'font-size': '10' }, s);
      t.textContent = money(max * (1 - i / 3));
    }

    // 悬停竖直参考线，放在柱体底层避免遮挡高亮柱
    const guide = el('g', { class: 'chart-guide' }, s);
    const cross = el('line', {
      x1: 0, y1: padT, x2: 0, y2: padT + innerH, class: 'chart-crosshair',
    }, guide);

    const cols = [];
    const labelGap = Math.max(1, Math.ceil(items.length / Math.max(2, Math.floor(innerW / 46))));
    items.forEach((d, i) => {
      const cx = padL + step * i + step / 2;
      const eH = Math.max(2, (Number(d.expense) || 0) / max * innerH);
      const iH = Math.max(0, (Number(d.income) || 0) / max * innerH);
      const xe = cx - barW - 1;
      const xi = cx + 1;
      const bars = [];
      const re = el('rect', {
        x: xe, y: padT + innerH - eH, width: barW, height: eH, rx: Math.min(4, barW / 2),
        fill: css('--expense', '#ff7a7a'), opacity: '0.9', class: 'chart-bar',
      }, s);
      bars.push(re);
      if (iH > 0) {
        const ri = el('rect', {
          x: xi, y: padT + innerH - iH, width: barW, height: iH, rx: Math.min(4, barW / 2),
          fill: css('--income', '#5eead4'), opacity: '0.85', class: 'chart-bar',
        }, s);
        bars.push(ri);
      }
      // 标签按可用宽度抽稀：30 天/13 周的横轴不会糊成一团
      const showLabel = i % labelGap === 0 || i === items.length - 1;
      const label = el('text', {
        x: cx, y: height - 6, 'text-anchor': 'middle',
        fill: css('--muted', '#8b94a3'), 'font-size': '10', class: 'chart-x',
        opacity: showLabel ? '1' : '0',
      }, s);
      label.textContent = d.label != null ? String(d.label) : String(d.month || '').slice(2).replace('-', '/');
      cols.push({ cx, bars, label, showLabel });
    });

    const totalExp = items.reduce((sum, d) => sum + (Number(d.expense) || 0), 0);
    const totalInc = items.reduce((sum, d) => sum + (Number(d.income) || 0), 0);
    const headTitleEl = st.card ? st.card.querySelector('.card-head h2') : null;
    const headTitle = headTitleEl ? headTitleEl.textContent.trim() : '';
    const summaryKey = (opts && opts.summaryLabel)
      || (headTitle ? headTitle.replace(/趋势$/, '') + '汇总' : '汇总');
    const summaryHtml = readoutHtml(summaryKey, totalExp, totalInc);

    let hotIdx = -1;
    let hotHtml = '';
    let hotReadout = '';
    const clearVisual = () => {
      hotIdx = -1;
      hotHtml = '';
      hotReadout = '';
      guide.classList.remove('is-show');
      cross.classList.remove('is-show');
      cols.forEach((c) => {
        c.bars.forEach((b) => b.classList.remove('is-hot', 'is-dim'));
        c.label.classList.remove('is-hot');
        c.label.setAttribute('opacity', c.showLabel ? '1' : '0');
      });
    };

    const hitAt = (clientX, clientY) => {
      const p = svgPoint(s, { clientX, clientY }, width, height);
      if (!p || p.x < -2 || p.x > width + 2 || p.y < -2 || p.y > height + 2) return null;
      const idx = Math.max(0, Math.min(items.length - 1, Math.floor((p.x - padL) / step)));
      const d = items[idx] || {};
      const exp = Number(d.expense) || 0;
      const inc = Number(d.income) || 0;
      const net = inc - exp;
      if (idx !== hotIdx) {
        hotIdx = idx;
        const hotCx = cols[idx].cx;
        const cxStr = hotCx.toFixed(1);
        cross.setAttribute('x1', cxStr);
        cross.setAttribute('x2', cxStr);
        guide.classList.add('is-show');
        cross.classList.add('is-show');
        cols.forEach((c, j) => {
          const hot = j === idx;
          c.bars.forEach((b) => {
            b.classList.toggle('is-hot', hot);
            b.classList.toggle('is-dim', !hot);
          });
          c.label.classList.toggle('is-hot', hot);
          // 悬停列横轴标签强制显示；与悬停标签距离过近的抽稀邻居暂时让位，避免重叠
          const show = hot || (c.showLabel && Math.abs(c.cx - hotCx) >= 38);
          c.label.setAttribute('opacity', show ? '1' : '0');
        });
        const netTone = net > 0.00005 ? 'inc' : net < -0.00005 ? 'exp' : '';
        const netDot = net > 0.00005 ? 'inc' : net < -0.00005 ? 'exp' : 'muted';
        hotHtml = tipHtml(String(d.title || d.month || ''), [
          { dot: 'exp', label: '支出', value: fmtFull(exp) },
          { dot: 'inc', label: '收入', value: fmtFull(inc) },
          { dot: netDot, label: '结余', value: fmtFull(net, true), tone: netTone, sep: true },
        ]);
        hotReadout = readoutHtml(shortReadoutKey(d), exp, inc);
      }
      return {
        index: idx,
        html: hotHtml,
        readout: hotReadout,
        pick: { type: 'range', month: d.month, label: d.label || d.month, since: d.since, until: d.until, expense: exp, income: inc, net },
      };
    };

    host.innerHTML = '';
    host.appendChild(s);
    if (st.card === host && st.tipEl && !host.contains(st.tipEl)) {
      host.appendChild(st.tipEl);
    }
    st.noFloat = false; // 趋势卡要浮动块（环形图会把它关掉，这里必须复位）
    st.current = {
      svg: s,
      width,
      height,
      items,
      summaryHtml,
      hitAt,
      clearVisual,
      onPick: (opts && opts.onPick) ? ((pick, evt) => opts.onPick(pick, evt)) : null,
    };

    trendDebug.renders += 1;
    host.setAttribute('data-chart-ready', '1');

    /* 为什么这样能修掉「指针不动就不出数据」的问题：
       切档重绘会整颗替换 SVG，浏览器不会对已静止的鼠标补发 pointermove；旧实现把监听
       绑在被删掉的 SVG 热区上，于是要移出去再移回来才有反应。现在监听常驻宿主容器，
       重绘完成后按上次指针位置立刻自愈一次，无需移动鼠标即可出 tooltip 与读数。 */
    healCardHost(st);
  }

  /* 环形图 */
  function donut(host, items, opts) {
    if (!host) return;
    resetHostTip(host);
    const st = bindCardHost(host);
    if (!items || !items.length) {
      st.current = null;
      host.removeAttribute('data-chart-ready');
      return empty(host);
    }
    const fallbackSize = (opts && opts.size) || 200;
    const size = Math.max(Math.min(host.clientWidth || fallbackSize, 240), 150);
    const stroke = 16;
    const r = size / 2 - stroke;
    const c = size / 2;
    const rawTotal = items.reduce((sum, d) => sum + Math.max(0, Number(d.amount) || 0), 0);
    const total = rawTotal || 1;
    const colors = [
      css('--c1', '#6ee7b7'), css('--c2', '#60a5fa'), css('--c3', '#fbbf24'),
      css('--c4', '#f472b6'), css('--c5', '#a78bfa'), css('--c6', '#34d399'),
      css('--c7', '#fb923c'), css('--c8', '#38bdf8'),
    ];
    const top = items.reduce((a, b) => ((Number(b.amount) || 0) > (Number(a.amount) || 0) ? b : a), items[0]);
    const topPct = (((Number(top.amount) || 0) / total) * 100).toFixed(1);
    const aria = `支出分类构成，共 ${items.length} 项合计 ${rawTotal.toFixed(2)} 元，最高为 ${top.name || '未分类'} ${topPct}%`;
    const s = svg(size, size, aria);
    s.setAttribute('class', 'chart-svg chart-svg-donut');
    el('circle', {
      cx: c, cy: c, r, fill: 'none', stroke: css('--line', '#242a33'),
      'stroke-width': stroke, class: 'chart-track',
    }, s);
    let offset = 0;
    const circ = 2 * Math.PI * r;
    const slices = [];
    items.forEach((d, i) => {
      const amt = Math.max(0, Number(d.amount) || 0);
      const frac = amt / total;
      const color = colors[i % colors.length];
      const arc = el('circle', {
        cx: c, cy: c, r, fill: 'none', stroke: color,
        'stroke-width': stroke, 'stroke-linecap': 'butt',
        'stroke-dasharray': `${Math.max(0, frac * circ - 1.5)} ${circ}`,
        'stroke-dashoffset': -offset * circ,
        transform: `rotate(-90 ${c} ${c})`,
        class: 'chart-arc',
      }, s);
      slices.push({ arc, item: d, amt, frac, color, start: offset, end: offset + frac });
      offset += frac;
    });
    const t1 = el('text', { x: c, y: c - 2, 'text-anchor': 'middle', fill: css('--text', '#e8ecf1'), 'font-size': '18', 'font-weight': '650' }, s);
    t1.textContent = money(total);
    const t2 = el('text', { x: c, y: c + 16, 'text-anchor': 'middle', fill: css('--muted', '#8b94a3'), 'font-size': '10' }, s);
    t2.textContent = '合计';

    // 整块 svg 都可交互：环带 → 具体分类；中心与空白 → 本月合计
    // 交互挂在宿主容器上（不是被重绘替换的 svg），重绘后指针不动也能自愈出数
    const hit = el('g', { class: 'chart-hit chart-hit-donut' }, s);
    el('rect', { x: 0, y: 0, width: size, height: size, fill: 'transparent' }, hit);
    el('circle', {
      cx: c, cy: c, r, fill: 'none', stroke: 'transparent',
      'stroke-width': stroke + 10, class: 'chart-hit-ring',
    }, hit);

    const totalLabel = (opts && opts.totalLabel) || '本月合计';
    const summaryHtml = readoutCustom(totalLabel, [
      { label: '支出', value: fmtFull(rawTotal), tone: 'exp' },
      { label: '分类', value: `${items.length} 项` },
      { label: '最高', value: `${top.name || '未分类'} ${topPct}%` },
    ]);

    let hotIdx = -3;
    let hotHtml = '';
    let hotReadout = '';
    let hotPick = null;
    const clearVisual = () => {
      if (hotIdx === -3) return;
      hotIdx = -3;
      hotHtml = '';
      hotReadout = '';
      hotPick = null;
      slices.forEach((sl) => sl.arc.classList.remove('is-hot', 'is-dim', 'is-picked'));
    };

    const hitAt = (clientX, clientY) => {
      if (rawTotal <= 0) return null;
      const p = svgPoint(s, { clientX, clientY }, size, size);
      if (!p) return null;
      const dx = p.x - c;
      const dy = p.y - c;
      const dist = Math.hypot(dx, dy);
      // 滞回：当前已选中某个扇区时把判定带放宽 6px，指针在边界抖动时不会反复进出，
      // 也就不会出现「高亮闪一下又回去」的抽搐感。
      const slack = hotIdx >= 0 ? 11 : 5;
      const inRing = dist >= r - stroke / 2 - slack && dist <= r + stroke / 2 + slack;
      let idx = -1;
      if (inRing) {
        let angle = Math.atan2(dy, dx) + Math.PI / 2;
        if (angle < 0) angle += Math.PI * 2;
        const pos = angle / (Math.PI * 2);
        let lastPosIdx = -1;
        for (let i = 0; i < slices.length; i++) {
          if (slices[i].frac > 0) {
            lastPosIdx = i;
            if (pos >= slices[i].start && pos < slices[i].end) { idx = i; break; }
          }
        }
        if (idx === -1) idx = lastPosIdx;
      }
      if (idx === -1) {
        // 中心 / 环外：显示合计，鼠标扫过也能有反馈
        if (hotIdx !== -2) {
          hotIdx = -2;
          slices.forEach((sl) => sl.arc.classList.remove('is-hot', 'is-dim'));
          hotPick = { type: 'total', total: rawTotal, count: items.length, top: top.name || '' };
          hotHtml = tipHtml(totalLabel, [
            { dot: 'accent', label: '支出', value: fmtFull(rawTotal) },
            { label: '分类', value: `${items.length} 项` },
            { label: '最高', value: `${top.name || '未分类'} ${topPct}%` },
          ], css('--accent', '#6ee7b7'));
          hotReadout = summaryHtml;
        }
        return { index: -2, html: hotHtml, readout: hotReadout, pick: hotPick };
      }
      if (idx !== hotIdx) {
        hotIdx = idx;
        slices.forEach((sl, j) => {
          sl.arc.classList.toggle('is-hot', j === idx);
          sl.arc.classList.toggle('is-dim', j !== idx);
        });
        const sl = slices[idx];
        hotPick = { type: 'slice', item: sl.item, percent: sl.frac * 100 };
        hotHtml = tipHtml(String(sl.item.name || '未分类'), [
          { label: '金额', value: fmtFull(sl.amt) },
          { label: '占比', value: `${(sl.frac * 100).toFixed(1)}%` },
        ], sl.color);
        hotReadout = readoutCustom(String(sl.item.name || '未分类'), [
          { label: '金额', value: fmtFull(sl.amt), tone: 'accent' },
          { label: '占比', value: `${(sl.frac * 100).toFixed(1)}%` },
        ]);
      }
      return { index: idx, html: hotHtml, readout: hotReadout, pick: hotPick };
    };

    host.innerHTML = '';
    host.appendChild(s);
    st.noFloat = true; // 环形图右侧就是图例、上方是读数行：不再叠一个浮动块
    st.current = {
      svg: s, width: size, height: size, items, summaryHtml, hitAt, clearVisual,
      onPick: (opts && opts.onPick) ? ((pick, evt) => opts.onPick(pick, evt)) : null,
    };
    trendDebug.renders += 1;
    host.setAttribute('data-chart-ready', '1');
    healCardHost(st);
  }

  /* 横向条形列表 */
  function bars(host, items, opts) {
    if (!host) return;
    if (!items || !items.length) return empty(host);
    const max = Math.max(...items.map((d) => Math.abs(Number(d.amount) || 0))) || 1;
    const tone = (opts && opts.tone) || 'brand';
    host.innerHTML = items.map((d, i) => {
      const v = Math.abs(Number(d.amount) || 0);
      const pct = Math.max(1.5, (v / max) * 100);
      return `<div class="bar-row">
        <span class="bar-rank">${String(i + 1).padStart(2, '0')}</span>
        <span class="bar-name" title="${escapeHtml(d.name || '')}">${escapeHtml(d.name || '未分类')}</span>
        <span class="bar-track"><i class="bar-fill tone-${tone}" style="width:${pct}%"></i></span>
        <span class="bar-val">¥${v.toFixed(2)}</span>
      </div>`;
    }).join('');
  }

  /* 星期分布 */
  function week(host, items, opts) {
    if (!host) return;
    resetHostTip(host);
    if (!items || !items.length) return empty(host);
    const width = Math.max(host.clientWidth || 520, 280);
    const height = 170;
    const padL = 8, padR = 8, padT = 10, padB = 26;
    const innerW = width - padL - padR;
    const innerH = height - padT - padB;
    const max = Math.max(1, ...items.map((d) => Number(d.amount) || 0));
    const step = innerW / items.length;
    const barW = Math.min(36, step * 0.5);
    const peak = items.reduce((a, b) => ((Number(b.amount) || 0) > (Number(a.amount) || 0) ? b : a), items[0]);
    const aria = `星期消费分布，${peak.name || ''}最高 ${(Number(peak.amount) || 0).toFixed(2)} 元`;
    const s = svg(width, height, aria);
    const cols = [];
    items.forEach((d, i) => {
      const cx = padL + step * i + step / 2;
      const h = Math.max(2, (Number(d.amount) || 0) / max * innerH);
      const bar = el('rect', {
        x: cx - barW / 2, y: padT + innerH - h, width: barW, height: h,
        rx: 6, fill: css('--accent', '#6ee7b7'), opacity: i === 5 || i === 6 ? '0.95' : '0.5',
        class: 'chart-bar',
      }, s);
      const t = el('text', {
        x: cx, y: height - 8, 'text-anchor': 'middle',
        fill: css('--muted', '#8b94a3'), 'font-size': '11', class: 'chart-x',
      }, s);
      t.textContent = d.name;
      cols.push({ bar, label: t });
    });

    const hits = el('g', { class: 'chart-hits' }, s);
    el('rect', { x: 0, y: padT, width, height: height - padT, fill: 'transparent', class: 'chart-hit' }, hits);
    items.forEach((_, i) => {
      el('rect', {
        x: padL + step * i,
        y: padT,
        width: step + (i < items.length - 1 ? 0.5 : 0),
        height: height - padT,
        fill: 'transparent',
        class: 'chart-hit',
      }, hits);
    });

    let hotIdx = -1;
    let hotHtml = '';
    const clear = () => {
      if (hotIdx === -1) return;
      hotIdx = -1;
      hotHtml = '';
      cols.forEach((c) => {
        c.bar.classList.remove('is-hot', 'is-dim');
        c.label.classList.remove('is-hot');
      });
    };

    bindInteractive(s, hits, (e) => {
      const p = svgPoint(s, e, width, height);
      if (!p || p.y > height + 2) return null;
      const idx = Math.max(0, Math.min(items.length - 1, Math.floor((p.x - padL) / step)));
      const d = items[idx] || {};
      if (idx !== hotIdx) {
        hotIdx = idx;
        cols.forEach((c, j) => {
          c.bar.classList.toggle('is-hot', j === idx);
          c.bar.classList.toggle('is-dim', j !== idx);
          c.label.classList.toggle('is-hot', j === idx);
        });
        hotHtml = tipHtml(String(d.name || ''), [
          { dot: 'accent', label: '支出', value: fmtFull(d.amount) },
        ]);
      }
      return { html: hotHtml, pick: { type: 'week', name: d.name, amount: Number(d.amount) || 0 } };
    }, clear, (opts && opts.onPick) ? ((pick) => opts.onPick(pick)) : null);

    host.innerHTML = '';
    host.appendChild(s);
  }

  /* 预算节奏：累计支出曲线 + 预算参考线 */
  function pace(host, opts) {
    if (!host) return;
    resetHostTip(host);
    const cum = (opts && opts.cum) || [];
    const budget = Number((opts && opts.budget) || 0);
    if (cum.length < 2) return empty(host, '这个月还没有支出记录');
    const width = Math.max(host.clientWidth || 520, 260);
    const height = 168;
    const padL = 40, padR = 12, padT = 12, padB = 22;
    const innerW = width - padL - padR;
    const innerH = height - padT - padB;
    const max = Math.max(budget || 0, cum[cum.length - 1], 1) * 1.08;
    const n = cum.length;
    const x = (i) => padL + (innerW * i) / Math.max(1, n - 1);
    const y = (v) => padT + innerH * (1 - v / max);

    let monthNum = null;
    if (opts && opts.month != null) {
      const m = String(opts.month).match(/(\d{1,2})$/);
      if (m) monthNum = Number(m[1]);
    }
    if (!(monthNum >= 1 && monthNum <= 12)) {
      const bm = document.getElementById('budgetMonth');
      if (bm && bm.value) {
        const parsed = Number(String(bm.value).split('-')[1]);
        if (parsed >= 1 && parsed <= 12) monthNum = parsed;
      }
    }
    if (!(monthNum >= 1 && monthNum <= 12)) {
      monthNum = new Date().getMonth() + 1;
    }

    const lastSpent = Number(cum[n - 1]) || 0;
    const aria = `${monthNum}月支出节奏曲线，截至${n}日累计支出 ${lastSpent.toFixed(2)} 元` + (budget > 0 ? `，预算 ${budget.toFixed(2)} 元` : '');
    const s = svg(width, height, aria);
    // 网格
    for (let i = 0; i <= 3; i++) {
      const gy = padT + (innerH * i) / 3;
      el('line', { x1: padL, y1: gy, x2: width - padR, y2: gy, stroke: css('--line', '#242a33'), 'stroke-width': 1 }, s);
      const t = el('text', { x: 4, y: gy + 4, fill: css('--muted', '#8b94a3'), 'font-size': 10 }, s);
      t.textContent = money(max * (1 - i / 3));
    }
    // 预算线
    if (budget > 0) {
      el('line', {
        x1: padL, y1: y(budget), x2: width - padR, y2: y(budget),
        stroke: css('--warn', '#fbbf24'), 'stroke-width': 1.2, 'stroke-dasharray': '5 5', opacity: '0.85',
      }, s);
      const bt = el('text', {
        x: width - padR, y: y(budget) - 6, 'text-anchor': 'end',
        fill: css('--warn', '#fbbf24'), 'font-size': 10,
        stroke: css('--bg', '#07080b'), 'stroke-width': 3, 'paint-order': 'stroke',
      }, s);
      bt.textContent = '预算 ' + money(budget);
    }
    const pts = cum.map((v, i) => [x(i), y(Number(v) || 0)]);
    const d = pts.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ');
    const id = 'pg' + Math.random().toString(36).slice(2, 8);
    const defs = el('defs', {}, s);
    const grad = el('linearGradient', { id, x1: '0', y1: '0', x2: '0', y2: '1' }, defs);
    el('stop', { offset: '0%', 'stop-color': css('--accent', '#6ee7b7'), 'stop-opacity': '0.3' }, grad);
    el('stop', { offset: '100%', 'stop-color': css('--accent', '#6ee7b7'), 'stop-opacity': '0' }, grad);
    el('path', { d: `${d} L${pts[n - 1][0].toFixed(1)},${height - padB} L${pts[0][0].toFixed(1)},${height - padB} Z`, fill: `url(#${id})` }, s);
    el('path', { d, fill: 'none', stroke: css('--accent', '#6ee7b7'), 'stroke-width': 2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }, s);
    [[0, '1日'], [Math.floor((n - 1) / 2), `${Math.floor(n / 2) + 1}日`], [n - 1, `${n}日`]].forEach(([i, label]) => {
      const t = el('text', { x: x(i), y: height - 6, 'text-anchor': i === 0 ? 'start' : i === n - 1 ? 'end' : 'middle', fill: css('--muted', '#8b94a3'), 'font-size': 10 }, s);
      t.textContent = label;
    });

    const guide = el('g', { class: 'chart-guide' }, s);
    const cross = el('line', {
      x1: 0, y1: padT, x2: 0, y2: padT + innerH, class: 'chart-crosshair',
    }, guide);
    const halo = el('circle', { cx: 0, cy: 0, r: '7', class: 'chart-dot-halo' }, guide);
    const dot = el('circle', { cx: 0, cy: 0, r: '3.5', class: 'chart-dot' }, guide);

    const hit = el('rect', {
      x: 0, y: padT, width, height: height - padT, fill: 'transparent', class: 'chart-hit',
    }, s);

    let hotIdx = -1;
    let hotHtml = '';
    const clear = () => {
      if (hotIdx === -1) return;
      hotIdx = -1;
      hotHtml = '';
      guide.classList.remove('is-show', 'is-over');
    };

    bindInteractive(s, hit, (e) => {
      const p = svgPoint(s, e, width, height);
      if (!p || p.y > height + 2) return null;
      const t = (p.x - padL) / Math.max(1, innerW);
      const idx = Math.max(0, Math.min(n - 1, Math.round(t * (n - 1))));
      if (idx !== hotIdx) {
        hotIdx = idx;
        const px = pts[idx][0].toFixed(1);
        const py = pts[idx][1].toFixed(1);
        cross.setAttribute('x1', px);
        cross.setAttribute('x2', px);
        halo.setAttribute('cx', px);
        halo.setAttribute('cy', py);
        dot.setAttribute('cx', px);
        dot.setAttribute('cy', py);
        const spent = Number(cum[idx]) || 0;
        const over = budget > 0 && spent > budget;
        guide.classList.add('is-show');
        guide.classList.toggle('is-over', over);
        const rows = [{ dot: over ? 'exp' : 'accent', label: '累计支出', value: fmtFull(spent) }];
        if (budget > 0) {
          const rem = budget - spent;
          if (rem < 0) {
            rows.push({ dot: 'exp', label: '已超支', value: fmtFull(-rem), tone: 'exp', sep: true });
          } else {
            const near = spent / budget >= 0.85;
            rows.push({ dot: near ? 'warn' : 'inc', label: '预算剩余', value: fmtFull(rem), tone: near ? 'warn' : 'inc', sep: true });
          }
        }
        hotHtml = tipHtml(`${monthNum}月${idx + 1}日`, rows);
      }
      return { html: hotHtml, pick: { type: 'day', day: hotIdx + 1, month: monthNum, spent: Number(cum[hotIdx]) || 0, budget } };
    }, clear, (opts && opts.onPick) ? ((pick) => opts.onPick(pick)) : null);

    host.innerHTML = '';
    host.appendChild(s);
  }

  window.Charts = { spark, trend, donut, bars, week, pace, money, fmtFull, escapeHtml, hideTip, __debug: trendDebug };
})();
