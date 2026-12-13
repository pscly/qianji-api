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

  function bindGlobalOnce() {
    if (globalBound) return;
    globalBound = true;
    window.addEventListener('blur', hideTip);
    window.addEventListener('resize', hideTip, { passive: true });
    window.addEventListener('scroll', hideTip, { capture: true, passive: true });
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) hideTip();
    });
    document.addEventListener('pointerdown', (e) => {
      if (activeSvg && !activeSvg.contains(e.target)) hideTip();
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

  function resetHostTip(host) {
    if (activeSvg && host && host.contains(activeSvg)) hideTip();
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
    const width = Math.max(host.clientWidth || 240, 120);
    const height = o.height || 64;
    const series = (values || []).map((v) => Number(v) || 0);
    if (series.length < 2) return empty(host);
    const labels = Array.isArray(o.labels) ? o.labels : null;
    const pad = 6;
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
    const halo = el('circle', { cx: 0, cy: 0, r: '6', class: 'chart-dot-halo' }, guide);
    const dot = el('circle', { cx: 0, cy: 0, r: '3', class: 'chart-dot' }, guide);

    const hit = el('rect', {
      x: 0, y: 0, width, height, fill: 'transparent', class: 'chart-hit',
    }, s);

    let hotIdx = -1;
    let hotHtml = '';
    const clear = () => {
      if (hotIdx === -1) return;
      hotIdx = -1;
      hotHtml = '';
      guide.classList.remove('is-show');
      lastDot.classList.remove('is-dim');
    };

    bindInteractive(s, hit, (e) => {
      const p = svgPoint(s, e, width, height);
      if (!p) return null;
      const t = (p.x - pad) / Math.max(1, width - pad * 2);
      const idx = Math.max(0, Math.min(series.length - 1, Math.round(t * (series.length - 1))));
      if (idx !== hotIdx) {
        hotIdx = idx;
        const px = pts[idx][0].toFixed(1);
        const py = pts[idx][1].toFixed(1);
        halo.setAttribute('cx', px);
        halo.setAttribute('cy', py);
        dot.setAttribute('cx', px);
        dot.setAttribute('cy', py);
        guide.classList.add('is-show');
        lastDot.classList.add('is-dim');
        const label = labels && labels[idx] != null && String(labels[idx]) !== ''
          ? String(labels[idx])
          : `第 ${idx + 1} 个点`;
        hotHtml = tipHtml(label, [{ dot: 'accent', label: unit === '$' ? '消耗' : '金额', value: fmtFull(series[idx], false, unit) }]);
      }
      const lbl = labels && labels[idx] != null ? String(labels[idx]) : `第 ${idx + 1} 个点`;
      return { html: hotHtml, pick: { type: 'point', index: idx, label: lbl, value: series[idx] } };
    }, clear, (opts && opts.onPick) ? ((pick) => opts.onPick(pick)) : null);

    host.innerHTML = '';
    host.appendChild(s);
  }

  /* 月度分组柱状图：支出 / 收入 */
  function trend(host, items, opts) {
    if (!host) return;
    resetHostTip(host);
    if (!items || !items.length) return empty(host);
    const width = Math.max(host.clientWidth || 520, 280);
    const height = (opts && opts.height) || 220;
    const padL = 34, padR = 8, padT = 14, padB = 24;
    const innerW = width - padL - padR;
    const innerH = height - padT - padB;
    const max = Math.max(1, ...items.map((d) => Math.max(Number(d.expense) || 0, Number(d.income) || 0)));
    const step = innerW / items.length;
    const barW = Math.min(13, step * 0.3);
    const last = items[items.length - 1] || {};
    const lastExp = (Number(last.expense) || 0).toFixed(2);
    const lastInc = (Number(last.income) || 0).toFixed(2);
    const aria = last.month
      ? `近 ${items.length} 个月收支趋势，${last.month} 支出 ${lastExp} 元、收入 ${lastInc} 元`
      : `近 ${items.length} 个月收支趋势`;
    const s = svg(width, height, aria);
    for (let i = 0; i <= 3; i++) {
      const y = padT + (innerH * i) / 3;
      el('line', { x1: padL, y1: y, x2: width - padR, y2: y, stroke: css('--line', '#242a33'), 'stroke-width': '1' }, s);
      const t = el('text', { x: 4, y: y + 4, fill: css('--muted', '#8b94a3'), 'font-size': '10' }, s);
      t.textContent = money(max * (1 - i / 3));
    }
    const cols = [];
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
      const labelGap = Math.max(1, Math.ceil(items.length / Math.max(2, Math.floor(innerW / 46))));
      const showLabel = i % labelGap === 0 || i === items.length - 1;
      const label = el('text', {
        x: cx, y: height - 6, 'text-anchor': 'middle',
        fill: css('--muted', '#8b94a3'), 'font-size': '10', class: 'chart-x',
        opacity: showLabel ? '1' : '0',
      }, s);
      label.textContent = d.label != null ? String(d.label) : String(d.month || '').slice(2).replace('-', '/');
      cols.push({ bars, label, showLabel });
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
        c.bars.forEach((b) => b.classList.remove('is-hot', 'is-dim'));
        c.label.classList.remove('is-hot');
      });
    };

    bindInteractive(s, hits, (e) => {
      const p = svgPoint(s, e, width, height);
      if (!p || p.y > height + 2) return null;
      const idx = Math.max(0, Math.min(items.length - 1, Math.floor((p.x - padL) / step)));
      const d = items[idx] || {};
      const exp = Number(d.expense) || 0;
      const inc = Number(d.income) || 0;
      const net = inc - exp;
      if (idx !== hotIdx) {
        hotIdx = idx;
        cols.forEach((c, j) => {
          const hot = j === idx;
          c.bars.forEach((b) => {
            b.classList.toggle('is-hot', hot);
            b.classList.toggle('is-dim', !hot);
          });
          c.label.classList.toggle('is-hot', hot);
          c.label.setAttribute('opacity', hot || c.showLabel ? '1' : '0');
        });
        const netTone = net > 0.00005 ? 'inc' : net < -0.00005 ? 'exp' : '';
        const netDot = net > 0.00005 ? 'inc' : net < -0.00005 ? 'exp' : 'muted';
        hotHtml = tipHtml(String(d.title || d.month || ''), [
          { dot: 'exp', label: '支出', value: fmtFull(exp) },
          { dot: 'inc', label: '收入', value: fmtFull(inc) },
          { dot: netDot, label: '结余', value: fmtFull(net, true), tone: netTone, sep: true },
        ]);
      }
      return { html: hotHtml, pick: { type: 'range', month: d.month, label: d.label || d.month, since: d.since, until: d.until, expense: exp, income: inc, net } };
    }, clear, (opts && opts.onPick) ? ((pick) => opts.onPick(pick)) : null);

    host.innerHTML = '';
    host.appendChild(s);
  }

  /* 环形图 */
  function donut(host, items, opts) {
    if (!host) return;
    resetHostTip(host);
    if (!items || !items.length) return empty(host);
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
    const hit = el('g', { class: 'chart-hit chart-hit-donut' }, s);
    el('rect', { x: 0, y: 0, width: size, height: size, fill: 'transparent' }, hit);
    el('circle', {
      cx: c, cy: c, r, fill: 'none', stroke: 'transparent',
      'stroke-width': stroke + 10, class: 'chart-hit-ring',
    }, hit);

    let hotIdx = -1;
    let hotHtml = '';
    let hotPick = null;
    const clear = () => {
      if (hotIdx === -1) return;
      hotIdx = -1;
      hotHtml = '';
      hotPick = null;
      slices.forEach((sl) => sl.arc.classList.remove('is-hot', 'is-dim', 'is-picked'));
    };

    bindInteractive(s, hit, (e) => {
      if (rawTotal <= 0) return null;
      const p = svgPoint(s, e, size, size);
      if (!p) return null;
      const dx = p.x - c;
      const dy = p.y - c;
      const dist = Math.hypot(dx, dy);
      const inRing = dist >= r - stroke / 2 - 5 && dist <= r + stroke / 2 + 5;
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
          hotPick = { type: 'total', total: rawTotal, count: items.length, top: top.name || '' };
          slices.forEach((sl) => sl.arc.classList.remove('is-hot', 'is-dim'));
          hotHtml = tipHtml('本月合计', [
            { dot: 'accent', label: '支出', value: fmtFull(rawTotal) },
            { label: '分类', value: `${items.length} 项` },
            { label: '最高', value: `${top.name || '未分类'} ${topPct}%` },
          ], css('--accent', '#6ee7b7'));
        }
        return { html: hotHtml, pick: hotPick };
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
      }
      return { html: hotHtml, pick: hotPick };
    }, clear, (opts && opts.onPick) ? ((pick) => opts.onPick(pick)) : null);

    host.innerHTML = '';
    host.appendChild(s);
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

  window.Charts = { spark, trend, donut, bars, week, pace, money, fmtFull, escapeHtml, hideTip };
})();
