/* 星海 · 无限暖暖 助手前端 — 无依赖原生 JS。
 *
 * 设计原则：
 *   - 用户看到的是「今日进度 / 开始助手 / 星图 / 足迹」，不看到文件路径、任务 ID、
 *     坐标系、参数名这些开发细节。
 *   - 数据全部来自 /api/snapshot 与 /api/tasks，不编造任何数值。
 *   - 开发信息收进「设置 → 详细信息」折叠区。
 */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  snap: null,
  taskInfo: null,
  view: 'today',
  layer: 'all',
  zoom: 1,
  pan: { x: 0, y: 0 },
  img: null,
  hover: null,
  pollTimer: null,
  lastFocus: null,
};

/* ---------------- 工具 ---------------- */

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function relTime(seconds) {
  if (seconds == null || Number.isNaN(seconds)) return '';
  if (seconds < 45) return '刚刚';
  if (seconds < 3600) return `${Math.round(seconds / 60)} 分钟前`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} 小时前`;
  return `${Math.round(seconds / 86400)} 天前`;
}

function clockOf(iso) {
  if (!iso) return '';
  const m = /T(\d{2}:\d{2})/.exec(iso);
  return m ? m[1] : '';
}

function dayOf(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return `${d.getMonth() + 1}月${d.getDate()}日 ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

function toast(message, tone) {
  const el = document.createElement('div');
  el.className = 'toast';
  if (tone) el.dataset.tone = tone;
  el.textContent = message;
  $('#toasts').appendChild(el);
  setTimeout(() => {
    el.style.transition = 'opacity .3s, transform .3s';
    el.style.opacity = '0';
    el.style.transform = 'translateY(10px)';
    setTimeout(() => el.remove(), 320);
  }, 3000);
}

/* 数字滚动：让进度变化被看见，而不是静默替换 */
function countTo(el, target, duration = 900) {
  if (!el) return;
  const start = Number(el.dataset.v || 0);
  const from = Number.isFinite(start) ? start : 0;
  const to = Number(target);
  if (!Number.isFinite(to)) { el.textContent = '—'; return; }
  if (from === to) { el.textContent = String(to); el.dataset.v = to; return; }
  const t0 = performance.now();
  const step = (now) => {
    const k = Math.min(1, (now - t0) / duration);
    const eased = 1 - Math.pow(1 - k, 3);
    el.textContent = String(Math.round(from + (to - from) * eased));
    if (k < 1) requestAnimationFrame(step);
    else el.dataset.v = to;
  };
  requestAnimationFrame(step);
}

const emptyBlock = (title, desc, icon = 'star') => `
  <div class="empty">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      ${icon === 'star'
        ? '<path d="M12 2.5l2.6 6.3L21 11l-6.4 2.7L12 20l-2.6-6.3L3 11l6.4-2.7z"/>'
        : icon === 'leaf'
          ? '<path d="M12 21c-4.5-3-7-6.4-7-10.2A7 7 0 0112 3a7 7 0 017 7.8c0 3.8-2.5 7.2-7 10.2z"/><path d="M12 21v-9"/>'
          : '<circle cx="12" cy="12" r="9"/><path d="M12 8v4M12 16h.01"/>'}
    </svg>
    <strong>${esc(title)}</strong>
    <p>${esc(desc)}</p>
  </div>`;

/* ---------------- 用户语言映射：把开发术语翻译成人话 ---------------- */

const ACTION_WORD = {
  warp: '传送',
  collect: '采集',
  photo: '拍照',
  place: '摆放',
  summon: '召唤',
  claim: '领奖',
  '': '途经',
};

const STATE_WORD = {
  idle: '待命', running: '进行中', succeeded: '已完成',
  failed: '没成功', cancelled: '已中止', queued: '排队中',
};

const TASK_WORD = {
  'tasks.daily.Task': { name: '清理今日日常', desc: '把今天的日常事务一次做完：星海拾光、挖掘、拍照、换泡泡、领心愿奖励。', cta: '开始清理' },
  'tasks.starlight.Task': { name: '星海拾光', desc: '读取六张任务卡并领取已解锁的奖励，不消耗体力。', cta: '开始拾光' },
  'tasks.stardust.Task': { name: '查看采集进度', desc: '打开星海地图看一眼今天收集了多少，不做任何操作。', cta: '查看进度' },
  'tasks.stardust_route.Task': { name: '采集星光微尘', desc: '跟着当天的指引把星光微尘收满。', cta: '开始采集' },
  'tasks.route_runner.RouteRunner': { name: '按路线跑图', desc: '沿星图上的路线走一遍，沿途拾取。', cta: '开始跑图' },
  'tasks.story.StoryRun': { name: '推进剧情', desc: '把当前对话一路推进到需要你操作的地方。', cta: '开始推进' },
  'tasks.calibrate.CalibrateMap': { name: '校准星图', desc: '重新识别星图上的传送点位置。', cta: '开始校准' },
  'tasks.story.StoryTrigger': { name: '剧情自动推进', desc: '在后台待命，出现对话时自动点掉。', cta: '开启' },
};

function taskWord(id) {
  return TASK_WORD[id] || { name: id.split('.').pop(), desc: '', cta: '开始' };
}

/* ---------------- 视图切换 ---------------- */

const VIEW_TITLE = {
  today: '今日', map: '星图', records: '足迹', settings: '设置',
};
const VIEW_SUB = {
  today: '星海', map: '星海', records: '星海', settings: '星海',
};

function switchView(view) {
  state.view = view;
  $$('.tab').forEach((b) => {
    if (b.dataset.view === view) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
  });
  $$('.view').forEach((v) => { v.hidden = v.id !== `view-${view}`; });
  $('#viewTitle').textContent = VIEW_TITLE[view] || '';
  if (view === 'map') {
    requestAnimationFrame(() => { drawMap(); });
  }
}

/* ---------------- 星图画布 ---------------- */

const ROUTE_COLORS = {
  P1: '#F2C572', P2: '#C9A6FF', P3: '#8FB8FF', P4: '#6FE3D2',
  P5: '#FFB86B', P6: '#FF9EC4', P7: '#B9E36F', P8: '#9FE8FF',
};

function keyOf(route) {
  const m = /^(P\d+)/.exec(route.name || '');
  return m ? m[1] : route.file.replace('.json', '');
}

function routeTitle(route) {
  // 路线名形如 "P1 1 无界枢纽" / "P2 2 繁星之滨（1）三角到纸鹤区域"，
  // 去掉分P编号与括注，只留用户认得的区域名。
  let name = route.name || '';
  name = name.replace(/^P\d+\s*\d*\s*/, '');
  name = name.replace(/[（(]\s*\d+\s*[)）]/g, '');
  name = name.replace(/[（(][^)）]*[)）]/g, '');
  name = name.replace(/^[\s·・\-—]+/, '').trim();
  return name || route.region || route.station || route.file;
}

function routeVisible(route) {
  return state.layer === 'all' || keyOf(route) === state.layer;
}

function loadMapImage(snap) {
  const url = snap?.map?.url;
  const wrap = $('#mapWrap');
  if (wrap && snap.map?.width && snap.map?.height) {
    wrap.style.setProperty('--map-aspect', `${snap.map.width} / ${snap.map.height}`);
  }
  if (!url) { state.img = null; drawMap(); return; }
  const img = new Image();
  img.decoding = 'async';
  img.onload = () => { state.img = img; drawMap(); };
  img.onerror = () => { state.img = null; drawMap(); };
  img.src = `${url}?v=${snap.map.width}x${snap.map.height}`;
}

function frameDims() {
  const m = state.snap?.map;
  return { w: m?.width || 960, h: m?.height || 495 };
}

function canvasMetrics() {
  const canvas = $('#mapCanvas');
  const wrap = $('#mapWrap');
  if (!canvas || !wrap) return null;
  const rect = wrap.getBoundingClientRect();
  if (rect.width < 10) return null;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = Math.max(320, Math.round(rect.width));
  const h = Math.max(180, Math.round(rect.height || (w * 495) / 960));
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  return { dpr, w, h };
}

function toScreen(x, y, m) {
  const f = frameDims();
  const sx = m.w / f.w, sy = m.h / f.h;
  return [
    (x - f.w / 2) * sx * state.zoom + m.w / 2 + state.pan.x,
    (y - f.h / 2) * sy * state.zoom + m.h / 2 + state.pan.y,
  ];
}

function toFrame(px, py, m) {
  const f = frameDims();
  const sx = m.w / f.w, sy = m.h / f.h;
  return [
    (px - m.w / 2 - state.pan.x) / (sx * state.zoom) + f.w / 2,
    (py - m.h / 2 - state.pan.y) / (sy * state.zoom) + f.h / 2,
  ];
}

function glowLine(ctx, pts, color, width) {
  if (pts.length < 2) return;
  ctx.save();
  ctx.lineJoin = 'round'; ctx.lineCap = 'round';
  // 外发光
  ctx.strokeStyle = color; ctx.globalAlpha = .28; ctx.lineWidth = width + 6;
  ctx.beginPath(); ctx.moveTo(pts[0][0], pts[0][1]);
  for (let i = 1; i < pts.length; i += 1) ctx.lineTo(pts[i][0], pts[i][1]);
  ctx.stroke();
  // 实线
  ctx.globalAlpha = 1; ctx.lineWidth = width;
  ctx.beginPath(); ctx.moveTo(pts[0][0], pts[0][1]);
  for (let i = 1; i < pts.length; i += 1) ctx.lineTo(pts[i][0], pts[i][1]);
  ctx.stroke();
  ctx.restore();
}

function sparkle(ctx, x, y, r, color) {
  ctx.save();
  ctx.fillStyle = color;
  ctx.shadowColor = color; ctx.shadowBlur = 14;
  ctx.beginPath();
  for (let i = 0; i < 8; i += 1) {
    const a = (Math.PI / 4) * i - Math.PI / 2;
    const rr = i % 2 === 0 ? r : r * 0.4;
    const px = x + Math.cos(a) * rr, py = y + Math.sin(a) * rr;
    if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
  }
  ctx.closePath(); ctx.fill();
  ctx.restore();
}

function drawMap() {
  const m = canvasMetrics();
  if (!m) return;
  const canvas = $('#mapCanvas');
  const ctx = canvas.getContext('2d');
  ctx.setTransform(m.dpr, 0, 0, m.dpr, 0, 0);
  ctx.clearRect(0, 0, m.w, m.h);

  const f = frameDims();
  if (state.img) {
    const [x0, y0] = toScreen(0, 0, m);
    const [x1, y1] = toScreen(f.w, f.h, m);
    ctx.save();
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(state.img, x0, y0, x1 - x0, y1 - y0);
    ctx.restore();
    // 轻微压暗，让路线更突出
    ctx.fillStyle = 'rgba(10,9,18,.18)';
    ctx.fillRect(0, 0, m.w, m.h);
  } else {
    ctx.fillStyle = '#07060E';
    ctx.fillRect(0, 0, m.w, m.h);
    ctx.fillStyle = '#8E86AC';
    ctx.font = '14px system-ui, sans-serif';
    ctx.fillText('星图还在准备中', 18, 30);
  }

  const snap = state.snap;
  if (!snap) return;
  const routes = (snap.routes || []).filter(routeVisible);
  const active = state.layer !== 'all';

  // 路线
  routes.forEach((route) => {
    const key = keyOf(route);
    const color = ROUTE_COLORS[key] || '#C9A6FF';
    const pts = (route.waypoints || []).map(([x, y]) => toScreen(x, y, m));
    glowLine(ctx, pts, color, active ? 3.2 : 2.2);
    pts.forEach(([x, y], i) => {
      ctx.save();
      ctx.fillStyle = color;
      ctx.globalAlpha = active ? 1 : .8;
      ctx.beginPath();
      ctx.arc(x, y, i === 0 ? 4.6 : 2.6, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    });
  });

  // 地标
  routes.forEach((route) => {
    (route.markers || []).forEach((mk) => {
      if (!mk.at) return;
      const [x, y] = toScreen(mk.at[0], mk.at[1], m);
      if (mk.action === 'warp') {
        sparkle(ctx, x, y, 8, '#F2C572');
      } else {
        ctx.save();
        ctx.strokeStyle = '#C9A6FF'; ctx.lineWidth = 2;
        ctx.shadowColor = '#C9A6FF'; ctx.shadowBlur = 8;
        ctx.beginPath(); ctx.arc(x, y, 5.5, 0, Math.PI * 2); ctx.stroke();
        ctx.restore();
      }
      if (state.hover === `${route.file}|${mk.label}`) {
        ctx.save();
        ctx.font = '600 12px system-ui, sans-serif';
        const text = mk.label || ACTION_WORD[mk.action] || '';
        const w = ctx.measureText(text).width + 16;
        const bx = Math.min(m.w - w - 8, x + 12);
        const by = Math.max(24, y - 10);
        ctx.fillStyle = 'rgba(14,12,28,.9)';
        ctx.beginPath(); ctx.roundRect(bx, by - 16, w, 22, 11); ctx.fill();
        ctx.strokeStyle = 'rgba(201,166,255,.45)'; ctx.lineWidth = 1; ctx.stroke();
        ctx.fillStyle = '#F6F1FF';
        ctx.fillText(text, bx + 8, by);
        ctx.restore();
      }
    });
  });

  // 传送点
  const stations = snap.stations?.absolute || {};
  Object.entries(stations).forEach(([, at]) => {
    if (!Array.isArray(at) || at.length < 2) return;
    const [x, y] = toScreen(at[0], at[1], m);
    sparkle(ctx, x, y, 9, '#F2C572');
  });
}

function setLayer(layer) {
  state.layer = layer;
  $$('#routeChips .chip').forEach((b) => {
    b.setAttribute('aria-selected', String(b.dataset.layer === layer));
  });
  renderRouteDetail();
  drawMap();
}

function zoomBy(factor, anchor) {
  const m = canvasMetrics();
  if (!m) return;
  const next = Math.min(4, Math.max(1, state.zoom * factor));
  if (Math.abs(next - state.zoom) < .0001) return;
  if (anchor) {
    const [fx, fy] = toFrame(anchor[0], anchor[1], m);
    state.zoom = next;
    const [nx, ny] = toScreen(fx, fy, m);
    state.pan.x += anchor[0] - nx;
    state.pan.y += anchor[1] - ny;
  } else {
    state.zoom = next;
  }
  if (state.zoom === 1) state.pan = { x: 0, y: 0 };
  drawMap();
}

function bindMap() {
  const canvas = $('#mapCanvas');
  if (!canvas) return;
  let dragging = false;
  let origin = null;

  canvas.addEventListener('pointerdown', (e) => {
    if (state.zoom <= 1) return;
    dragging = true;
    canvas.dataset.drag = 'true';
    origin = { x: e.offsetX - state.pan.x, y: e.offsetY - state.pan.y };
    canvas.setPointerCapture(e.pointerId);
  });

  canvas.addEventListener('pointermove', (e) => {
    const m = canvasMetrics();
    if (dragging && origin) {
      state.pan = { x: e.offsetX - origin.x, y: e.offsetY - origin.y };
      drawMap();
      return;
    }
    if (!m) return;
    const [fx, fy] = toFrame(e.offsetX, e.offsetY, m);
    let found = null;
    (state.snap?.routes || []).filter(routeVisible).forEach((route) => {
      (route.markers || []).forEach((mk) => {
        if (!mk.at) return;
        if (Math.hypot(mk.at[0] - fx, mk.at[1] - fy) < 9) found = `${route.file}|${mk.label}`;
      });
    });
    if (found !== state.hover) {
      state.hover = found;
      drawMap();
      const tip = $('#mapTip');
      if (!tip) return;
      if (found) {
        const [file, label] = found.split('|');
        const route = (state.snap?.routes || []).find((r) => r.file === file);
        const mk = (route?.markers || []).find((x) => x.label === label);
        tip.hidden = false;
        tip.innerHTML = `<strong>${esc(label || ACTION_WORD[mk?.action] || '路标')}</strong>${esc(mk?.hint || '')}`;
      } else {
        tip.hidden = true;
      }
    }
  });

  const stop = () => { dragging = false; origin = null; delete canvas.dataset.drag; };
  canvas.addEventListener('pointerup', stop);
  canvas.addEventListener('pointercancel', stop);
  canvas.addEventListener('wheel', (e) => {
    e.preventDefault();
    zoomBy(e.deltaY < 0 ? 1.14 : 1 / 1.14, [e.offsetX, e.offsetY]);
  }, { passive: false });
}

/* ---------------- 渲染：星图侧栏 ---------------- */

function renderRouteChips(snap) {
  const box = $('#routeChips');
  if (!box) return;
  const routes = snap.routes || [];
  const chips = [
    `<button class="chip" data-layer="all" role="tab"
             aria-selected="${state.layer === 'all'}">全部</button>`,
    ...routes.map((r) => {
      const key = keyOf(r);
      return `<button class="chip" data-layer="${esc(key)}" role="tab"
                      aria-selected="${state.layer === key}">${esc(key)}</button>`;
    }),
  ];
  box.innerHTML = chips.join('');
  $$('#routeChips .chip').forEach((b) => {
    b.addEventListener('click', () => setLayer(b.dataset.layer));
  });
}

function renderRouteDetail() {
  const box = $('#routeDetail');
  if (!box) return;
  const snap = state.snap;
  if (!snap) { box.innerHTML = '<div class="skeleton" style="width:70%"></div>'; return; }

  if (state.layer === 'all') {
    const routes = snap.routes || [];
    box.innerHTML = routes.length
      ? `<div class="list">${routes.map((r) => {
          const key = keyOf(r);
          const color = ROUTE_COLORS[key] || '#C9A6FF';
          return `
            <div class="item clickable" data-key="${esc(key)}" tabindex="0" role="button">
              <span class="icon-chip" style="background:${color}22;color:${color}">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"
                     stroke-linecap="round" stroke-linejoin="round"><path d="M5 19L19 5M19 5H9M19 5v10"/></svg>
              </span>
              <div class="item-main">
                <div class="item-title">${esc(routeTitle(r))}</div>
                <div class="item-sub">从 ${esc(r.station || '最近传送点')} 出发</div>
              </div>
              <div class="item-side">
                <span class="pill" data-tone="${r.status === 'uncalibrated' ? 'bad' : 'teal'}">
                  ${r.status === 'uncalibrated' ? '待校准' : '可用'}
                </span>
              </div>
            </div>`;
        }).join('')}</div>`
      : emptyBlock('还没有路线', '路线准备好后会自动出现在这里。');
    $$('#routeDetail .item.clickable').forEach((el) => {
      const go = () => setLayer(el.dataset.key);
      el.addEventListener('click', go);
      el.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); }
      });
    });
    return;
  }

  const route = (snap.routes || []).find((r) => keyOf(r) === state.layer);
  if (!route) { box.innerHTML = emptyBlock('这条路线还没有内容', '稍后再来看看。'); return; }
  const key = keyOf(route);
  const color = ROUTE_COLORS[key] || '#C9A6FF';

  box.innerHTML = `
    <div style="margin-bottom:14px">
      <div class="num" style="font-size:12px;color:${color};letter-spacing:.12em">${esc(key)}</div>
      <div style="font-size:18px;font-weight:600;margin:2px 0 4px">${esc(routeTitle(route))}</div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <span class="pill">从 ${esc(route.station || '最近传送点')} 出发</span>
        ${route.duration_seconds ? `<span class="pill">约 ${Math.round(route.duration_seconds / 60)} 分钟</span>` : ''}
        ${route.jump ? '<span class="pill" data-tone="violet">需要跳跃</span>' : ''}
        ${route.collect ? '<span class="pill" data-tone="teal">沿途采集</span>' : ''}
      </div>
    </div>
    ${route.markers?.length ? `<ul class="steps">${route.markers.map((mk) => `
      <li class="step" data-action="${esc(mk.action)}">
        <i class="step-dot"></i>
        <div>
          <strong>${esc(mk.label || ACTION_WORD[mk.action] || '路标')}</strong>
          ${mk.hint ? `<p>${esc(mk.hint)}</p>` : ''}
        </div>
      </li>`).join('')}</ul>` : '<p class="item-sub">这条路线没有特别的路标。</p>'}
    <button class="btn" id="btnBackAll" style="margin-top:16px;width:100%;justify-content:center">
      回到全部路线
    </button>`;

  const back = $('#btnBackAll');
  if (back) back.addEventListener('click', () => setLayer('all'));
}

/* ---------------- 渲染：今日 ---------------- */

function renderAction(info) {
  const box = $('#actionBody');
  const badge = $('#statusBadge');
  if (!box) return;

  const st = info?.state || {};
  const status = st.status || 'idle';
  const running = status === 'running';
  const word = STATE_WORD[status] || '待命';

  if (badge) {
    badge.textContent = running ? '进行中' : status === 'succeeded' ? '已完成' : word;
    badge.dataset.tone = running ? 'run' : status === 'failed' ? 'bad'
      : status === 'succeeded' ? 'done' : 'idle';
  }

  // 没准备好时，用一句话说清该做什么
  if (info && !info.plan_task_ready) {
    box.innerHTML = `
      <div class="action">
        <div class="action-text">
          <h2>还差一步就能开始</h2>
          <p>助手需要一次授权才能在后台帮你操作。完成授权后，这里就可以一键开始。</p>
        </div>
      </div>`;
    return;
  }
  if (info && !info.game_running && !running) {
    box.innerHTML = `
      <div class="action">
        <div class="action-text">
          <h2>游戏还没打开</h2>
          <p>启动《无限暖暖》并登录进大世界，助手就能开始帮你清理日常了。</p>
        </div>
      </div>`;
    return;
  }

  const tasks = (info?.tasks || []).filter((t) => t.kind !== 'trigger');
  const main = tasks.find((t) => t.id === 'tasks.daily.Task') || tasks[0];
  const word2 = taskWord(main?.id);

  if (running) {
    box.innerHTML = `
      <div class="action">
        <div class="action-text">
          <h2>正在${esc(word2.name)}</h2>
          <p>${esc(st.started_at ? `从 ${clockOf(st.started_at)} 开始` : '稍等片刻，不要切走游戏窗口')}。完成后这里会告诉你结果。</p>
        </div>
        <div class="action-cta">
          <button class="btn btn-stop" id="btnStop">
            <svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2.5"/></svg>
            停下来
          </button>
        </div>
      </div>`;
    const stop = $('#btnStop');
    if (stop) stop.addEventListener('click', stopTask);
    return;
  }

  const lastDone = status === 'succeeded';
  box.innerHTML = `
    <div class="action">
      <div class="action-text">
        <h2>${lastDone ? '今天的日常已经清完了' : `要开始${esc(word2.name)}吗`}</h2>
        <p>${esc(word2.desc || '助手会替你把今天的事务做完。')}</p>
      </div>
      <div class="action-cta">
        <button class="btn btn-primary" id="btnStart">
          <svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5.2v13.6a1 1 0 001.5.86l11-6.8a1 1 0 000-1.72l-11-6.8A1 1 0 008 5.2z"/></svg>
          ${esc(lastDone ? '再做一次' : word2.cta)}
        </button>
      </div>
    </div>`;

  const start = $('#btnStart');
  if (start) {
    start.addEventListener('click', async () => {
      if (!main) return;
      // 会消耗游戏内资源，必须让用户明确知道
      if (main.destructive) {
        const ok = window.confirm(
          `${word2.name}会消耗游戏里的体力，而且无法撤销。\n\n${word2.desc}\n\n确定现在开始吗？`);
        if (!ok) return;
      }
      await startTask(main.id);
    });
  }
}

function renderScore(snap) {
  const box = $('#scoreBody');
  const val = $('#scoreVal');
  if (!box) return;
  const data = snap.collection;
  if (!data || data.score == null) {
    if (val) val.textContent = '—';
    box.innerHTML = `<p class="item-sub">运行一次「星海拾光」后，这里会显示今天的积分。</p>`;
    return;
  }
  const target = data.target ?? 500;
  const pct = Math.max(0, Math.min(100, (data.score / target) * 100));
  const claimed = (data.rewards || []).filter((r) => r === 'claimed').length;

  if (val) {
    val.innerHTML = `<span id="scoreNum" data-v="0">0</span><span style="font-size:13px;color:var(--fg-mute)"> / ${esc(target)}</span>`;
    countTo($('#scoreNum'), data.score);
  }
  box.innerHTML = `
    <div class="score-wrap">
      <div class="score-track" role="progressbar"
           aria-valuenow="${esc(data.score)}" aria-valuemin="0" aria-valuemax="${esc(target)}"
           aria-label="星海拾光积分 ${esc(data.score)} / ${esc(target)}">
        <div class="score-fill" style="width:${pct.toFixed(1)}%"></div>
      </div>
      <div class="score-foot">
        <span class="pill" data-tone="${claimed >= 5 ? 'teal' : 'violet'}">已领奖励 ${claimed}/5</span>
        ${data.refresh ? `<span class="pill">${esc(data.refresh)}</span>` : ''}
        <span class="pill">${esc(relTime(data.age_seconds) || '刚刚')}</span>
      </div>
    </div>`;
}

function renderCounts(snap) {
  const box = $('#countsBody');
  if (!box) return;
  const counts = snap.collection?.counts || null;
  const rows = [
    ['星之魄', counts?.['星之魄'], 3],
    ['星光结晶', counts?.['星光结晶'], 30],
    ['星光微尘', counts?.['星光微尘'], 100],
  ];
  const hasAny = rows.some(([, v]) => v != null);
  if (!hasAny) {
    box.innerHTML = `<p class="item-sub">还没有今天的采集记录。运行一次「查看采集进度」就会出现在这里。</p>`;
    return;
  }
  box.innerHTML = rows.map(([name, value, max]) => {
    const has = value != null;
    const pct = has ? Math.min(100, (value / max) * 100) : 0;
    const done = has && value >= max;
    return `
      <div class="bar-row">
        <span class="bar-name">${esc(name)}</span>
        <div class="bar-track" role="progressbar"
             aria-valuenow="${has ? value : 0}" aria-valuemin="0" aria-valuemax="${max}"
             aria-label="${name} ${has ? value : '暂无'} / ${max}">
          <div class="bar-fill" data-kind="${esc(name)}" style="width:${pct.toFixed(1)}%"></div>
        </div>
        <span class="bar-val num" data-kind="${esc(name)}">${has ? `${value}/${max}` : '—'}</span>
      </div>`;
  }).join('') + `<div style="margin-top:10px">${
    rows.filter(([, v, max]) => v != null && v >= max).length === 3
      ? '<span class="pill" data-tone="gold">今天已经收满</span>'
      : `<span class="pill">${esc(relTime(snap.collection?.counts_age_seconds) || '刚刚')}更新</span>`
  }</div>`;
}

function renderWishes(snap) {
  const box = $('#wishBody');
  const note = $('#wishNote');
  if (!box) return;
  const tasks = snap.collection?.tasks || [];
  if (note) note.textContent = tasks.length ? `${tasks.length} 项` : '';
  if (!tasks.length) {
    box.innerHTML = emptyBlock('今天的心愿还没看', '运行「星海拾光」后，这里会列出今天的六张任务卡。', 'leaf');
    return;
  }
  box.innerHTML = `<div class="list">${tasks.map((t) => `
    <div class="item">
      <span class="icon-chip" data-tone="${t.done === true ? 'teal' : 'gold'}">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"
             stroke-linecap="round" stroke-linejoin="round">
          ${t.done === true
            ? '<path d="M5 12.5l4.5 4.5L19 7.5"/>'
            : '<circle cx="12" cy="12" r="8.5"/>'}
        </svg>
      </span>
      <div class="item-main">
        <div class="item-title">${esc(t.name || '还没认出来')}</div>
        <div class="item-sub">${
          t.current != null && t.goal != null ? `进度 ${t.current}/${t.goal}` : '—'
        }</div>
      </div>
      <div class="item-side">
        <span class="pill" data-tone="${t.done === true ? 'teal' : t.done === false ? 'violet' : ''}">
          ${t.points != null ? `${t.points} 分` : '—'}
        </span>
      </div>
    </div>`).join('')}</div>`;
}

/* ---------------- 渲染：足迹 ---------------- */

function renderRuns(snap) {
  const box = $('#runsBody');
  const note = $('#runsNote');
  if (!box) return;
  const runs = snap.runs || [];
  if (note) note.textContent = runs.length ? `${runs.length} 次` : '';
  if (!runs.length) {
    box.innerHTML = emptyBlock('还没有足迹', '助手每跑一次，这里都会留下一条记录。', 'leaf');
    return;
  }
  box.innerHTML = `<div class="list">${runs.slice(0, 12).map((r) => {
    const good = r.state === 'succeeded' || r.state === 'success';
    const bad = r.state === 'failed' || r.state === 'error';
    const running = !good && !bad;
    return `
      <div class="item clickable" data-run="${esc(r.run_id)}" tabindex="0" role="button">
        <span class="icon-chip" data-tone="${good ? 'teal' : bad ? '' : 'gold'}"
              style="${bad ? 'background:rgba(255,122,133,.16);color:var(--danger)' : ''}">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"
               stroke-linecap="round" stroke-linejoin="round">
            ${good ? '<path d="M5 12.5l4.5 4.5L19 7.5"/>'
              : bad ? '<path d="M18 6L6 18M6 6l12 12"/>'
                : '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>'}
          </svg>
        </span>
        <div class="item-main">
          <div class="item-title">${esc(STATE_WORD[r.state] || '已记录')}</div>
          <div class="item-sub">${esc(r.error ? '遇到了一点问题' : dayOf(r.created_at))}</div>
        </div>
        <div class="item-side">
          <span class="pill">${esc(relTime(r.age_seconds) || '刚刚')}</span>
        </div>
      </div>`;
  }).join('')}</div>`;

  $$('#runsBody .item.clickable').forEach((el) => {
    const open = () => openRun(el.dataset.run);
    el.addEventListener('click', open);
    el.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); }
    });
  });
}

function renderDaily(snap) {
  const box = $('#dailyBody');
  const note = $('#dailyNote');
  if (!box) return;
  const daily = snap.daily || [];
  if (note) note.textContent = daily.length ? `${daily.length} 天` : '';
  if (!daily.length) {
    box.innerHTML = emptyBlock('还没有产出', '每完成一天，这里都会留下一份记录。', 'leaf');
    return;
  }
  box.innerHTML = `<div class="list">${daily.slice(0, 12).map((d) => {
    const shots = (d.screenshots || []).length;
    const reports = Object.keys(d.reports || {}).length;
    return `
      <div class="item clickable" data-folder="${esc(d.folder)}" tabindex="0" role="button">
        <span class="icon-chip" data-tone="gold">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"
               stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="5" width="17" height="15" rx="2.5"/><path d="M3.5 10h17M8 3v4M16 3v4"/></svg>
        </span>
        <div class="item-main">
          <div class="item-title">${esc(dayOf(d.mtime) || d.folder)}</div>
          <div class="item-sub">${reports ? `${reports} 份结果` : '没有结果'}${shots ? ` · ${shots} 张截图` : ''}</div>
        </div>
        <div class="item-side">
          <span class="pill">${esc(relTime(d.age_seconds) || '刚刚')}</span>
        </div>
      </div>`;
  }).join('')}</div>`;

  $$('#dailyBody .item.clickable').forEach((el) => {
    const open = () => openDaily(el.dataset.folder, daily);
    el.addEventListener('click', open);
    el.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); }
    });
  });
}

/* ---------------- 渲染：设置 ---------------- */

function renderTaskList(info) {
  const box = $('#taskBody');
  if (!box) return;
  const tasks = info?.tasks || [];
  if (!tasks.length) {
    box.innerHTML = emptyBlock('助手能做的事', '还没有配置任何能力。');
    return;
  }
  box.innerHTML = `<div class="list">${tasks.map((t) => {
    const w = taskWord(t.id);
    return `
      <div class="item">
        <span class="icon-chip" data-tone="${t.destructive ? 'gold' : 'teal'}">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"
               stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg>
        </span>
        <div class="item-main">
          <div class="item-title">${esc(w.name)}</div>
          <div class="item-sub">${esc(w.desc || '')}</div>
        </div>
        <div class="item-side">
          ${t.destructive ? '<span class="pill" data-tone="gold">会消耗体力</span>' : ''}
        </div>
      </div>`;
  }).join('')}</div>`;
}

function renderEnv(snap, info) {
  const box = $('#envBody');
  if (!box) return;
  const game = snap.game || {};
  const running = game.running === true;
  const st = info?.state || {};
  const rows = [
    ['游戏', running ? '已连接' : '未打开', running ? 'teal' : ''],
    ['助手', STATE_WORD[st.status || 'idle'] || '待命',
      st.status === 'running' ? 'violet' : st.status === 'failed' ? 'bad' : 'teal'],
    ['授权', info?.plan_task_ready ? '已就绪' : '还差一步', info?.plan_task_ready ? 'teal' : 'gold'],
  ];
  box.innerHTML = `<div class="list">${rows.map(([k, v, tone]) => `
    <div class="item">
      <div class="item-main"><div class="item-title">${esc(k)}</div></div>
      <div class="item-side"><span class="pill" data-tone="${tone}">${esc(v)}</span></div>
    </div>`).join('')}</div>`;

  const dot = $('#gameDot');
  const note = $('#gameNote');
  if (dot) dot.dataset.tone = running ? 'on' : 'off';
  if (note) note.textContent = running ? '游戏已连接' : '游戏未打开';
}

const PICKUP_WORD = {
  IDLE: '待命',
  ACQUIRING: '搜索目标',
  LOCKED: '已锁定',
  APPROACHING: '逼近中',
  VERIFYING_PICKUP: '确认拾取',
  PICKED: '已拾取',
  ABORTED: '已放弃',
};

const TRIP_WORD = {
  emergency_stop: '快捷键急停（F12/End）',
  console_emergency_stop: '控制台安全急停',
  window_focus_lost: '游戏窗口失焦熔断',
  route_timeout: '路线总超时熔断',
  waypoint_timeout: '单路点超时',
};

function renderV3Status(snap) {
  const box = $('#v3StatusBody');
  const badge = $('#v3SafetyBadge');
  if (!box) return;
  const v3 = snap?.v3_status || {};
  const safety = v3.safety || {};
  const wp = v3.waypoint || {};
  const pick = v3.pickup_isolation || {};
  const cm = v3.camera_motion || {};
  const mo = v3.map_open || {};
  const batch = v3.latest_batch || null;

  const estop = Boolean(safety.emergency_stop_active);
  const tripped = Boolean(safety.tripped || safety.is_global_trip);
  if (badge) {
    if (estop) {
      badge.textContent = '急停已锁定';
      badge.dataset.tone = 'bad';
    } else if (tripped) {
      badge.textContent = '已触发熔断';
      badge.dataset.tone = 'bad';
    } else if (v3.active) {
      badge.textContent = '巡航中';
      badge.dataset.tone = 'run';
    } else {
      badge.textContent = '安全待命';
      badge.dataset.tone = 'done';
    }
  }

  const routeLabel = v3.route ? `${v3.route}${v3.station ? ` · ${v3.station}` : ''}` : '—';
  const wpProgress = wp.total ? `${wp.reached_count ?? 0}/${wp.total}${wp.skipped_count ? `（跳过 ${wp.skipped_count}）` : ''}` : '—';
  const pickState = PICKUP_WORD[String(pick.state || 'IDLE').toUpperCase()] || pick.state || '待命';
  const pickText = pick.attempted ? `${pickState} · 成功 ${pick.succeeded ?? 0}/${pick.attempted}` : pickState;
  const degRate = cm.degraded_rate != null ? `${(Number(cm.degraded_rate) * 100).toFixed(1)}%` : '—';
  const mapOpensText = mo.total_map_opens != null && (v3.route || mo.total_map_opens > 0)
    ? `${mo.total_map_opens} 次${mo.last_reason_zh ? ` · 最近：${mo.last_reason_zh}` : ''}`
    : '—';
  const tripText = tripped
    ? (TRIP_WORD[safety.trip_reason] || safety.trip_reason || '已触发安全熔断')
    : '正常（F12 / End / 控制台急停联动就绪）';
  const snapRel = safety.fault_snapshot_rel;

  box.innerHTML = `
    <div class="v3-grid">
      <div class="v3-metric">
        <span class="v3-k">当前路线</span>
        <strong class="v3-v">${esc(routeLabel)}</strong>
      </div>
      <div class="v3-metric">
        <span class="v3-k">路点进度</span>
        <strong class="v3-v num">${esc(wpProgress)}</strong>
      </div>
      <div class="v3-metric">
        <span class="v3-k">目标锁定 / 隔离</span>
        <strong class="v3-v">${esc(pickText)}</strong>
      </div>
      <div class="v3-metric">
        <span class="v3-k">相机补偿退化率</span>
        <strong class="v3-v num">${esc(degRate)}</strong>
      </div>
      <div class="v3-metric">
        <span class="v3-k">低频开图统计</span>
        <strong class="v3-v">${esc(mapOpensText)}</strong>
      </div>
      <div class="v3-metric">
        <span class="v3-k">安全熔断状态</span>
        <strong class="v3-v" style="${tripped || estop ? 'color:var(--danger)' : ''}">${esc(tripText)}</strong>
      </div>
    </div>
    <div class="v3-actions">
      <div class="v3-links">
        ${snapRel ? `<a class="pill" data-tone="gold" href="/api/file?path=${encodeURIComponent(snapRel)}" target="_blank" rel="noopener">查看最近故障快照</a>` : '<span class="pill">暂无故障快照</span>'}
        ${batch ? `<span class="pill" data-tone="violet">最近批次 ${esc(batch.batch_name || '—')} · 到达率 ${batch.overall_arrival_rate != null ? `${(batch.overall_arrival_rate * 100).toFixed(1)}%` : '—'}</span>` : ''}
      </div>
      <div class="v3-btns">
        <button class="btn btn-stop" id="btnEmergencyStop" type="button">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M9 9l6 6M15 9l-6 6"/></svg>
          安全急停
        </button>
        ${estop ? `<button class="btn" id="btnResetEstop" type="button">解除急停</button>` : ''}
      </div>
    </div>`;

  $('#btnEmergencyStop')?.addEventListener('click', triggerEmergencyStop);
  $('#btnResetEstop')?.addEventListener('click', resetEmergencyStop);
}

function renderV3Params(snap) {
  const box = $('#v3ParamsBody');
  if (!box) return;
  const p = snap?.v3_params;
  if (!p || !p.available) {
    box.innerHTML = '<p class="item-sub">未读取到导航参数配置文件。</p>';
    return;
  }
  const st = p.steering || {};
  const iso = p.pickup_isolation || {};
  const sr = p.safety_and_route || {};
  const mo = p.map_open_policy || {};
  const rows = [
    ['参数版本', p.version || '—'],
    ['转向步进上限（近距 / 赶路）', `${st.max_step_duration ?? '—'}s / ${st.max_nav_step_duration ?? '—'}s`],
    ['行进标定速度', st.px_per_sec != null ? `${st.px_per_sec} px/s` : '—'],
    ['拾取隔离间距 / 稳定帧', `${iso.min_isolation_dist ?? '—'} px / ${iso.min_stable_frames ?? '—'} 帧`],
    ['低频开图冷却 / 最大盲走步数', `${mo.min_cooldown_s ?? '—'}s / ${mo.max_blind_steps ?? '—'} 步`],
    ['低频开图盲走距离 / 到达校验半径', `${mo.max_blind_distance_map_px ?? '—'} / ${mo.arrival_verify_radius_map_px ?? '—'} map px`],
    ['单路点超时 / 路线总超时', `${sr.waypoint_timeout_s ?? '—'}s / ${sr.route_timeout_s ?? '—'}s`],
    ['连续退化 / 卡死熔断阈值', `${sr.max_degraded_steps ?? '—'} 步 / ${sr.max_waypoint_stalled_steps ?? '—'} 步`],
  ];
  box.innerHTML = `<div class="list">${rows.map(([k, v]) => `
    <div class="item">
      <div class="item-main"><div class="item-title">${esc(k)}</div></div>
      <div class="item-side"><span class="pill num">${esc(v)}</span></div>
    </div>`).join('')}</div>`;
}

function renderAbout(snap) {
  const box = $('#aboutBody');
  if (!box) return;
  const env = snap.environment || {};
  box.innerHTML = `<div class="list">
    <div class="item"><div class="item-main"><div class="item-title">版本</div></div>
      <div class="item-side"><span class="pill num">${esc(env.version || '—')}</span></div></div>
    <div class="item"><div class="item-main"><div class="item-title">数据刷新</div></div>
      <div class="item-side"><span class="pill">${esc(clockOf(snap.observed_at) || '—')}</span></div></div>
  </div>`;
}

/* ---------------- 详情侧滑 ---------------- */

function openSheet(title, html) {
  state.lastFocus = document.activeElement;
  $('#sheetTitle').textContent = title;
  $('#sheetBody').innerHTML = html;
  $('#sheet').dataset.open = 'true';
  $('#scrim').dataset.open = 'true';
  $('#sheet').focus();
}

function closeSheet() {
  $('#sheet').dataset.open = 'false';
  $('#scrim').dataset.open = 'false';
  if (state.lastFocus && typeof state.lastFocus.focus === 'function') {
    state.lastFocus.focus();
  }
}

async function openRun(runId) {
  openSheet('运行详情', '<div class="skeleton" style="width:60%"></div>');
  const r = await api(`/api/run/${encodeURIComponent(runId)}`);
  if (!r.ok || !r.data || r.data.error) {
    $('#sheetBody').innerHTML = emptyBlock('看不到这段记录', '这条记录可能已经不在了。', 'info');
    return;
  }
  const d = r.data;
  const shots = d.screenshots || [];
  const log = d.log || '';
  $('#sheetBody').innerHTML = `
    ${shots.length ? `<div class="shots">${shots.slice(0, 12).map((n) => `
      <a class="shot" href="/api/file?path=${encodeURIComponent(`logs/mcp/${runId}/${n}`)}"
         target="_blank" rel="noopener">
        <img loading="lazy" alt="运行截图"
             src="/api/file?path=${encodeURIComponent(`logs/mcp/${runId}/${n}`)}">
      </a>`).join('')}</div>`
      : '<p class="item-sub">这次运行没有留下截图。</p>'}
    ${log ? `<details style="margin-top:18px"><summary style="cursor:pointer;color:var(--fg-mute);font-size:13px">查看完整记录</summary>
      <div class="log" style="margin-top:10px">${esc(log)}</div></details>` : ''}`;
}

function openDaily(folder, daily) {
  const d = daily.find((x) => x.folder === folder);
  if (!d) return;
  const shots = d.screenshots || [];
  const reports = Object.entries(d.reports || {});
  openSheet(dayOf(d.mtime) || '当日产出', `
    ${reports.length ? `<div class="list">${reports.map(([name, data]) => {
      const summary = summarizeReport(name, data);
      return `
        <div class="item">
          <span class="icon-chip" data-tone="gold">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"
                 stroke-linecap="round" stroke-linejoin="round"><path d="M6 4h9l5 5v11a1 1 0 01-1 1H6a1 1 0 01-1-1V5a1 1 0 011-1z"/><path d="M14 4v5h5"/></svg>
          </span>
          <div class="item-main">
            <div class="item-title">${esc(summary.title)}</div>
            <div class="item-sub">${esc(summary.detail)}</div>
          </div>
        </div>`;
    }).join('')}</div>` : '<p class="item-sub">这一天没有留下结果。</p>'}
    ${shots.length ? `<div class="shots" style="margin-top:18px">${shots.slice(0, 12).map((n) => `
      <a class="shot" href="/api/file?path=${encodeURIComponent(`logs/daily/${folder}/${n}`)}"
         target="_blank" rel="noopener">
        <img loading="lazy" alt="当日截图"
             src="/api/file?path=${encodeURIComponent(`logs/daily/${folder}/${n}`)}">
      </a>`).join('')}</div>` : ''}`);
}

/* 把 JSON 报告翻译成一句话，不暴露字段名 */
function summarizeReport(name, data) {
  if (!data || typeof data !== 'object') {
    return { title: '一份记录', detail: '内容读不出来' };
  }
  const title = /starlight|collection/i.test(name) ? '星海拾光'
    : /exchange/i.test(name) ? '体力换泡泡'
      : /route/i.test(name) ? '路线记录'
        : /wishes/i.test(name) ? '心愿奖励'
          : '一份记录';

  const parts = [];
  if (data.score != null) parts.push(`积分 ${data.score}`);
  if (data.energy_spent != null) parts.push(`消耗体力 ${data.energy_spent}`);
  if (data.bubbles_gained != null) parts.push(`获得泡泡 ${data.bubbles_gained}`);
  if (data['星光微尘'] != null) parts.push(`微尘 ${data['星光微尘']}`);
  if (data.status) parts.push(String(data.status));
  return { title, detail: parts.join(' · ') || '已记录' };
}

/* ---------------- 任务控制 ---------------- */

async function api(path, options) {
  const opts = options || {};
  opts.headers = Object.assign({ 'X-Console': '1' }, opts.headers || {});
  const res = await fetch(path, opts);
  let data = {};
  try { data = await res.json(); } catch (e) { data = { error: `HTTP ${res.status}` }; }
  if (!res.ok && !data.error) data.error = `HTTP ${res.status}`;
  return { ok: res.ok, data };
}

async function refreshTasks() {
  const r = await api('/api/tasks');
  if (r.ok) {
    state.taskInfo = r.data;
    renderAction(r.data);
    renderEnv(state.snap || {}, r.data);
    renderTaskList(r.data);
    renderTaskLog(r.data);
  }
  return r.ok;
}

async function startTask(taskId) {
  const r = await api('/api/tasks/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ task_id: taskId }),
  });
  toast(r.data.message || (r.ok ? '已经开始' : '没能开始'), r.ok ? 'good' : 'bad');
  await refreshTasks();
  startPolling();
}

async function stopTask() {
  const r = await api('/api/tasks/stop', { method: 'POST' });
  toast(r.data.message || (r.ok ? '已经停下' : '没停下来'), r.ok ? 'good' : 'bad');
  await refreshAll();
}

async function triggerEmergencyStop() {
  const r = await api('/api/safety/emergency-stop', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ reason: 'console_emergency_stop' }),
  });
  toast(r.data.message || (r.ok ? '安全急停已触发' : '急停触发失败'), r.ok ? 'bad' : 'bad');
  await refreshAll();
}

async function resetEmergencyStop() {
  const r = await api('/api/safety/reset', { method: 'POST' });
  toast(r.data.message || (r.ok ? '已解除急停' : '解除失败'), r.ok ? 'good' : 'bad');
  await refreshAll();
}

function startPolling() {
  stopPolling();
  state.pollTimer = setInterval(async () => {
    const r = await api('/api/tasks/status');
    if (!r.ok) return;
    const status = r.data.state?.status;
    await refreshTasks();
    if (status && status !== 'running') {
      stopPolling();
      if (status === 'succeeded') toast('做完了', 'good');
      else if (status === 'failed') toast('这次没成功，看看足迹里的记录', 'bad');
    }
  }, 2000);
}

function stopPolling() {
  if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = null; }
}

function renderTaskLog(info) {
  const box = $('#taskLog');
  if (!box) return;
  const running = info?.state?.status === 'running';
  const nonce = info?.state?.nonce;
  if (!running || !nonce) {
    box.textContent = info?.state?.error || '助手空闲时这里不会有内容。';
    return;
  }
  api('/api/tasks/status').then((r) => {
    if (r.ok && r.data.log) box.textContent = r.data.log;
  });
}

/* ---------------- 启动 ---------------- */

async function refreshAll() {
  const r = await api('/api/snapshot');
  if (!r.ok) { toast('刷新没成功，稍后再试', 'bad'); return; }
  state.snap = r.data;
  const s = r.data;

  renderScore(s);
  renderCounts(s);
  renderV3Status(s);
  renderWishes(s);
  renderRuns(s);
  renderDaily(s);
  renderRouteChips(s);
  renderRouteDetail();
  renderAbout(s);
  renderV3Params(s);

  const fresh = s.observed_at ? clockOf(s.observed_at) : '';
  const eyebrow = $('#greeting');
  if (eyebrow) eyebrow.textContent = fresh ? `星海 · 更新于 ${fresh}` : '星海';

  if (!state.img && s.map?.url) loadMapImage(s);
  drawMap();
  await refreshTasks();
}

function bindUi() {
  $$('.tab').forEach((b) => {
    b.addEventListener('click', () => switchView(b.dataset.view));
  });
  $('#btnRefresh')?.addEventListener('click', () => {
    toast('正在更新…');
    refreshAll();
  });
  $('#btnCloseSheet')?.addEventListener('click', closeSheet);
  $('#scrim')?.addEventListener('click', closeSheet);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && $('#sheet').dataset.open === 'true') closeSheet();
  });
  $('#btnZoomIn')?.addEventListener('click', () => zoomBy(1.3));
  $('#btnZoomOut')?.addEventListener('click', () => zoomBy(1 / 1.3));
  $('#btnFit')?.addEventListener('click', () => {
    state.zoom = 1; state.pan = { x: 0, y: 0 }; drawMap();
  });
  let resizeTimer = null;
  window.addEventListener('resize', () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => { if (state.view === 'map') drawMap(); }, 120);
  });
  bindMap();
}

window.addEventListener('DOMContentLoaded', () => {
  bindUi();
  refreshAll();
});
