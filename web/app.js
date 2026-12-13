// 真实状态由同源服务提供。?mock=1 或 ?demo=抢卡中 进入本地模拟，Demo 可加 ?dev=1 切换状态。
import { PILL } from './town-data.js';

const $ = (id) => document.getElementById(id);
const query = new URLSearchParams(location.search);
const STAGES = ['查资格', '抢卡', '装环境', '权重', '开界面'];
const STAGE_PERCENT = [5, 15, 38, 55, 93];
const PRESET_LABELS = { official: '官方原版' };
const INTERVALS = [5, 15, 30, 60];
const useMock = query.get('mock') === '1' || query.has('demo');
let mock = null;
const getMock = () => (mock ??= createMock());

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const pad2 = (n) => String(n).padStart(2, '0');
const duration = (s) => { const t = Math.max(0, Math.floor(s)); return `${pad2(Math.floor(t / 60))}:${pad2(t % 60)}`; };
const esc = (s) => String(s).replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));

// ------------------------------------------------------------ 抢卡参数（前端持有）
const CONFIG_KEY = 'h3-console-config';
function loadConfig() {
  const base = { unlimited: !useMock, minutes: 20, interval: 5, preset: 'official' };
  try {
    const saved = JSON.parse(localStorage.getItem(CONFIG_KEY) || 'null');
    if (!saved || typeof saved !== 'object') return base;
    if (typeof saved.unlimited === 'boolean') base.unlimited = saved.unlimited;
    if (Number.isInteger(saved.minutes) && saved.minutes >= 0) base.minutes = saved.minutes;
    if (Number.isInteger(saved.interval) && saved.interval >= 5) base.interval = saved.interval;
    if (Object.hasOwn(PRESET_LABELS, saved.preset)) base.preset = saved.preset;
  } catch { /* 读不到就用默认值 */ }
  return base;
}
const config = loadConfig();
function saveConfig() {
  try { localStorage.setItem(CONFIG_KEY, JSON.stringify(config)); } catch { /* 无痕模式等 */ }
  if (latest) render(latest);
}
const shownConfig = () => ({
  unlimited: config.unlimited, minutes: config.minutes,
  interval: `${config.interval}秒`, preset: PRESET_LABELS[config.preset],
});

// ------------------------------------------------------------ 后端接口
const api = {
  async state() {
    const r = await fetch('api/state', { cache: 'no-store', signal: AbortSignal.timeout(4500) });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const state = await r.json();
    if (!state?.view?.buttons || !Array.isArray(state.logs)) throw new Error('无效的状态响应');
    return { ...state, connected: true };
  },
  async post(path, body = {}) {
    const r = await fetch(path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      signal: AbortSignal.timeout(path === 'api/open' ? 65000 : 5000),
    });
    const result = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(result.error || `HTTP ${r.status}`);
    return result;
  },
};

// ------------------------------------------------------------ 画面刷新
let latest = null, logKey = '', actionPending = false, stateRevision = 0;

function render(data) {
  latest = data;
  const view = { ...data.view, config: shownConfig() };
  if (actionPending) view.buttons = {};
  world?.setView(view);
  renderClassic(view, useMock || data.connected);
  const pill = $('pill'), [bg, fg] = PILL[view.state] || PILL['待机'];
  if (pill.dataset.state !== view.state) pill.textContent = pill.dataset.state = view.state;
  pill.style.setProperty('--pb', bg); pill.style.setProperty('--pf', fg);
  renderLogs(data.logs || []);
  document.querySelectorAll('#dev button').forEach((b) => b.classList.toggle('on', b.dataset.state === view.state));
}

function renderClassic(view, connected) {
  const stage = view.state === '运行中' ? STAGES.length : view.stage || 0;
  for (const [index, step] of [...$('classic-steps').children].entries()) {
    const current = index + 1 === stage;
    step.classList.toggle('done', index + 1 < stage);
    if (current) step.setAttribute('aria-current', 'step');
    else step.removeAttribute('aria-current');
  }
  $('classic-progress').value = view.progress || 0;
  $('classic-qualifications').textContent = view.qualifications || '';
  $('classic-telemetry').textContent = view.telemetry || '';
  $('classic-notice').textContent = view.notice || '';
  $('config-pop').querySelector('fieldset').disabled = !connected;
  for (const button of $('classic-actions').children) {
    button.disabled = !view.buttons[button.dataset.action];
  }
}

function renderLogs(lines) {
  const key = lines.join('\n');
  if (key === logKey) return;
  logKey = key;
  const box = $('log');
  box.innerHTML = lines.map((l) => esc(l).replace(/^\[[^\]]*\]/, (m) => `<span class="ts">${m}</span>`)).join('\n');
  box.scrollTop = box.scrollHeight;
}

let toastEl, toastTimer;
function toast(message) {
  toastEl ??= document.body.appendChild(Object.assign(document.createElement('div'), { id: 'toast' }));
  toastEl.textContent = message; toastEl.style.opacity = '1';
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toastEl.style.opacity = '0'; }, 2800);
}

// ------------------------------------------------------------ 参数弹窗
function fillSelect(el, values, current, label = (v) => v) {
  const list = values.includes(current) ? values : [...values, current];
  el.replaceChildren(...list.map((v) => new Option(label(v), v, false, v === current)));
}

function syncConfigForm() {
  $('cfg-unlimited').checked = config.unlimited;
  $('cfg-minutes').value = config.minutes; $('cfg-minutes').disabled = config.unlimited;
  fillSelect($('cfg-interval'), INTERVALS.map(String), String(config.interval), (v) => `${v}秒`);
  fillSelect($('cfg-preset'), Object.keys(PRESET_LABELS), config.preset, (k) => PRESET_LABELS[k]);
}

function openConfig(anchor) {
  if (!useMock && !latest?.connected) return;
  syncConfigForm();
  const pop = $('config-pop'), r = anchor.getBoundingClientRect();
  pop.hidden = false;
  const w = pop.offsetWidth, h = pop.offsetHeight;
  pop.style.left = `${Math.min(Math.max(8, r.left + r.width / 2 - w / 2), innerWidth - w - 8)}px`;
  pop.style.top = `${Math.min(Math.max(8, r.bottom + 10), innerHeight - h - 8)}px`;
}

function bindConfig() {
  const closePop = () => { if ($('classic').hidden) $('config-pop').hidden = true; };
  $('cfg-unlimited').addEventListener('change', (e) => { config.unlimited = e.target.checked; $('cfg-minutes').disabled = config.unlimited; saveConfig(); });
  $('cfg-minutes').addEventListener('change', (e) => {
    const n = Number.parseInt(e.target.value, 10);
    if (!Number.isInteger(n) || n < 0) { toast('请输入非负整数分钟。'); syncConfigForm(); return; }
    config.minutes = n; saveConfig();
  });
  $('cfg-interval').addEventListener('change', (e) => { config.interval = Number.parseInt(e.target.value, 10); saveConfig(); });
  $('cfg-preset').addEventListener('change', (e) => { config.preset = e.target.value; saveConfig(); });
  $('cfg-close').addEventListener('click', closePop);
  addEventListener('keydown', (e) => { if (e.key === 'Escape') closePop(); });
  addEventListener('pointerdown', (e) => {
    const pop = $('config-pop');
    if (!pop.hidden && !pop.contains(e.target) && !e.target.closest?.('.sign--config')) closePop();
  });
}

// ------------------------------------------------------------ 操作
async function onAction(key) {
  if (useMock) { getMock().command(key, config); return; }
  if (actionPending || !latest?.connected || !latest.view.buttons[key]) return;
  const target = latest.view.releaseTarget;
  if (key === 'release' && (!target || !window.confirm(
    `确认释放 ${latest.view.releaseGPU}（${target}）？\nColab 会删除该运行时，未保存的数据会丢失。`
  ))) return;
  let tab;
  if (key === 'open' && !latest.view.desktop) {
    // Reserve the tab during the click so the browser permits navigation after validation.
    tab = window.open('about:blank', '_blank');
    if (!tab) { toast('浏览器拦截了新标签页。'); return; }
    tab.opener = null;
  }
  actionPending = true;
  stateRevision += 1;
  render(latest);
  try {
    if (key === 'cancel') await api.post('api/cancel');
    else if (key === 'open') {
      const { url } = await api.post('api/open');
      const port = /^http:\/\/127\.0\.0\.1:(\d{1,5})\/$/.exec(url)?.[1];
      if (!(Number(port) >= 1 && Number(port) <= 65535)) throw new Error('入口地址无效。');
      tab?.location.replace(url);
    } else if (['auto', 'l4', 'a100'].includes(key)) await api.post('api/action', { key, config });
    else if (key === 'release') await api.post('api/action', {key, confirmed:true, runtime_id:target});
    else if (['check','upload','reconnect'].includes(key)) await api.post('api/action', {key});
  } catch (err) {
    tab?.close();
    toast(`操作失败：${err.message}`);
  } finally {
    const revision = ++stateRevision;
    await refreshState(revision);
    actionPending = false;
    render(latest);
  }
}

function bindHud() {
  $('reset-view').addEventListener('click', () => world?.resetView());
  if (!useMock || location.hostname === 'preview.h3.invalid') return;
  $('topmost').disabled = false;
  $('topmost').title = '窗口保持在其他程序上面';
  $('topmost').addEventListener('click', () => toast('置顶需要后端控制窗口，当前为本地模拟。'));
  addEventListener('beforeunload', (e) => {
    if (latest?.busy || latest?.grabbing) { e.preventDefault(); e.returnValue = ''; }
  });
}

// Keep one controller and one log. Only the active renderer owns the town DOM.
let world, revision = 0;
const template = $('town').cloneNode(true);
const scenes = new Map();
const preference = useMock ? 'h3_demo_view' : 'h3_console_view';
function initialView() {
  if (useMock && location.hash === '#classic') return '2d';
  if (query.get('pixel') === '1') return 'pixel';
  try {
    const match = document.cookie.split('; ').find(v => v.startsWith(preference + '='));
    const value = match?.split('=')[1];
    if (['pixel','3d'].includes(value)) return value;
  } catch {}
  return '2d';
}

function mountView(mode, renderer) {
  const classic = mode === '2d';
  const scrollTop = $('log').scrollTop;
  if (world) {
    world.visible = false;
    world.setHover(null);
  }
  world = null;
  $('pixel-theme').media = mode === 'pixel' ? 'all' : 'not all';
  if (!classic) {
    const scene = scenes.get(mode) || { node: template.cloneNode(true) };
    if (scene.node !== $('town')) $('town').replaceWith(scene.node);
    scene.node.hidden = false;
    if (!scene.world) {
      scene.world = new renderer.World($('stage'), $('labels'), {onAction, onConfig:openConfig});
      scenes.set(mode,scene);
    } else {
      scene.world.visible = true;
      scene.world.resize?.();
    }
    world = scene.world;
  }
  $('classic').hidden = !classic;
  $('town').hidden = $('reset-view').hidden = classic;
  $('topmost').hidden = classic || !!window.chrome?.webview;
  if (classic) document.querySelector('.classic-heading').append($('hud'));
  else $('town').after($('hud'));
  const pop = $('config-pop');
  $(classic ? 'classic-config' : 'town-config').append(pop);
  pop.hidden = !classic;
  $(classic ? 'classic-log' : 'town-log').append($('terminal'));
  $(classic ? 'classic-status' : 'town-status').append($('pill'));
  $('log').scrollTop = scrollTop;
  for (const toggle of $('view-switch').children) {
    toggle.setAttribute('aria-pressed', String(toggle.dataset.view === mode));
  }
  if (latest) render(latest);
}

async function switchView(mode, remember) {
  const ticket = ++revision;
  const group = $('view-switch');
  group.setAttribute('aria-busy','true');
  try {
    const renderer = mode === 'pixel' ? await import('./pixel.js?v=views3')
      : mode === '3d' ? await import('./scene.js') : null;
    if (ticket !== revision) return;
    mountView(mode,renderer);
    if (remember) {
      try { document.cookie = preference + '=' + mode + '; Max-Age=31536000; Path=/; SameSite=Strict'; } catch {}
    }
  } catch (error) {
    if (ticket !== revision) return;
    console.error(error);
    mountView('2d');
    toast((mode === '3d' ? '3D' : '像素') + ' 视图无法加载，已切回 2D。');
  } finally {
    if (ticket === revision) group.removeAttribute('aria-busy');
  }
}

function bindViews() {
  for (const button of $('view-switch').children) {
    button.addEventListener('click', () => switchView(button.dataset.view,true));
  }
  $('classic-steps').replaceChildren(...STAGES.map((name) => Object.assign(document.createElement('li'), { textContent: name })));
  for (const button of $('classic-actions').children) {
    button.addEventListener('click', () => onAction(button.dataset.action));
  }
  syncConfigForm();
}

function buildDev() {
  const box = $('dev'); box.hidden = false;
  Object.keys(PILL).forEach((name) => {
    const b = document.createElement('button');
    b.textContent = name; b.dataset.state = name;
    b.addEventListener('click', () => getMock().demo(name));
    box.appendChild(b);
  });
}

// ------------------------------------------------------------ 轮询
function disconnected(state, telemetry) {
  return { view: { state, telemetry, buttons: {} }, logs: latest?.logs || [], connected: false };
}

async function refreshState(revision = stateRevision) {
  try {
    const state = await api.state();
    if (revision === stateRevision) render(state);
  } catch {
    if (revision === stateRevision) {
      if ($('classic').hidden) $('config-pop').hidden = true;
      render(disconnected('离线', '无法连接本机启动服务，正在重试…'));
    }
  }
}

async function poll() {
  if (query.has('demo')) getMock().demo(query.get('demo'));
  for (;;) {
    if (useMock) render(getMock().state());
    else await refreshState();
    await sleep(1000);
  }
}

// ------------------------------------------------------------ 本地模拟（口径照搬 h3_comfyui_ui.py）
function statusText(s) {
  if (s.status === 'running' && s.action === 'upload-outputs') return '上传中';
  if (s.status === 'running' && s.action !== 'check') return s.action === 'start' && s.stage_index <= 2 ? '抢卡中' : '部署中';
  return { ready: '运行中', cancelled: '已取消', error: '异常' }[s.status] || '待机';
}

function telemetry(s) {
  const gpu = (s.gpu || '').toUpperCase();
  if (s.status === 'ready') return `${gpu} · ComfyUI ${s.comfyui_version || ''}  ${s.comfyui_url || ''}`.trim();
  if (s.status === 'cancelled') {
    return { PENDING: '已取消。原申请仍未决，记录已保留，可刷新状态。',
      GPU_ALLOCATED: `已取消。${gpu} 已分配，可继续部署，或释放 GPU。` }[s.last_reason] || '等待已取消。';
  }
  if (s.status === 'error') return `${s.stage_label || '操作'}异常 · ${s.last_reason || '请刷新状态'}`;
  if (s.status !== 'running') return s.runtime_id ? '已有 GPU 归属记录，可刷新或重连。' : '选择 GPU 开始。';
  if (s.action === 'upload-outputs') return '正在同步成品到 Google Drive…';
  if (s.stage_index === 2 && s.action === 'start') {
    const parts = [];
    if (s.gpu_mode === 'auto') { parts.push('先L4后A100'); if (gpu) parts.push(`当前 ${gpu}`); }
    parts.push(`第 ${s.attempt || 0} 次`, duration(s.elapsed_sec), s.unlimited ? '不限时' : `剩余 ${duration(s.wait_remaining_sec || 0)}`);
    if (s.next_retry_in_sec) parts.push(`距下次申请 ${s.next_retry_in_sec}s`);
    if (s.last_reason) parts.push(s.last_reason);
    return parts.join(' · ');
  }
  if (s.stage_index === 4) {
    const weight = `权重 ${s.weights_done}/${s.weights_total}`;
    return s.partial_gb == null ? weight : `${weight} · 当前已下载 ${s.partial_gb.toFixed(2)} GB`;
  }
  return s.stage_label || '正在查询资格和运行状态…';
}

function createMock() {
  const m = {
    phase: 'idle', stage: 0, attempt: 0, gpu: null, mode: 'auto', preset: 'official', retry: 5,
    unlimited: false, budgetSec: 1200, startedAt: 0, nextRetryAt: 0, timer: 0,
    weightsTotal: 5, weightsDone: 0, partialGb: null, lastReason: null, notice: '',
    owned: null, eligibility: null, logs: [], cancelling: false, reconnecting: false,
  };
  const now = () => Date.now();
  const elapsed = () => (m.startedAt ? Math.floor((now() - m.startedAt) / 1000) : 0);
  const busy = () => ['grabbing', 'deploying', 'uploading'].includes(m.phase);
  const log = (msg) => {
    const d = new Date();
    m.logs.push(`[${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}] ${msg}`);
    if (m.logs.length > 12) m.logs.shift();
  };
  const go = (phase, stage = m.stage) => { m.phase = phase; m.stage = stage; m.timer = 0; };
  const hex14 = () => Math.random().toString(16).slice(2, 16).padEnd(14, '0');
  const own = (requestId = null) => { m.owned = { runtime_id: `h3-${m.gpu}-${hex14()}`, gpu: m.gpu, request_id: requestId }; };

  function snapshot() {
    const running = busy();
    return {
      status: running ? 'running' : { ready: 'ready', cancelled: 'cancelled', error: 'error' }[m.phase] || 'idle',
      action: m.phase === 'grabbing' ? 'start' : m.phase === 'deploying' ? (m.reconnecting ? 'reconnect' : 'start')
        : m.phase === 'uploading' ? 'upload-outputs' : null,
      stage_index: m.stage, stage_label: m.phase === 'uploading' ? '上传成品' : STAGES[m.stage - 1] || '',
      progress_pct: m.phase === 'ready' ? 100 : STAGE_PERCENT[m.stage - 1] || 0,
      gpu: m.gpu, gpu_mode: m.mode === 'auto' ? 'auto' : m.gpu, attempt: m.attempt, unlimited: m.unlimited,
      elapsed_sec: elapsed(), wait_remaining_sec: m.unlimited ? null : Math.max(0, m.budgetSec - elapsed()),
      next_retry_in_sec: Math.max(0, Math.ceil((m.nextRetryAt - now()) / 1000)), last_reason: m.lastReason,
      weights_done: m.weightsDone, weights_total: m.weightsTotal, partial_gb: m.partialGb,
      runtime_id: m.owned?.runtime_id ?? null, comfyui_version: m.phase === 'ready' ? '0.47.0' : null,
      comfyui_url: m.phase === 'ready' ? 'http://127.0.0.1:18188/' : null,
    };
  }

  function qualifications() {
    let text = 'L4 / A100 资格待查';
    if (m.eligibility) {
      const shape = (list) => (list.includes('highmem') ? '高内存' : list.includes('standard') ? '标准' : '不可申请');
      text = `L4 ${shape(m.eligibility.L4)}   ·   A100 ${shape(m.eligibility.A100)}`;
    }
    if (m.owned) text += `   ·   ${m.owned.gpu.toUpperCase()} ${m.owned.request_id ? '申请待确认' : '已有归属'}`;
    return text;
  }

  function buttons() {
    const b = busy(), url = b ? null : m.phase === 'ready';
    return {
      auto: !b, l4: !b, a100: !b, check: !b,
      cancel: m.phase === 'grabbing' && !m.cancelling,
      open: !!url, reconnect: !b && !!m.owned, upload: !b && !!m.owned && !m.owned.request_id, release: !b && !!m.owned,
    };
  }

  function command(key, cfg) {
    if (busy() && key !== 'cancel') return;
    m.notice = '';
    switch (key) {
      case 'auto': case 'l4': case 'a100':
        m.mode = key; m.gpu = key === 'a100' ? 'a100' : 'l4'; m.attempt = 0; m.lastReason = null;
        m.unlimited = cfg.unlimited; m.budgetSec = cfg.minutes * 60; m.retry = cfg.interval; m.preset = cfg.preset;
        m.weightsTotal = 5; m.weightsDone = 0; m.partialGb = null;
        m.startedAt = now(); m.nextRetryAt = now(); m.reconnecting = false; m.cancelling = false;
        go('grabbing', 1); log('阶段 1/5 · 查资格。');
        break;
      case 'check':
        m.eligibility = { L4: ['highmem', 'standard'], A100: ['standard'] };
        log('阶段 1/5 · 查资格。'); log(`查询完成。账号下运行时 ${m.owned ? 1 : 0} 个。`);
        break;
      case 'cancel':
        if (m.phase === 'grabbing' && !m.cancelling) { m.cancelling = true; m.notice = '正在停止等待并核对本次申请结果…'; }
        break;
      case 'open': if (m.phase === 'ready') m.notice = '已请求在浏览器打开 ComfyUI。'; break;
      case 'upload':
        if (m.owned && !m.owned.request_id) { go('uploading'); log('正在同步成品到 Google Drive…'); }
        break;
      case 'reconnect':
        if (m.owned) { m.reconnecting = true; m.startedAt = now(); go('deploying', 5); log('重新建立本地 SSH 隧道…'); }
        break;
      case 'release':
        if (m.owned) {
          log('核对归属并确认释放结果。'); log(`已确认 ${m.owned.runtime_id} 无残留运行时。`);
          m.owned = null; m.stage = 0; go('idle');
        }
        break;
    }
  }

  function step() {
    m.timer++;
    if (m.phase === 'grabbing') {
      if (m.cancelling) {
        if (m.timer < 2) return;
        m.cancelling = false;
        if (!m.owned) { own('pending'); m.lastReason = 'PENDING'; log(`已取消等待。申请 ${m.owned.runtime_id} 的结果仍未确认，原请求已保留。`); }
        else { m.lastReason = 'GPU_ALLOCATED'; log('已取消等待。GPU 已分配。'); }
        m.notice = ''; go('cancelled');
      } else if (m.stage === 1) {
        if (m.timer >= 1) { go('grabbing', 2); m.nextRetryAt = now(); log('阶段 2/5 · 抢卡。'); }
      } else if (now() >= m.nextRetryAt) {
        m.attempt++; log(`第 ${m.attempt} 次申请 ${m.gpu.toUpperCase()}。`);
        if (m.mode === 'auto' && m.gpu === 'l4' && m.attempt >= 2) {
          m.gpu = 'a100'; m.lastReason = 'NO_RUNTIMES';
          log('L4 暂无可用容量 (NO_RUNTIMES)，切换尝试标准 A100。');
        }
        if (m.attempt >= 4) {
          m.lastReason = null; own(); log(`${m.gpu.toUpperCase()} 已分配，开始部署。`);
          go('deploying', 3); log('阶段 3/5 · 装环境。');
        } else m.nextRetryAt = now() + m.retry * 1000;
      }
    } else if (m.phase === 'deploying') {
      if (m.stage === 3) { if (m.timer >= 4) { go('deploying', 4); log('阶段 4/5 · 权重。'); } }
      else if (m.stage === 4) {
        if (m.timer % 2) return;
        m.weightsDone = Math.min(m.weightsTotal, m.weightsDone + 1);
        m.partialGb = m.weightsDone < m.weightsTotal ? Number((m.weightsDone * 1.7).toFixed(2)) : null;
        if (m.weightsDone >= m.weightsTotal) { go('deploying', 5); log('阶段 5/5 · 开界面。'); }
      } else if (m.timer >= 3) { m.reconnecting = false; m.notice = ''; go('ready'); log('ComfyUI 已就绪。'); }
    } else if (m.phase === 'uploading' && m.timer >= 3) {
      m.notice = '已同步成品到 Drive：上传 3 个，跳过 0 个，现可释放 GPU。';
      log('成品已同步到 Google Drive。'); go('ready');
    }
  }

  function demo(name) {
    m.notice = ''; m.cancelling = false; m.reconnecting = false; m.lastReason = null; m.logs = [];
    m.gpu = 'a100'; m.mode = 'auto'; m.startedAt = now() - 67000; m.partialGb = null;
    switch (name) {
      case '抢卡中':
        m.gpu = 'l4'; m.attempt = 2; m.nextRetryAt = now() + 22000; m.lastReason = 'NO_RUNTIMES';
        go('grabbing', 2); log('阶段 2/5 · 抢卡。');
        break;
      case '部署中': own(); m.weightsTotal = 5; m.weightsDone = 3; m.partialGb = 2.5; go('deploying', 4); log('阶段 4/5 · 权重。'); break;
      case '上传中': own(); go('uploading'); log('正在同步成品到 Google Drive…'); break;
      case '运行中': own(); go('ready', 5); log('ComfyUI 已就绪。'); break;
      case '已取消': own('pending'); m.lastReason = 'PENDING'; go('cancelled', 2); log(`已取消等待。申请 ${m.owned.runtime_id} 的结果仍未确认，原请求已保留。`); break;
      case '异常': m.lastReason = 'MODEL_MISSING'; go('error', 3); log('装环境阶段异常（MODEL_MISSING）。'); break;
      default: m.owned = null; m.stage = 0; go('idle');
    }
  }

  setInterval(step, 1000);
  return {
    command, demo,
    state() {
      const s = snapshot();
      return {
        view: {
          state: statusText(s), stage: s.stage_index, progress: s.progress_pct, telemetry: telemetry(s),
          notice: m.notice, qualifications: qualifications(), weights_total: s.weights_total, weights_done: s.weights_done,
          buttons: buttons(),
        },
        logs: m.logs.slice(), busy: busy(), grabbing: m.phase === 'grabbing',
      };
    },
  };
}

// ------------------------------------------------------------ 启动

bindConfig();
bindHud();
bindViews();
if (useMock) {
  document.title = 'MiniMax H3 · Colab ComfyUI 模拟小镇';
  $('demo-mode').textContent = 'Demo';
  $('demo-mode').hidden = false;

  if (query.get('dev') === '1') buildDev();
} else {
  render(disconnected('连接中', '正在连接本机启动服务…'));
}
mountView('2d');
const initial = initialView();
if (initial !== '2d') switchView(initial,false);
poll();
