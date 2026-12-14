'use strict';

const get = id => document.getElementById(id);
const byAction = name => document.querySelector('[data-action="' + name + '"]');
const input = get('task-input');
const dagMode = get('dag-mode');
let dagModesExpanded = false;
let lastValidDagMode = 'auto';
function renderDagModeOptions() {
  if (!dagMode || !state?.dagModes) return;
  const modes = state.dagModes;
  const primary = Array.isArray(state.dagPrimaryModes) && state.dagPrimaryModes.length
    ? state.dagPrimaryModes
    : ['auto', 'race'];
  const current = (dagMode.value && dagMode.value !== '__more__' && modes[dagMode.value])
    ? dagMode.value
    : lastValidDagMode;
  dagMode.replaceChildren();
  for (const key of primary) {
    if (modes[key]) dagMode.add(new Option(modes[key], key));
  }
  const advanced = Object.keys(modes).filter(k => !primary.includes(k));
  if (advanced.length) {
    if (dagModesExpanded) {
      const group = document.createElement('optgroup');
      group.label = '高级协作模式';
      for (const key of advanced) group.append(new Option(modes[key], key));
      dagMode.append(group);
    } else {
      dagMode.add(new Option('更多高级模式 ▸', '__more__'));
    }
  }
  dagMode.value = modes[current] ? current : 'auto';
  lastValidDagMode = dagMode.value;
}
dagMode?.addEventListener('change', () => {
  if (dagMode.value === '__more__') {
    dagModesExpanded = true;
    renderDagModeOptions();
    showToast('已展开高级协作模式', 'info');
    return;
  }
  if (dagMode.value) lastValidDagMode = dagMode.value;
});
const dagHistory = get('dag-history');
const dagDetail = get('dag-detail');
const inspector = get('inspector');
const commandDialog = get('command-dialog');
const commandInput = get('command-input');
const engineDialog = get('engine-settings');
const routeList = get('engine-routes');
const engineFeedback = get('engine-settings-feedback');
const store = window.workbenchStore;
const motion = window.workbenchMotion;
const cards = new Map();
const faults = new Set(['failed', 'aborted', 'blocked', 'cancelled']);
const history = [];
let historyIndex = 0;
let draft = '';
let busySending = false;
let backend;
let state;
let stateRev = 0;
let pinnedStage;
const stageLogBuffers = new Map();
const refImageCache = new Map();
const refImagePending = new Set();
const STAGE_LOG_WINDOW = 200;
let inspected;
let inspectTab;
let inspectRequest = 0;
let pinSignature = '';
let queueSignature = '';
let dagSignature = '';
let dagBatchSignature = '';
let dagRequest = 0;
let lastRunningKey;
let lastFault = '';
let islandMode = false;
let commands = [];
let visibleCommands = [];
let commandIndex = 0;
let paletteVersion = 0;
let settingsSession = 0;
let copyResetTimer = 0;
let briefDismissed = false;
let nodesSignature = '';
let panX = 0;
let panY = 0;
let canvasScale = 1;
let camTarget = null;
let camRaf = 0;
let liveFramePos = {x: 120, y: 150};
let canvasCentered = false;
let frameFullscreen = false;
let activeBuildId = '';
let loadedBuildId = '';
let htmlRequest = 0;
let buildsCache = [];
let editElementMode = false;
let selectedElementMeta = null;
let liveFrameSize = {w: 920, h: 540};
let lassoMode = false;
let recordMode = false;
let recordStart = 0;
let recordedEvents = [];
let lastCompiledPlan = null;
let cardsCache = [];
let cardsSignature = '';
let feedbackCache = [];
let lastHealthPoll = 0;
const selectedBuilds = new Set();
const selectedCards = new Set();

function showToast(message, tone = 'info') {
  const region = get('toast-region');
  if (!region || !message) return;
  const item = document.createElement('div');
  item.className = 'toast-item';
  item.dataset.tone = tone;
  item.textContent = message;
  region.append(item);
  while (region.children.length > 3) region.firstElementChild.remove();
  setTimeout(() => {
    item.classList.add('is-leaving');
    setTimeout(() => item.remove(), 180);
  }, 2000);
}

function action(name, value = '') {
  backend?.act(name, String(value));
}

function label(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

function pressed(node, value) {
  node.setAttribute('aria-pressed', String(value));
}

function makeButton(text, className) {
  const node = document.createElement('button');
  node.type = 'button';
  node.className = className;
  node.textContent = text;
  return node;
}

function applyState(payload) {
  const next = JSON.parse(payload);
  const previous = state;
  stateRev = Number(next.rev) || 0;
  store?.dispatch('STATE_SYNC', {snapshot: next, rev: stateRev});
  const sameRun = previous && next.project === previous.project && next.run === previous.run;
  if (!sameRun) {
    briefDismissed = false;
    pinnedStage = null;
    lastRunningKey = null;
    lastFault = '';
    stageLogBuffers.clear();
    if (previous?.project !== next.project) {
      store?.dispatch('PROJECT_RESET');
      activeBuildId = '';
      loadedBuildId = '';
      nodesSignature = '';
      if (manifestDialog.open) manifestDialog.close();
      cardsSignature = '';
      selectedBuilds.clear();
      refImageCache.clear();
      refImagePending.clear();
      canvasCentered = false;
      if (frameFullscreen) setFrameFullscreen(false);
    }
    if (inspector.open) inspector.close();
    if (commandDialog.open) commandDialog.close();
    if (previous?.project !== next.project && dagDetail.open) dagDetail.close();
  } else if (next.stages.some((stage, i) => stage.baton && !state.stages[i]?.baton)) {
    pinnedStage = null;
  }
  for (const stage of next.stages || []) {
    const lines = stage.log ? String(stage.log).split('\n').slice(-STAGE_LOG_WINDOW) : [];
    stageLogBuffers.set(stage.key, lines);
    stage.log = lines.join('\n');
  }
  if (next.board || next.gate || (next.selected !== null && next.selected !== previous?.selected) ||
      (previous && next.run !== previous.run && next.running)) home = false;
  state = next;
  if (previous?.dark !== state.dark) motion.themeChange(state.dark, previous && byAction('theme'));
  if (previous?.project !== state.project) motion.scramble(get('project'), state.project);
  if (state.gate && islandMode) setIsland(false);
  renderChrome();
  renderStages();
  renderTimeline();
  renderQueue();
  if (state.board) renderDag();
  playRunMotion(previous, sameRun);
  refreshOpenInspector();
}

function applyDelta(payload) {
  let delta;
  try {
    delta = JSON.parse(payload);
  } catch {
    backend?.requestFullSync?.();
    return;
  }
  if (!state || Number(delta.baseRev) !== stateRev) {
    backend?.requestFullSync?.();
    return;
  }
  const previous = {
    project: state.project,
    run: state.run,
    dark: state.dark,
    phase: state.phase,
    result: state.result,
    selected: state.selected,
    running: state.running,
    stages: (state.stages || []).map(s => ({key: s.key, baton: Boolean(s.baton), status: s.status})),
  };
  stateRev = Number(delta.rev) || (stateRev + 1);
  const patch = delta.patch && typeof delta.patch === 'object' ? delta.patch : {};
  const logDeltas = delta.logDeltas && typeof delta.logDeltas === 'object' ? delta.logDeltas : null;

  if (patch.chrome) Object.assign(state, patch.chrome);
  if (patch.events) state.events = patch.events;
  if (patch.product) state.product = patch.product;
  if (patch.timeline) Object.assign(state, patch.timeline);
  if (patch.queue) Object.assign(state, patch.queue);
  if (patch.dag) Object.assign(state, patch.dag);
  if (patch.canvasNodeStates) state.canvasNodeStates = patch.canvasNodeStates;
  if (Array.isArray(patch.stagesMeta)) {
    state.stages = patch.stagesMeta.map(meta => {
      const buf = stageLogBuffers.get(meta.key) || [];
      return {...meta, log: buf.join('\n')};
    });
  }

  let hasLogDelta = false;
  if (logDeltas) {
    const byKey = new Map((state.stages || []).map(s => [s.key, s]));
    for (const [key, ld] of Object.entries(logDeltas)) {
      if (!ld || typeof ld !== 'object') continue;
      hasLogDelta = true;
      let buf = ld.reset ? [] : (stageLogBuffers.get(key) || []).slice();
      if (Array.isArray(ld.lines) && ld.lines.length) {
        buf.push(...ld.lines.map(line => String(line)));
      }
      if (buf.length > STAGE_LOG_WINDOW) buf = buf.slice(-STAGE_LOG_WINDOW);
      stageLogBuffers.set(key, buf);
      const stg = byKey.get(key);
      if (stg) {
        stg.log = buf.join('\n');
        if (typeof ld.total === 'number') stg.lines = ld.total;
      }
    }
  }

  const sameRun = state.project === previous.project && state.run === previous.run;
  if (!sameRun) {
    briefDismissed = false;
    pinnedStage = null;
    lastRunningKey = null;
    lastFault = '';
    if (inspector.open) inspector.close();
    if (commandDialog.open) commandDialog.close();
  } else if ((state.stages || []).some((stage, i) => stage.baton && !previous.stages[i]?.baton)) {
    pinnedStage = null;
  }
  if (state.board || state.gate || (state.selected !== null && state.selected !== previous.selected) ||
      (state.run !== previous.run && state.running)) home = false;
  if (previous.dark !== state.dark) motion.themeChange(state.dark, byAction('theme'));
  if (previous.project !== state.project) motion.scramble(get('project'), state.project);
  if (state.gate && islandMode) setIsland(false);

  const chromeDirty = Boolean(patch.chrome || patch.product || patch.events);
  const stagesDirty = Boolean(patch.stagesMeta || hasLogDelta || patch.chrome || patch.canvasNodeStates);
  if (chromeDirty) {
    renderChrome();
  } else if (stagesDirty) {
    const isLive = state.running || (state.stages || []).some(stage => stage.status === 'running');
    updateSignal(isLive);
    window.dispatchEvent(new CustomEvent('nxs-state-updated', {detail: state}));
  }
  if (stagesDirty) renderStages();
  if (patch.timeline) renderTimeline();
  if (patch.queue) renderQueue();
  if (state.board && (patch.dag || patch.chrome)) renderDag();
  if (stagesDirty) playRunMotion(previous, sameRun);
  if (inspector.open && stagesDirty) refreshOpenInspector();
}

function playRunMotion(previous, sameRun) {
  const live = state.stages.find(stage => stage.status === 'running' && stage.baton) ||
    state.stages.find(stage => stage.status === 'running');
  const activeKey = live?.key;
  const activeCard = activeKey && cards.get(activeKey);
  motion.wave(!state.board && !islandMode && activeCard && !live.log && !live.error ? activeCard.wave : null);

  if (sameRun && !state.board && lastRunningKey && activeKey && activeKey !== lastRunningKey) {
    motion.handoff(cards.get(lastRunningKey)?.card, activeCard.card);
  }
  if (activeKey) lastRunningKey = activeKey;

  const abort = ['aborted', 'interrupted', 'cancelled'].includes(state.phase) || state.result === 'cancelled';
  const repair = state.retry || ['repair', 'repairing'].includes(state.phase);
  const failed = state.phase === 'failed' || state.result === 'failed';
  const kind = abort ? 'abort' : repair ? 'retry' : failed ? 'fail' : '';
  const faultId = kind + (state.retry ? ':' + state.retry.attempt : '');
  if (sameRun && kind && faultId !== lastFault && !state.board) {
    motion.fault(cards.get(lastRunningKey || activeKey || 'worker')?.card, kind);
  }
  lastFault = kind ? faultId : '';
  const complete = item => item.phase === 'succeeded' || ['succeeded', 'already_satisfied'].includes(item.result);
  if (sameRun && complete(state) && !complete(previous)) {
    motion.complete(cards.get(lastRunningKey || 'worker')?.card);
  }
}

function renderChrome() {
  const runningStage = state.stages.find(stage => stage.status === 'running');
  const isLive = state.running || Boolean(runningStage);
  let status = 'IDLE';
  if (state.gate) status = 'GATE';
  else if (state.retry || (['repair', 'repairing'].includes(state.phase) && isLive)) status = 'RETRY';
  else if (isLive || state.busy) status = 'BUSY';
  else if (['aborted', 'interrupted', 'cancelled'].includes(state.phase) || state.result === 'cancelled') status = 'ABORTED';
  else if (state.phase === 'failed' || state.result === 'failed' || state.stages.some(stage => faults.has(stage.status))) status = 'FAILED';
  else if (state.phase === 'succeeded' || state.stages.some(stage => stage.status === 'done')) status = 'DONE';

  const waypointGate = Boolean(state.gate && state.gateInfo?.kind === 'waypoint');
  document.body.classList.toggle('is-live', isLive);
  document.body.classList.toggle('has-gate', state.gate);
  document.body.classList.toggle('has-waypoint-gate', waypointGate);
  label(get('run'), state.run);
  label(get('status-chip'), {IDLE:'待命',BUSY:'运行中',DONE:'已完成',GATE:waypointGate ? '等放行' : '待审批',RETRY:'返工中',FAILED:'失败',ABORTED:'中止'}[status]);
  get('status-chip').dataset.status = status;
  updateSignal(isLive);
  get('interrupt').disabled = !state.running || state.viewOnly || state.demo || (state.gate && !waypointGate);
  label(get('run-title'), state.title);
  get('run-title').title = state.title;
  get('mode-label').hidden = !(state.demo || state.viewOnly);
  label(get('mode-label'), state.demo ? '演示' : state.projectSwitchPending ? '等待切换' : '查看');
  renderHome();
  window.dispatchEvent(new CustomEvent('nxs-state-updated', {detail: state}));
  if (!dagMode.options.length) {
    renderDagModeOptions();
  }
  dagMode.hidden = !state.board;
  dagMode.disabled = state.demo || state.viewOnly || (state.gate && !waypointGate);
  const planning = state.running && state.status.startsWith('军师正在拆解');
  const problem = state.status.startsWith('DAG 拆解失败') || state.status.startsWith('任务卡读取失败');
  label(get('dag-message'), planning || problem ? state.status : state.viewOnly ?
    '当前项目还没有任务卡' : '输入目标，回车自动拆解');
  input.disabled = (state.viewOnly && !state.demo) || (state.gate && !waypointGate);
  input.placeholder = waypointGate ? '航点把关中：点上方「放行下一棒」继续，或 @对应Agent 写修改意见回车重跑' :
    state.gate ? '请先处理审批' :
    state.projectSwitchPending ? state.engineProject + ' 正在执行，空闲后这里可发送' :
    state.viewOnly && !state.demo ? '切换到执行项目后可发送' : state.demo ? '输入新想法或 @Agent 点名修正，回车发送' :
    state.board ? '输入要拆解的目标' : state.running ? '方向偏了？Alt+Enter 实时纠偏 / @Agent 点名修正，Enter 排队' : '写下你的要求，或输入 @Agent 点名修改，回车发送';
  get('send').disabled = input.disabled || busySending;
  label(get('send-label'), state.board ? (state.running ? '排队拆解' : '拆解并运行') :
    waypointGate ? '发回修改' : state.running ? '排队' : '发送');
  label(get('dock-status'), state.status);
  get('dock-status').title = state.status;
  get('engine-settings-running').hidden = !isLive;
  label(get('island-state'), (runningStage ? runningStage.name + ' · ' : '') + status);
  updateTimer();
}

let signalHistory = Array(14).fill(8);
let lastSignalCount = 0;
function updateSignal(live) {
  const lines = state.stages.reduce((sum, stage) => sum + stage.lines, 0);
  if (lines !== lastSignalCount) {
    const delta = Math.min(6, Math.abs(lines - lastSignalCount));
    signalHistory = [...signalHistory.slice(1), 8 + (lines % 2 ? delta : -delta)];
    lastSignalCount = lines;
  }
  const path = signalHistory.map((y, i) => (i ? 'L' : 'M') + (1 + 3 * i) + ' ' + y).join('');
  get('signal').setAttribute('d', live ? path : 'M1 8H41');
}

let home = true;
const paths = {
  home:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  pulse:'M2 12h5l3-8 4 16 3-8h5',
  branch:'M6 9v6m0 0c0-5 12 0 12-6M3 6a3 3 0 1 0 6 0 3 3 0 1 0-6 0M15 6a3 3 0 1 0 6 0 3 3 0 1 0-6 0M3 18a3 3 0 1 0 6 0 3 3 0 1 0-6 0',
  folder:'M2 19V5h7l3 3h10v11zM2 11h20',
  layers:'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
  down:'M12 3v12m-5-5 5 5 5-5M3 16v5h18v-5',
  settings:'M3 7h4m4 0h10M3 17h10m4 0h4M7 4h4v6H7zM13 14h4v6h-4z',
  plan:'M5 2h10l4 4v16H5zM9 9h6M9 13h6M9 17h4',
  heart:'M12 21 3 12C-2 5 7 0 12 7c5-7 14-2 9 5z',
  screen:'M2 4h20v13H2zM12 17v4m-4 0h8'
};
for (const button of document.querySelectorAll('[data-glyph]')) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(svg.namespaceURI, 'path');
  path.setAttribute('d', paths[button.dataset.glyph]);
  svg.append(path);
  button.prepend(svg);
}

function applyCanvasTransform() {
  const world = get('spatial-world');
  const overview = get('overview');
  if (world) {
    world.style.transform = 'translate(' + Math.round(panX) + 'px, ' + Math.round(panY) + 'px) scale(' + canvasScale + ')';
  }
  if (overview) {
    const step = (22 * canvasScale).toFixed(2);
    overview.style.backgroundPosition = Math.round(panX) + 'px ' + Math.round(panY) + 'px';
    overview.style.backgroundSize = step + 'px ' + step + 'px';
  }
  const resetBtn = get('canvas-zoom-reset');
  if (resetBtn) label(resetBtn, Math.round(canvasScale * 100) + '%');
  const outBtn = get('canvas-zoom-out');
  const inBtn = get('canvas-zoom-in');
  if (outBtn) outBtn.disabled = canvasScale <= 0.42;
  if (inBtn) inBtn.disabled = canvasScale >= 1.78;
}

function cancelCameraAnim() {
  if (camRaf) {
    cancelAnimationFrame(camRaf);
    camRaf = 0;
  }
  camTarget = null;
}

function animateCameraTo(tx, ty, ts) {
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
    cancelCameraAnim();
    panX = tx; panY = ty; canvasScale = ts;
    applyCanvasTransform();
    return;
  }
  camTarget = {x: tx, y: ty, s: ts};
  if (camRaf) return;
  const step = () => {
    camRaf = 0;
    if (!camTarget) return;
    const dx = camTarget.x - panX;
    const dy = camTarget.y - panY;
    const ds = camTarget.s - canvasScale;
    if (Math.abs(dx) < 0.4 && Math.abs(dy) < 0.4 && Math.abs(ds) < 0.002) {
      panX = camTarget.x;
      panY = camTarget.y;
      canvasScale = camTarget.s;
      camTarget = null;
      applyCanvasTransform();
      return;
    }
    const ease = 0.24;
    panX += dx * ease;
    panY += dy * ease;
    canvasScale += ds * ease;
    applyCanvasTransform();
    camRaf = requestAnimationFrame(step);
  };
  camRaf = requestAnimationFrame(step);
}

function zoomCanvasAt(nextScale, clientX, clientY, smooth = false) {
  const viewport = get('spatial-viewport');
  if (!viewport) return;
  const clamped = Math.max(0.4, Math.min(1.8, nextScale));
  const rect = viewport.getBoundingClientRect();
  const cx = clientX !== undefined ? clientX - rect.left : rect.width / 2;
  const cy = clientY !== undefined ? clientY - rect.top : rect.height / 2;
  const baseX = camTarget ? camTarget.x : panX;
  const baseY = camTarget ? camTarget.y : panY;
  const baseS = camTarget ? camTarget.s : canvasScale;
  const ratio = clamped / baseS;
  const nx = cx - (cx - baseX) * ratio;
  const ny = cy - (cy - baseY) * ratio;
  if (smooth) {
    animateCameraTo(nx, ny, clamped);
  } else {
    cancelCameraAnim();
    panX = nx;
    panY = ny;
    canvasScale = clamped;
    applyCanvasTransform();
  }
}

function focusCanvas(resetZoom = true, instant = false) {
  const viewport = get('spatial-viewport');
  const frame = get('live-frame');
  if (!viewport || !frame) return;
  const vw = viewport.clientWidth || 1160;
  const vh = viewport.clientHeight || 660;
  const isEmpty = frame.classList.contains('is-empty');
  const fw = isEmpty ? 720 : 920;
  const fh = isEmpty ? 300 : 540;
  let targetScale = canvasScale;
  if (resetZoom) {
    const fitW = (vw - 48) / fw;
    const fitH = (vh - 110) / fh;
    targetScale = Math.min(1, Math.max(0.6, Math.min(fitW, fitH)));
  }
  const hasNodes = buildsCache.length > 0;
  const topOffset = hasNodes ? 96 : 56;
  const targetX = Math.round((vw - fw * targetScale) / 2 - liveFramePos.x * targetScale);
  const targetY = Math.round(Math.max(topOffset, (vh - fh * targetScale) / 2 + (hasNodes ? 24 : 0)) - liveFramePos.y * targetScale);
  if (instant) {
    cancelCameraAnim();
    panX = targetX;
    panY = targetY;
    canvasScale = targetScale;
    applyCanvasTransform();
  } else {
    animateCameraTo(targetX, targetY, targetScale);
  }
}

function focusWorldRect(x, y, w = 560, h = 420, instant = false) {
  const viewport = get('spatial-viewport');
  if (!viewport) return;
  const vw = viewport.clientWidth || 1160;
  const vh = viewport.clientHeight || 660;
  const fitW = (vw - 140) / Math.max(240, w);
  const fitH = (vh - 170) / Math.max(180, h);
  const targetScale = Math.min(1, Math.max(0.55, Math.min(fitW, fitH)));
  const targetX = Math.round((vw - w * targetScale) / 2 - x * targetScale);
  const targetY = Math.round((vh - h * targetScale) / 2 - y * targetScale - 16);
  if (instant) {
    cancelCameraAnim();
    panX = targetX;
    panY = targetY;
    canvasScale = targetScale;
    applyCanvasTransform();
  } else {
    animateCameraTo(targetX, targetY, targetScale);
  }
}

function setFrameFullscreen(active) {
  const frame = get('live-frame');
  const world = get('spatial-world');
  const toggleBtn = get('toggle-fullscreen');
  if (!frame || !world) return;
  frameFullscreen = Boolean(active);
  frame.classList.toggle('is-fullscreen', frameFullscreen);
  if (frameFullscreen) {
    document.body.append(frame);
  } else {
    world.append(frame);
    frame.style.left = liveFramePos.x + 'px';
    frame.style.top = liveFramePos.y + 'px';
  }
  if (toggleBtn) label(toggleBtn, frameFullscreen ? '退出全屏 ⤡' : '全屏 ⤢');
}

function loadBuildIntoViewport(buildId) {
  if (selectedElementMeta && (selectedElementMeta.buildId !== buildId || selectedElementMeta.project !== state?.project))
    closeElementInspector();
  const iframe = get('live-viewport');
  const emptyFocal = get('empty-focal');
  const frame = get('live-frame');
  const toggleBtn = get('toggle-fullscreen');
  if (!iframe || !emptyFocal || !frame) return;
  const setEmptyState = () => {
    iframe.hidden = true;
    iframe.removeAttribute('srcdoc');
    emptyFocal.hidden = false;
    frame.classList.add('is-empty');
    if (toggleBtn) toggleBtn.hidden = true;
    if (frameFullscreen) setFrameFullscreen(false);
    loadedBuildId = '';
  };
  if (!buildId || !backend?.buildHtml) {
    setEmptyState();
    return;
  }
  if (buildId === loadedBuildId && !iframe.hidden) {
    emptyFocal.hidden = true;
    frame.classList.remove('is-empty');
    if (toggleBtn) toggleBtn.hidden = false;
    return;
  }
  const req = store ? store.nextTicket('html') : ++htmlRequest;
  const mountSource = srcUrl => {
    if (store ? !store.isLatestTicket('html', req) : req !== htmlRequest) return;
    if (!srcUrl) {
      setEmptyState();
      return;
    }
    const wasEmpty = frame.classList.contains('is-empty');
    iframe.classList.add('is-switching');
    iframe.removeAttribute('srcdoc');
    iframe.src = srcUrl;
    iframe.hidden = false;
    emptyFocal.hidden = true;
    frame.classList.remove('is-empty');
    if (toggleBtn) toggleBtn.hidden = false;
    loadedBuildId = buildId;
    iframe.onload = () => {
      iframe.classList.remove('is-switching');
      if (editElementMode) {
        iframe.contentWindow?.postMessage({type: 'nxs-edit-mode', enabled: true}, '*');
      }
      if (recordMode) {
        iframe.contentWindow?.postMessage({type: 'nxs-record-mode', enabled: true}, '*');
      }
    };
    setTimeout(() => iframe.classList.remove('is-switching'), 260);
    if (wasEmpty || !canvasCentered) {
      canvasCentered = true;
      requestAnimationFrame(() => focusCanvas(true, true));
    }
  };
  const fallbackHtml = () => {
    backend.buildHtml(buildId, html => {
      mountSource(html ? ('data:text/html;charset=utf-8,' + encodeURIComponent(html)) : '');
    });
  };
  const previewUrl = backend.interactivePreviewUrl || backend.buildPreviewUrl;
  if (previewUrl) {
    previewUrl(buildId, url => {
      if (store ? !store.isLatestTicket('html', req) : req !== htmlRequest) return;
      if (url && /^http:\/\/127\.0\.0\.1:\d+\/p\//.test(url)) {
        mountSource(url);
      } else {
        fallbackHtml();
      }
    });
  } else {
    fallbackHtml();
  }
}

function renderSpatialEdges() {
  const svg = get('spatial-edges');
  if (!svg) return;
  const ns = 'http://www.w3.org/2000/svg';
  const byId = new Map(buildsCache.map(b => [b.id, b]));
  const pathsOut = [];
  for (const child of buildsCache) {
    const parents = Array.isArray(child.parents) ? child.parents : [];
    for (const pid of parents) {
      const parent = byId.get(pid);
      if (!parent) continue;
      const x1 = parent.x + 224;
      const y1 = parent.y + 30;
      const x2 = child.x;
      const y2 = child.y + 30;
      const dx = Math.max(40, Math.abs(x2 - x1) * 0.45);
      const d = 'M ' + x1 + ' ' + y1 + ' C ' + (x1 + dx) + ' ' + y1 + ', ' + (x2 - dx) + ' ' + y2 + ', ' + x2 + ' ' + y2;
      const edge = document.createElementNS(ns, 'path');
      edge.setAttribute('d', d);
      edge.classList.add('spatial-edge');
      if (child.id === activeBuildId || parent.id === activeBuildId ||
          (selectedBuilds.has(child.id) && selectedBuilds.has(parent.id))) {
        edge.classList.add('is-highlight');
        pathsOut.push(edge);
        const pulse = document.createElementNS(ns, 'circle');
        pulse.classList.add('spatial-edge-pulse');
        pulse.setAttribute('r', '3.2');
        pulse.style.offsetPath = 'path("' + d + '")';
        pathsOut.push(pulse);
        continue;
      }
      pathsOut.push(edge);
    }
  }
  svg.replaceChildren(...pathsOut);
}

function renderSelectionBar() {
  const bar = get('selection-bar');
  const count = get('selection-count');
  const blend = get('blend-selected');
  if (!bar || !count || !blend) return;
  const bn = selectedBuilds.size;
  const cn = selectedCards.size;
  const total = bn + cn;
  bar.hidden = total === 0;
  const parts = [];
  if (bn) parts.push(bn + ' 个版本');
  if (cn) parts.push(cn + ' 张卡片');
  label(count, '已选 ' + parts.join(' + '));
  blend.disabled = total < 2;
  label(blend, total < 2 ? '再框选或 Shift+点击选第 2 项' : '融合所选内容');
}

function syncSpatialNodeStates() {
  const box = get('spatial-nodes');
  if (box) {
    for (const node of box.children) {
      const id = node.dataset.buildId;
      node.dataset.active = String(id === activeBuildId);
      node.dataset.selected = String(selectedBuilds.has(id));
    }
  }
  const cardBox = get('spatial-cards');
  if (cardBox) {
    for (const el of cardBox.children) {
      el.dataset.selected = String(selectedCards.has(el.dataset.cardId));
    }
  }
  renderSpatialEdges();
  renderSelectionBar();
}

function normalizeBuildPositions(rawBuilds) {
  const used = new Set();
  return rawBuilds.map((item, idx) => {
    let x = Number.isFinite(Number(item.x)) ? Number(item.x) : NaN;
    let y = Number.isFinite(Number(item.y)) ? Number(item.y) : NaN;
    const key = x + ':' + y;
    if (!Number.isFinite(x) || !Number.isFinite(y) || (x === 0 && y === 0) || used.has(key)) {
      x = 120 + idx * 256;
      y = 32;
    }
    used.add(x + ':' + y);
    return {...item, x: Math.round(x), y: Math.round(y)};
  });
}

const hiddenBuildIds = new Set();
function syncRestoreNodesBtn() {
  const btn = get('canvas-restore-nodes');
  if (!btn) return;
  btn.hidden = hiddenBuildIds.size === 0;
  label(btn, '恢复版本 (' + hiddenBuildIds.size + ')');
}
get('canvas-restore-nodes')?.addEventListener('click', () => {
  hiddenBuildIds.clear();
  nodesSignature = '';
  renderSpatialNodes(buildsCache);
  syncRestoreNodesBtn();
  showToast('已恢复全部版本节点', 'success');
});

function setLiveFrameVisible(visible) {
  const frame = get('live-frame');
  if (!frame) return;
  frame.hidden = !visible;
  window.dispatchEvent(new CustomEvent('nxs-live-frame-visibility', {detail: {visible: !frame.hidden}}));
  if (visible) focusCanvas(false, false);
}
get('close-live-frame')?.addEventListener('click', e => {
  e.stopPropagation();
  setLiveFrameVisible(false);
  showToast('已收起成品视口，可在左侧「成品视口」随时重新打开');
});

let manifestRevision = 0;
const manifestDialog = get('bundle-manifest');
get('bundle-close').addEventListener('click', () => manifestDialog.close());
manifestDialog.addEventListener('close', () => {
  ++manifestRevision;
  get('bundle-files').replaceChildren();
});
function showBundleFiles(item) {
  if (!backend?.bundleManifest) return;
  const rev = ++manifestRevision;
  const body = get('bundle-files');
  label(get('bundle-title'), '资源清单 · ' + (item.shortId || item.id));
  label(get('bundle-count'), '正在读取…');
  body.replaceChildren();
  if (!manifestDialog.open) manifestDialog.showModal();
  backend.bundleManifest(item.id, raw => {
    if (rev !== manifestRevision || !manifestDialog.open) return;
    let result;
    try { result = JSON.parse(raw); } catch {}
    if (!result?.ok || !Array.isArray(result.files)) {
      label(get('bundle-count'), result?.error || '无法读取清单');
      return;
    }
    const rows = document.createDocumentFragment();
    for (const file of result.files) {
      const row = document.createElement('tr');
      for (const value of [file.path, file.size.toLocaleString() + ' B', file.mime]) {
        const cell = document.createElement('td');
        cell.textContent = value;
        row.append(cell);
      }
      rows.append(row);
    }
    label(get('bundle-count'), result.files.length + ' 个文件 · 入口 ' + result.entry + ' · 只读');
    body.append(rows);
  });
}

// Shared by the spatial version cards and the morning inbox. IDs, not titles, define a round.
function buildExtras(item) {
  if (!item.isBundle && !item.raceGroup) return null;
  const bar = document.createElement('div');
  bar.className = 'build-extras';
  bar.addEventListener('pointerdown', e => e.stopPropagation());
  bar.addEventListener('click', e => e.stopPropagation());
  if (item.isBundle === true) {
    const files = makeButton('多文件', 'version-tag bundle-badge');
    files.title = '查看只读资源清单';
    files.onclick = () => showBundleFiles(item);
    bar.append(files);
  }
  if (item.raceGroup) {
    const round = buildsCache.filter(b => b.raceGroup === item.raceGroup);
    const position = round.findIndex(b => b.id === item.id);
    const peer = round.length > 1 && position >= 0 ? round[(position + 1) % round.length] : null;
    const race = makeButton('赛马 ' + item.raceGroup.slice(0, 5) + (peer ? ' · 对比' : ''), 'version-tag race-badge');
    race.disabled = !peer;
    race.title = peer ? '同轮对比 ' + (peer.shortId || peer.id) + ' · 共 ' + round.length + ' 个候选' : '等待同轮其他候选';
    race.onclick = () => {
      if (!peer || !window.__nxsOpenCompareForBuilds) return;
      window.__nxsOpenCompareForBuilds(item.id, peer.id);
    };
    bar.append(race);
    if (backend?.raceScorecard) {
      const scoreBtn = makeButton('评分 · 合入', 'version-tag race-score-badge');
      scoreBtn.title = '查看同轮赛马自动评分卡并一键择优合入主工作区';
      scoreBtn.onclick = () => showRaceScorecard(item);
      bar.append(scoreBtn);
    }
  }
  return bar;
}
window.__nxsBuildExtras = buildExtras;

const raceScoreDialog = get('race-scorecard');
get('race-score-close')?.addEventListener('click', () => raceScoreDialog?.close());

function showRaceScorecard(item) {
  if (!raceScoreDialog || !backend?.raceScorecard || !item?.id) return;
  const req = store ? store.nextTicket('race') : 0;
  const body = get('race-score-body');
  label(get('race-score-summary'), '正在计算评分卡…');
  body.replaceChildren();
  if (!raceScoreDialog.open) raceScoreDialog.showModal();
  backend.raceScorecard(item.id, raw => {
    if (store && !store.isLatestTicket('race', req)) return;
    let data;
    try { data = JSON.parse(raw || '{}'); } catch { data = {}; }
    if (!data.ok || !Array.isArray(data.entries)) {
      label(get('race-score-summary'), data.error || '无法读取赛马评分卡');
      return;
    }
    label(
      get('race-score-summary'),
      '批次 ' + (data.workflowId || '').slice(-12) + ' · 共 ' + data.entries.length + ' 路候选'
    );
    const frag = document.createDocumentFragment();
    for (const entry of data.entries) {
      const card = document.createElement('section');
      card.className = 'race-entry' + (entry.rank === 1 ? ' is-winner' : '');
      const head = document.createElement('div');
      head.className = 'race-entry-head';
      const title = document.createElement('strong');
      title.textContent = '#' + entry.rank + ' ' + (entry.shortId || entry.cardId) + (entry.goal ? (' · ' + entry.goal.slice(0, 36)) : '');
      const score = document.createElement('span');
      score.className = 'race-entry-score mono';
      score.textContent = entry.score + ' / 100';
      head.append(title, score);

      const notes = document.createElement('p');
      notes.className = 'race-entry-notes';
      notes.textContent = (Array.isArray(entry.notes) && entry.notes.length)
        ? entry.notes.join(' · ')
        : '无额外评分说明';

      const actions = document.createElement('div');
      actions.className = 'race-entry-actions';
      const meta = document.createElement('span');
      meta.className = 'mono';
      meta.textContent = (entry.changedFiles?.length || 0) + ' 个改动文件' + (entry.mergedAt ? ' · 已合入' : '');

      const mergeBtn = makeButton(
        entry.mergedAt ? '已合入主工作区' : '一键 3-Way 合入',
        'mag-btn bordered' + (entry.rank === 1 && !entry.mergedAt ? ' primary-btn' : '')
      );
      mergeBtn.disabled = !data.canMerge || !entry.hasPatch || Boolean(entry.mergedAt) || !backend?.mergeRaceWinner;
      mergeBtn.onclick = () => {
        if (!backend?.mergeRaceWinner || !entry.buildId) return;
        mergeBtn.disabled = true;
        backend.mergeRaceWinner(entry.buildId, mergeRaw => {
          let mres;
          try { mres = JSON.parse(mergeRaw || '{}'); } catch { mres = {}; }
          if (mres.ok) {
            showToast('已安全合入 ' + (mres.files?.length || 0) + ' 个文件至主工作区（已建检查点）', 'success');
            showRaceScorecard(item);
          } else {
            mergeBtn.disabled = false;
            showToast(mres.error || '合入主工作区失败');
          }
        });
      };
      actions.append(meta, mergeBtn);
      card.append(head, notes, actions);
      frag.append(card);
    }
    body.replaceChildren(frag);
  });
}

function renderSpatialNodes(builds) {
  const box = get('spatial-nodes');
  if (!box) return;
  const visibleBuilds = builds.filter(b => !hiddenBuildIds.has(b.id));
  const sig = JSON.stringify(visibleBuilds.map(b => [b.id, b.goal, b.kind, b.stable, b.decision || '', b.isBundle, b.raceGroup, b.x, b.y, b.parents]));
  if (sig === nodesSignature) {
    syncSpatialNodeStates();
    return;
  }
  nodesSignature = sig;
  buildsCache = normalizeBuildPositions(builds);
  const visibleNormalized = buildsCache.filter(b => !hiddenBuildIds.has(b.id));
  const validIds = new Set(visibleNormalized.map(b => b.id));
  for (const id of [...selectedBuilds]) {
    if (!validIds.has(id)) selectedBuilds.delete(id);
  }
  const kinds = {candidate: '候选', prototype: '原型', baseline: '基线', edit: '手调'};
  box.replaceChildren(...visibleNormalized.map((item, idx) => {
    const card = makeButton('', 'spatial-node');
    card.style.setProperty('--stagger', String(idx));
    card.dataset.buildId = item.id;
    card.dataset.stable = String(Boolean(item.stable));
    card.dataset.active = String(item.id === activeBuildId);
    card.dataset.selected = String(selectedBuilds.has(item.id));
    card.style.left = item.x + 'px';
    card.style.top = item.y + 'px';
    const head = document.createElement('div');
    head.className = 'version-node-head mono';
    const tag = document.createElement('span');
    tag.className = 'version-tag';
    tag.textContent = item.stable ? '稳定版' : (kinds[item.kind] || '版本');
    const id = document.createElement('span');
    id.textContent = item.shortId || item.id;
    head.append(tag, id);
    if (item.decision) {
      const decMap = {keep: '已保留', reject: '已否决', blend: '融合候选', dead_end: '反例'};
      const dec = document.createElement('span');
      dec.className = 'node-decision-pill';
      dec.dataset.decision = item.decision;
      dec.textContent = decMap[item.decision] || item.decision;
      head.append(dec);
    }
    const title = document.createElement('strong');
    title.textContent = item.goal || '未命名版本';
    card.title = title.textContent + '（点击切换，双击标题改名，拖动整理位置，Shift+点击多选融合）';
    const quick = document.createElement('div');
    quick.className = 'node-quick-actions';
    const editBtn = makeButton('✎', 'node-quick-btn');
    editBtn.title = '修改版本标题';
    const startRename = () => {
      const editor = document.createElement('input');
      editor.type = 'text';
      editor.className = 'node-inline-input';
      editor.value = item.goal || '';
      title.replaceWith(editor);
      editor.focus();
      editor.select();
      const finish = commit => {
        const nextGoal = editor.value.trim();
        editor.replaceWith(title);
        if (commit && nextGoal && nextGoal !== item.goal) {
          item.goal = nextGoal;
          title.textContent = nextGoal;
          backend?.renameBuild?.(item.id, nextGoal);
          showToast('已更新节点标题', 'success');
        }
      };
      editor.addEventListener('pointerdown', e => e.stopPropagation());
      editor.addEventListener('keydown', e => {
        if (e.key === 'Enter') { e.preventDefault(); finish(true); }
        else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
      });
      editor.addEventListener('blur', () => finish(true));
    };
    editBtn.addEventListener('pointerdown', e => e.stopPropagation());
    editBtn.addEventListener('click', e => { e.stopPropagation(); startRename(); });
    quick.append(editBtn);
    const keepBtn = makeButton('✓', 'node-quick-btn');
    keepBtn.title = '标记保留该版本方向';
    keepBtn.addEventListener('pointerdown', e => e.stopPropagation());
    keepBtn.addEventListener('click', e => {
      e.stopPropagation();
      backend?.recordDecision?.(item.id, 'keep', '画布快速确认保留');
      showToast('已标记保留 ' + (item.shortId || item.id), 'success');
    });
    const rejBtn = makeButton('✕', 'node-quick-btn');
    rejBtn.title = '标记否决该版本方向（记录反例，避免 AI 重复犯错）';
    rejBtn.addEventListener('pointerdown', e => e.stopPropagation());
    rejBtn.addEventListener('click', e => {
      e.stopPropagation();
      backend?.recordDecision?.(item.id, 'reject', '画布快速否决该方向');
      showToast('已记录否决反例 ' + (item.shortId || item.id));
    });
    quick.append(keepBtn, rejBtn);
    const delBtn = makeButton('×', 'node-quick-btn');
    delBtn.title = state?.demo ? '移除此版本节点' : '从画布隐藏此版本节点（不删除历史，左下角可恢复）';
    delBtn.addEventListener('pointerdown', e => e.stopPropagation());
    delBtn.addEventListener('click', e => {
      e.stopPropagation();
      if (state?.demo && buildsCache.length > 1) {
        backend?.deleteDemoBuild?.(item.id);
        showToast('已移除版本节点 ' + (item.shortId || item.id));
      } else {
        hiddenBuildIds.add(item.id);
        nodesSignature = '';
        renderSpatialNodes(buildsCache);
        syncRestoreNodesBtn();
        showToast('已移出画布，可在左下角「恢复版本」找回');
      }
    });
    quick.append(delBtn);
    title.addEventListener('dblclick', e => { e.stopPropagation(); startRename(); });
    card.append(head, title, quick);
    const extra = buildExtras(item);
    if (extra) card.append(extra);

    card.addEventListener('pointerdown', event => {
      if (event.button !== 0) return;
      event.stopPropagation();
      const startX = event.clientX;
      const startY = event.clientY;
      const origX = item.x;
      const origY = item.y;
      let moved = false;
      card.setPointerCapture(event.pointerId);
      const onMove = e => {
        const dx = e.clientX - startX;
        const dy = e.clientY - startY;
        if (!moved && Math.hypot(dx, dy) > 4) {
          moved = true;
          card.classList.add('is-dragging');
          get('spatial-viewport')?.classList.add('is-panning');
        }
        if (!moved) return;
        item.x = Math.round(origX + dx / canvasScale);
        item.y = Math.round(origY + dy / canvasScale);
        card.style.left = item.x + 'px';
        card.style.top = item.y + 'px';
        renderSpatialEdges();
      };
      const onUp = e => {
        card.removeEventListener('pointermove', onMove);
        card.removeEventListener('pointerup', onUp);
        card.removeEventListener('pointercancel', onUp);
        card.classList.remove('is-dragging');
        get('spatial-viewport')?.classList.remove('is-panning');
        if (moved) {
          backend?.moveBuild?.(item.id, item.x, item.y);
          nodesSignature = JSON.stringify(buildsCache.map(b => [b.id, b.goal, b.kind, b.stable, b.decision || '', b.isBundle, b.raceGroup, b.x, b.y, b.parents]));
          return;
        }
        if (e.shiftKey) {
          if (selectedBuilds.has(item.id)) selectedBuilds.delete(item.id);
          else selectedBuilds.add(item.id);
          syncSpatialNodeStates();
        } else {
          activeBuildId = item.id;
          motion.pop?.(card);
          syncSpatialNodeStates();
          loadBuildIntoViewport(item.id);
        }
      };
      card.addEventListener('pointermove', onMove);
      card.addEventListener('pointerup', onUp);
      card.addEventListener('pointercancel', onUp);
    });
    return card;
  }));
  renderSpatialEdges();
  renderSelectionBar();
}

function renderSpatialCards(cardsList) {
  const box = get('spatial-cards');
  if (!box) return;
  const list = Array.isArray(cardsList) ? cardsList : [];
  const sig = JSON.stringify(list.map(c => [c.id, c.kind, c.title, c.body, c.x, c.y, Boolean(c.image), c.imageRef || '', c.imageHash || '']));
  if (sig === cardsSignature) {
    syncSpatialNodeStates();
    return;
  }
  cardsSignature = sig;
  cardsCache = list.map(c => ({...c, x: Number(c.x) || 720, y: Number(c.y) || 40}));
  const validIds = new Set(cardsCache.map(c => c.id));
  for (const id of [...selectedCards]) {
    if (!validIds.has(id)) selectedCards.delete(id);
  }
  const kindLabel = {note: '便签', reference: '参考图', pin: '决策卡'};
  box.replaceChildren(...cardsCache.map(item => {
    const el = document.createElement('article');
    el.className = 'spatial-card';
    el.dataset.cardId = item.id;
    el.dataset.kind = item.kind || 'note';
    el.dataset.selected = String(selectedCards.has(item.id));
    el.style.left = item.x + 'px';
    el.style.top = item.y + 'px';
    const head = document.createElement('div');
    head.className = 'spatial-card-head mono';
    const badge = document.createElement('span');
    badge.textContent = kindLabel[item.kind] || '卡片';
    const del = makeButton('×', 'spatial-card-del');
    del.title = '移除卡片';
    del.addEventListener('pointerdown', e => e.stopPropagation());
    del.addEventListener('click', e => {
      e.stopPropagation();
      selectedCards.delete(item.id);
      backend?.deleteCanvasCard?.(item.id, item.kind || 'note');
      showToast('已移除画布卡片');
    });
    head.append(badge, del);
    const title = document.createElement('div');
    title.className = 'spatial-card-title';
    title.textContent = item.title || '画布便签';
    el.append(head, title);
    if (item.image || item.imageRef) {
      const img = document.createElement('img');
      img.className = 'spatial-card-img';
      img.alt = item.title || '参考图';
      img.draggable = false;
      if (item.image) {
        img.src = item.image;
      } else {
        const refKey = item.imageRef + ':' + (item.imageHash || '');
        img.dataset.refKey = refKey;
        const cached = refImageCache.get(refKey);
        if (cached) {
          img.src = cached;
        } else {
          img.hidden = true;
          if (!refImagePending.has(refKey) && backend?.referenceAssetData) {
            refImagePending.add(refKey);
            backend.referenceAssetData(item.imageRef, uri => {
              refImagePending.delete(refKey);
              if (!uri) return;
              refImageCache.set(refKey, uri);
              for (const node of document.querySelectorAll('img.spatial-card-img[data-ref-key]')) {
                if (node.dataset.refKey === refKey) {
                  node.src = uri;
                  node.hidden = false;
                }
              }
            });
          }
        }
      }
      el.append(img);
    }
    const body = document.createElement('div');
    body.className = 'spatial-card-body';
    body.textContent = item.body || '';
    el.append(body);
    if ((item.kind || 'note') === 'note') {
      const editCard = () => {
        const area = document.createElement('textarea');
        area.className = 'node-inline-input';
        area.rows = 3;
        area.style.height = 'auto';
        area.style.padding = '6px';
        area.value = item.body || '';
        body.replaceWith(area);
        area.focus();
        const done = commit => {
          const next = area.value.trim();
          area.replaceWith(body);
          if (commit && next !== item.body) {
            item.body = next;
            body.textContent = next;
            backend?.updateCanvasNote?.(item.id, item.title || '画布便签', next);
            showToast('已保存便签内容', 'success');
          }
        };
        area.addEventListener('pointerdown', e => e.stopPropagation());
        area.addEventListener('keydown', e => {
          if (e.key === 'Escape') { e.preventDefault(); done(false); }
          if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); done(true); }
        });
        area.addEventListener('blur', () => done(true));
      };
      body.title = '双击编辑便签内容';
      body.addEventListener('dblclick', e => { e.stopPropagation(); editCard(); });
    }
    el.addEventListener('pointerdown', event => {
      if (event.button !== 0 || event.target.closest('button, textarea, input')) return;
      event.stopPropagation();
      const sx = event.clientX, sy = event.clientY;
      const ox = item.x, oy = item.y;
      let moved = false;
      el.setPointerCapture(event.pointerId);
      const onMove = e => {
        const dx = e.clientX - sx, dy = e.clientY - sy;
        if (!moved && Math.hypot(dx, dy) > 4) {
          moved = true;
          el.classList.add('is-dragging');
          get('spatial-viewport')?.classList.add('is-panning');
        }
        if (!moved) return;
        item.x = Math.round(ox + dx / canvasScale);
        item.y = Math.round(oy + dy / canvasScale);
        el.style.left = item.x + 'px';
        el.style.top = item.y + 'px';
      };
      const onUp = e => {
        el.removeEventListener('pointermove', onMove);
        el.removeEventListener('pointerup', onUp);
        el.removeEventListener('pointercancel', onUp);
        el.classList.remove('is-dragging');
        get('spatial-viewport')?.classList.remove('is-panning');
        if (moved) {
          backend?.moveCanvasCard?.(item.id, item.kind || 'note', item.x, item.y);
          cardsSignature = JSON.stringify(cardsCache.map(c => [c.id, c.kind, c.title, c.body, c.x, c.y, Boolean(c.image)]));
        } else if (e.shiftKey) {
          if (selectedCards.has(item.id)) selectedCards.delete(item.id);
          else selectedCards.add(item.id);
          syncSpatialNodeStates();
        }
      };
      el.addEventListener('pointermove', onMove);
      el.addEventListener('pointerup', onUp);
      el.addEventListener('pointercancel', onUp);
    });
    return el;
  }));
  renderSelectionBar();
}

function renderFeedbackQueue(items) {
  feedbackCache = Array.isArray(items) ? items : [];
  const countEl = get('feedback-count');
  if (countEl) label(countEl, String(feedbackCache.length));
  const listEl = get('fb-list');
  if (!listEl) return;
  if (!feedbackCache.length) {
    listEl.innerHTML = '<div class="fb-empty">暂无待发送反馈<br>点「录制 ●」后操作成品，或在上方直接输入</div>';
    return;
  }
  listEl.replaceChildren(...feedbackCache.map(item => {
    const row = document.createElement('label');
    row.className = 'fb-item';
    const chk = document.createElement('input');
    chk.type = 'checkbox';
    chk.checked = true;
    chk.dataset.fbId = item.id;
    const txt = document.createElement('span');
    txt.className = 'fb-item-text';
    txt.textContent = item.body;
    const del = makeButton('×', 'fb-item-del');
    del.title = '删除此条反馈';
    del.addEventListener('click', e => {
      e.preventDefault();
      e.stopPropagation();
      backend?.removeFeedback?.(item.id);
    });
    row.append(chk, txt, del);
    return row;
  }));
}

function pollHostHealth(protections) {
  const pill = get('host-health-pill');
  if (!pill || !backend?.hostHealth) return;
  const now = Date.now();
  if (now - lastHealthPoll < 12000 && pill.textContent) return;
  lastHealthPoll = now;
  backend.hostHealth(raw => {
    try {
      const h = JSON.parse(raw || '{}');
      const bits = [];
      if (typeof h.memory_mb === 'number') bits.push('RAM ' + (h.memory_mb / 1024).toFixed(1) + 'G');
      if (typeof h.free_gb === 'number') bits.push('磁盘 ' + h.free_gb + 'G');
      if (protections) bits.push('保护 ' + protections + ' 项');
      label(pill, bits.join(' · '));
    } catch {}
  });
}

function renderHome() {
  document.body.classList.toggle('overview-mode', home);
  get('overview').hidden = !home;
  pressed(get('home-tab'), home);
  pressed(byAction('single'), !home && !state.board);
  pressed(byAction('dag'), !home && state.board);
  label(get('task-heading'), state.board ? '任务看板' : '任务执行');
  get('stages').hidden = home || state.board;
  get('dag').hidden = home || !state.board;
  if (!home) {
    if (frameFullscreen) setFrameFullscreen(false);
    return;
  }
  const product = state.product || {};
  const kind = {candidate:'候选',prototype:'原型',baseline:'基线',edit:'人工调整'}[product.kind] || '版本';
  label(get('edition'), product.error ? '版本读取失败，请打开工作室检查' :
    product.count ? '最新' + kind + '   /   共 ' + product.count + ' 个版本' : '当前项目   /   尚无登记版本');
  label(get('product-name'), product.goal || state.project);
  get('product-name').title = product.goal || state.project;
  const open = Boolean(product.count || product.error || state.viewOnly || state.demo);
  const primary = get('primary-product');
  label(primary, open ? '打开工作室  ↗' : '＋  制作新成品');
  primary.disabled = state.gate;
  primary.onclick = () => open ? action('candidates') : action('studio','new');
  const hint = get('focal-hint');
  if (hint) {
    label(hint, product.count ? '当前版本可直接交互体验，双击标题栏全屏，或打开工作室批注验收' :
      '在下方写下你的想法，或先点「制作新成品 / 导入」起手');
  }
  const brief = get('canvas-brief');
  if (brief) brief.hidden = briefDismissed;
  const builds = Array.isArray(product.builds) ? product.builds : [];
  if (builds.length) {
    if (!activeBuildId || !builds.some(b => b.id === activeBuildId)) {
      const preferred = state.demo ? builds[0] : (builds.find(b => b.stable) || builds[0]);
      activeBuildId = preferred.id;
    }
    renderSpatialNodes(builds);
    loadBuildIntoViewport(activeBuildId);
  } else {
    activeBuildId = '';
    renderSpatialNodes([]);
    loadBuildIntoViewport('');
  }
  renderSpatialCards(product.cards || []);
  renderFeedbackQueue(product.feedback || []);
  pollHostHealth(product.protections || 0);
  const frame = get('live-frame');
  if (frame && !frameFullscreen) {
    frame.style.left = liveFramePos.x + 'px';
    frame.style.top = liveFramePos.y + 'px';
  }
  if (!canvasCentered) {
    canvasCentered = true;
    requestAnimationFrame(() => focusCanvas(true, true));
  }
  for (const button of document.querySelectorAll('[data-studio]')) {
    button.disabled = (state.viewOnly && !state.demo) || state.gate;
  }
}

function returnToCanvas() {
  if (!state) return;
  home = true;
  if (state.board) action('single');
  if (state.selected !== null) action('live');
  renderChrome();
}
function openRunView(stageKey = '') {
  if (!state) return;
  if (stageKey) pinnedStage = stageKey;
  home = false;
  if (state.board) action('single');
  renderChrome();
  renderStages();
}
get('home-tab')?.addEventListener('click', returnToCanvas);
get('run-back-canvas')?.addEventListener('click', returnToCanvas);
get('dag-back-canvas')?.addEventListener('click', returnToCanvas);
get('brand-home')?.addEventListener('click', returnToCanvas);
get('show-run')?.addEventListener('click', () => openRunView());
const telemetryCap = document.querySelector('.telemetry-capsule');
if (telemetryCap) {
  telemetryCap.title = '点击打开「任务执行」全景实时页（查看三棒流式思考与日志）';
  telemetryCap.addEventListener('click', event => {
    if (event.target.closest('button')) return;
    if (home) openRunView();
    else returnToCanvas();
  });
}
get('dismiss-brief')?.addEventListener('click', () => {
  briefDismissed = true;
  const brief = get('canvas-brief');
  if (brief) brief.hidden = true;
});

// Spatial Canvas Interactions (Pan, Zoom, Frame Drag, Fullscreen, Multi-select Fusion)
const spatialViewport = get('spatial-viewport');
if (spatialViewport) {
  spatialViewport.addEventListener('pointerdown', event => {
    if (event.button !== 0 && event.button !== 1) return;
    if (event.target.closest('.spatial-node, .spatial-card, .studio-card, .element-inspector, .live-frame')) return;
    event.preventDefault();
    window.getSelection?.()?.removeAllRanges?.();
    cancelCameraAnim();
    const useLasso = (lassoMode || event.shiftKey) && event.button === 0;
    if (useLasso) {
      const rect = spatialViewport.getBoundingClientRect();
      const sx = event.clientX - rect.left;
      const sy = event.clientY - rect.top;
      const lasso = get('lasso-box');
      spatialViewport.classList.add('is-lasso');
      spatialViewport.setPointerCapture(event.pointerId);
      if (lasso) {
        lasso.hidden = false;
        lasso.style.left = sx + 'px';
        lasso.style.top = sy + 'px';
        lasso.style.width = '0px';
        lasso.style.height = '0px';
      }
      const onMove = e => {
        const cx = e.clientX - rect.left;
        const cy = e.clientY - rect.top;
        const x = Math.min(sx, cx), y = Math.min(sy, cy);
        const w = Math.abs(cx - sx), h = Math.abs(cy - sy);
        if (lasso) {
          lasso.style.left = x + 'px';
          lasso.style.top = y + 'px';
          lasso.style.width = w + 'px';
          lasso.style.height = h + 'px';
        }
      };
      const onUp = e => {
        spatialViewport.removeEventListener('pointermove', onMove);
        spatialViewport.removeEventListener('pointerup', onUp);
        spatialViewport.removeEventListener('pointercancel', onUp);
        spatialViewport.classList.remove('is-lasso');
        if (lasso) lasso.hidden = true;
        const cx = e.clientX - rect.left;
        const cy = e.clientY - rect.top;
        const left = rect.left + Math.min(sx, cx);
        const top = rect.top + Math.min(sy, cy);
        const right = rect.left + Math.max(sx, cx);
        const bottom = rect.top + Math.max(sy, cy);
        if (right - left < 8 && bottom - top < 8) return;
        const hits = (el) => {
          const r = el.getBoundingClientRect();
          return r.right >= left && r.left <= right && r.bottom >= top && r.top <= bottom;
        };
        for (const node of get('spatial-nodes')?.children || []) {
          if (hits(node) && node.dataset.buildId) selectedBuilds.add(node.dataset.buildId);
        }
        for (const card of get('spatial-cards')?.children || []) {
          if (hits(card) && card.dataset.cardId) selectedCards.add(card.dataset.cardId);
        }
        syncSpatialNodeStates();
        if (lassoMode) {
          lassoMode = false;
          pressed(get('canvas-lasso'), false);
        }
      };
      spatialViewport.addEventListener('pointermove', onMove);
      spatialViewport.addEventListener('pointerup', onUp);
      spatialViewport.addEventListener('pointercancel', onUp);
      return;
    }
    const startX = event.clientX;
    const startY = event.clientY;
    const origPanX = panX;
    const origPanY = panY;
    spatialViewport.classList.add('is-panning');
    spatialViewport.setPointerCapture(event.pointerId);
    const onMove = e => {
      panX = origPanX + (e.clientX - startX);
      panY = origPanY + (e.clientY - startY);
      applyCanvasTransform();
    };
    const onUp = () => {
      spatialViewport.removeEventListener('pointermove', onMove);
      spatialViewport.removeEventListener('pointerup', onUp);
      spatialViewport.removeEventListener('pointercancel', onUp);
      spatialViewport.classList.remove('is-panning');
    };
    spatialViewport.addEventListener('pointermove', onMove);
    spatialViewport.addEventListener('pointerup', onUp);
    spatialViewport.addEventListener('pointercancel', onUp);
  });
  spatialViewport.addEventListener('wheel', event => {
    if (event.ctrlKey || event.metaKey) {
      event.preventDefault();
      const factor = event.deltaY < 0 ? 1.1 : 0.9;
      zoomCanvasAt(canvasScale * factor, event.clientX, event.clientY);
    } else if (!event.target.closest('.live-frame')) {
      event.preventDefault();
      panX -= event.deltaX;
      panY -= event.deltaY;
      applyCanvasTransform();
    }
  }, {passive: false});
}

const liveFrameHead = get('live-frame-head');
if (liveFrameHead) {
  liveFrameHead.addEventListener('dblclick', event => {
    if (event.target.closest('button')) return;
    if (get('live-frame')?.classList.contains('is-empty')) return;
    setFrameFullscreen(!frameFullscreen);
  });
  liveFrameHead.addEventListener('pointerdown', event => {
    if (frameFullscreen || event.button !== 0 || event.target.closest('button')) return;
    event.preventDefault();
    event.stopPropagation();
    window.getSelection?.()?.removeAllRanges?.();
    const startX = event.clientX;
    const startY = event.clientY;
    const origX = liveFramePos.x;
    const origY = liveFramePos.y;
    const frame = get('live-frame');
    liveFrameHead.setPointerCapture(event.pointerId);
    spatialViewport?.classList.add('is-panning');
    const onMove = e => {
      liveFramePos.x = Math.round(origX + (e.clientX - startX) / canvasScale);
      liveFramePos.y = Math.round(origY + (e.clientY - startY) / canvasScale);
      if (frame) {
        frame.style.left = liveFramePos.x + 'px';
        frame.style.top = liveFramePos.y + 'px';
      }
    };
    const onUp = () => {
      liveFrameHead.removeEventListener('pointermove', onMove);
      liveFrameHead.removeEventListener('pointerup', onUp);
      liveFrameHead.removeEventListener('pointercancel', onUp);
      spatialViewport?.classList.remove('is-panning');
    };
    liveFrameHead.addEventListener('pointermove', onMove);
    liveFrameHead.addEventListener('pointerup', onUp);
    liveFrameHead.addEventListener('pointercancel', onUp);
  });
}

get('toggle-fullscreen')?.addEventListener('click', () => setFrameFullscreen(!frameFullscreen));

// Direct Canvas Element Editing (Live Visual Inspector + Product Title + Frame Resize)
function setEditElementMode(active) {
  editElementMode = Boolean(active);
  const btn = get('toggle-edit-mode');
  if (btn) pressed(btn, editElementMode);
  const iframe = get('live-viewport');
  iframe?.contentWindow?.postMessage({type: 'nxs-edit-mode', enabled: editElementMode}, '*');
  if (!editElementMode) {
    closeElementInspector();
  } else {
    const fbPanel = get('feedback-queue-panel');
    if (fbPanel) fbPanel.hidden = true;
    showToast('已开启元素编辑：点击画布成品内任意元素即可修改（自动软避让）', 'success');
  }
}
get('toggle-edit-mode')?.addEventListener('click', () => setEditElementMode(!editElementMode));
const sourceFields = {
  'el-color': 'color', 'el-bg': 'background-color', 'el-size': 'font-size',
  'el-radius': 'border-radius', 'el-padding': 'padding',
};
let sourceRevision = 0;
let approvedEdit = '';
function canWriteElement() {
  return selectedElementMeta && activeBuildId && activeBuildId === loadedBuildId &&
    (!state?.viewOnly || state?.demo);
}
function sourceStatus(tier, message, diff = '') {
  const panel = get('el-source');
  panel.hidden = !message;
  panel.dataset.tier = tier;
  label(get('el-source-status'), message);
  const preview = get('el-diff');
  preview.hidden = !diff;
  preview.replaceChildren();
  if (!diff) return;
  const lines = document.createDocumentFragment();
  for (const line of diff.split('\n')) {
    const span = document.createElement('span');
    span.className = line.startsWith('+') ? 'add' : line.startsWith('-') ? 'remove' : '';
    span.textContent = line + '\n';
    lines.append(span);
  }
  preview.append(lines);
  preview.scrollTop = preview.scrollLeft = 0;
}
function sourceRequest() {
  if (!selectedElementMeta) return '';
  const {srcAnchor, elementId, selector, initial} = selectedElementMeta;
  const changes = {};
  if (get('el-text').value !== initial['el-text']) changes.text = get('el-text').value;
  for (const [id, property] of Object.entries(sourceFields)) {
    const field = get(id);
    if (field.value === initial[id]) continue;
    if (!field.value || !field.validity.valid) return '';
    changes.styles ||= {};
    changes.styles[property] = field.value + (field.type === 'number' ? 'px' : '');
  }
  return Object.keys(changes).length ? JSON.stringify({srcAnchor, elementId, selector, ...changes}) : '';
}
function invalidateSource() {
  ++sourceRevision;
  approvedEdit = '';
  get('el-preview').disabled = !sourceRequest();
  get('el-apply').disabled = true;
  if (get('el-apply-workspace')) get('el-apply-workspace').disabled = true;
  get('el-dup').disabled = get('el-del').disabled = !canWriteElement() || Boolean(selectedElementMeta?.annotation);
  const invalid = selectedElementMeta && Object.keys(sourceFields).find(id =>
    get(id).value !== selectedElementMeta.initial[id] && (!get(id).value || !get(id).validity.valid));
  sourceStatus('', invalid ? (get(invalid).title || '请检查数字范围及单位') : '');
}
function closeElementInspector() {
  const previous = selectedElementMeta;
  selectedElementMeta = null;
  get('element-inspector').hidden = true;
  invalidateSource();
  if (previous && previous.project === state?.project && !state?.viewOnly)
    backend?.setEditingComponent?.(previous.buildId, '');
}
get('el-insp-close')?.addEventListener('click', closeElementInspector);
for (const id of ['el-text', ...Object.keys(sourceFields)]) {
  get(id)?.addEventListener('input', invalidateSource);
}
get('el-preview')?.addEventListener('click', () => {
  const edit = sourceRequest();
  const buildId = activeBuildId;
  if (!edit || !backend?.previewSourceEdit || buildId !== loadedBuildId) return;
  const rev = ++sourceRevision;
  get('el-preview').disabled = get('el-apply').disabled = true;
  if (get('el-apply-workspace')) get('el-apply-workspace').disabled = true;
  get('el-dup').disabled = get('el-del').disabled = true;
  sourceStatus('', '正在定位源码…');
  backend.previewSourceEdit(buildId, edit, raw => {
    if (rev !== sourceRevision || buildId !== activeBuildId || edit !== sourceRequest()) return;
    let res;
    try { res = JSON.parse(raw); } catch {}
    if (res?.tier === 'visual_annotation') {
      selectedElementMeta.annotation = true;
      sourceStatus(res.tier, res.tier + ' · 无唯一锚点。' + (res.queued ?
        '已自动降级为视觉批注，写入反馈队列。' : '仅作视觉批注预览，未写入队列。'));
      return;
    }
    if (!res?.ok || !['source_anchor', 'html_id'].includes(res.tier)) {
      sourceStatus('', res?.error || '预览失败，请重试');
      get('el-preview').disabled = false;
      return;
    }
    const target = res.tier === 'html_id' ? '#' + res.anchor : res.anchor;
    sourceStatus(res.tier, res.tier + ' · ' + target + (res.diff ? '' : ' · 无源码差异'), res.diff);
    if (res.diff && canWriteElement() && backend.saveSourceEdit) {
      approvedEdit = edit;
      get('el-apply').disabled = false;
      if (get('el-apply-workspace') && !state?.demo && !state?.viewOnly && backend.applySourceEditToWorkspace) {
        get('el-apply-workspace').disabled = false;
      }
    }
  });
});
function onElementSaved(raw, buildId, rev, hotPatch = null) {
  if (rev !== sourceRevision || buildId !== activeBuildId) return;
  let res;
  try { res = JSON.parse(raw); } catch {}
  if (!res?.ok || !res.buildId) {
    invalidateSource();
    sourceStatus('', res?.error || '未能保存变更，请重新预览');
    return;
  }
  const iframe = get('live-viewport');
  const canHotPatch = Boolean(
    hotPatch && iframe && !iframe.hidden && iframe.contentWindow && loadedBuildId === buildId
  );
  if (canHotPatch) {
    iframe.contentWindow.postMessage({
      type: 'nxs-el-patch',
      srcAnchor: hotPatch.srcAnchor || '',
      elementId: hotPatch.elementId || '',
      text: typeof hotPatch.text === 'string' ? hotPatch.text : null,
      styles: hotPatch.styles || null,
    }, '*');
    closeElementInspector();
    activeBuildId = res.buildId;
    loadedBuildId = res.buildId;
  } else {
    closeElementInspector();
    activeBuildId = res.buildId;
    loadedBuildId = '';
    loadBuildIntoViewport(activeBuildId);
  }
  syncSpatialNodeStates();
  const msg = res.workspaceFile
    ? ('已写回 ' + res.workspaceFile + ' 并派生新版 ' + res.buildId.slice(0, 8))
    : (res.immutable ? '已派生不可变编辑版 ' + res.buildId.slice(0, 8) : '已更新演示画面');
  showToast(msg, 'success');
}
get('el-apply')?.addEventListener('click', () => {
  if (!approvedEdit || approvedEdit !== sourceRequest() || !canWriteElement()) return;
  const rev = ++sourceRevision, buildId = activeBuildId;
  let hotPatch = null;
  try { hotPatch = JSON.parse(approvedEdit); } catch {}
  get('el-apply').disabled = true;
  if (get('el-apply-workspace')) get('el-apply-workspace').disabled = true;
  backend.saveSourceEdit(buildId, approvedEdit, raw => onElementSaved(raw, buildId, rev, hotPatch));
});
get('el-apply-workspace')?.addEventListener('click', () => {
  if (!approvedEdit || approvedEdit !== sourceRequest() || !canWriteElement() || state?.demo || state?.viewOnly) return;
  if (!backend?.applySourceEditToWorkspace) return;
  const rev = ++sourceRevision, buildId = activeBuildId;
  let hotPatch = null;
  try { hotPatch = JSON.parse(approvedEdit); } catch {}
  get('el-apply').disabled = true;
  get('el-apply-workspace').disabled = true;
  backend.applySourceEditToWorkspace(buildId, approvedEdit, raw => onElementSaved(raw, buildId, rev, hotPatch));
});

for (const [id, action] of [['el-dup', 'duplicate'], ['el-del', 'delete']]) {
  get(id)?.addEventListener('click', () => {
    if (!canWriteElement() || selectedElementMeta.annotation) return;
    selectedElementMeta.pendingAction = ++sourceRevision;
    get('el-dup').disabled = get('el-del').disabled = true;
    get('live-viewport').contentWindow.postMessage({type: 'nxs-el-action', action}, '*');
  });
}
get('el-ai')?.addEventListener('click', () => {
  if (!selectedElementMeta) return;
  const loc = selectedElementMeta.srcAnchor ? '（源码锚点 `' + selectedElementMeta.srcAnchor + '`）' : '';
  input.value = '请优化画布中元素 `' + selectedElementMeta.selector + '`' + loc + '（当前文本：「' + (get('el-text')?.value || '') + '」）：';
  if (!input.disabled) input.focus();
  showToast('已带上源码与元素上下文，补充要求后回车发送', 'success');
});

window.addEventListener('message', event => {
  const data = event.data || {};
  if (event.source !== get('live-viewport')?.contentWindow || !activeBuildId || loadedBuildId !== activeBuildId) return;
  if (data.type === 'nxs-el-select') {
    selectedElementMeta = {...data, project: state?.project, buildId: activeBuildId, pendingAction: null, annotation: false};
    const insp = get('element-inspector');
    if (!insp) return;
    insp.hidden = false;
    label(get('el-insp-tag'), data.srcAnchor ? ('<' + (data.tag || 'div') + '> · ' + data.srcAnchor) : ('<' + (data.tag || 'div') + '>'));
    if (get('el-text')) get('el-text').value = data.text || '';
    if (get('el-color')) get('el-color').value = data.color || '#14151a';
    if (get('el-bg')) get('el-bg').value = data.bg || '#ffffff';
    if (get('el-size')) get('el-size').value = data.fontSize || 14;
    if (get('el-radius')) get('el-radius').value = data.radius || 0;
    if (get('el-padding')) get('el-padding').value = data.padding || '';
    selectedElementMeta.initial = Object.fromEntries(
      ['el-text', ...Object.keys(sourceFields)].map(id => [id, get(id).value]));
    invalidateSource();
    const avoid = get('el-avoid-badge');
    if (avoid) label(avoid, '避让 · ' + (data.srcAnchor || data.selector || data.tag || '元素').slice(0, 22));
    if (!state?.viewOnly) backend?.setEditingComponent?.(activeBuildId, data.srcAnchor ? ('src:' + data.srcAnchor) : (data.selector || data.tag || ''));
  } else if (data.type === 'nxs-el-saved' && data.html && canWriteElement() &&
             selectedElementMeta.pendingAction === sourceRevision) {
    const buildId = activeBuildId, rev = sourceRevision;
    selectedElementMeta.pendingAction = null;
    backend?.saveBuildHtml?.(buildId, data.html, raw => onElementSaved(raw, buildId, rev));
  } else if (data.type === 'nxs-rec-event' && recordMode && activeBuildId) {
    const sec = Math.max(0, Math.floor((Date.now() - recordStart) / 1000));
    const stamp = String(Math.floor(sec / 60)).padStart(2, '0') + ':' + String(sec % 60).padStart(2, '0');
    const summary = data.summary ? '「' + data.summary + '」' : '';
    const entry = '[' + stamp + '] ' + (data.action || '操作') + ' ' + (data.selector || '') + summary;
    recordedEvents.push({
      op: data.op || '',
      action: data.action || '',
      selector: data.selector || '',
      cssPath: data.cssPath || '',
      tag: data.tag || '',
      inputType: data.inputType || '',
      value: data.value,
      checked: Boolean(data.checked),
      summary: data.summary || '',
    });
    lastCompiledPlan = null;
    updateRecTestButtons();
    backend?.stageFeedback?.(activeBuildId, 'feedback', entry);
  }
});

// Double-click product title on canvas to rename inline
const productNameEl = get('product-name');
if (productNameEl) {
  productNameEl.addEventListener('dblclick', event => {
    event.stopPropagation();
    const orig = productNameEl.textContent || '';
    const editor = document.createElement('input');
    editor.type = 'text';
    editor.className = 'node-inline-input';
    editor.style.maxWidth = '260px';
    editor.value = orig;
    productNameEl.replaceWith(editor);
    editor.focus();
    editor.select();
    const finish = commit => {
      const next = editor.value.trim();
      editor.replaceWith(productNameEl);
      if (commit && next && next !== orig) {
        productNameEl.textContent = next;
        backend?.renameProduct?.(next);
        showToast('已更新成品名称', 'success');
      }
    };
    editor.addEventListener('pointerdown', e => e.stopPropagation());
    editor.addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); finish(true); }
      else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
    });
    editor.addEventListener('blur', () => finish(true));
  });
}

// Drag bottom-right corner of #live-frame to resize freely on canvas
const liveFrameResize = get('live-frame-resize');
if (liveFrameResize) {
  liveFrameResize.addEventListener('pointerdown', event => {
    if (frameFullscreen || event.button !== 0) return;
    event.stopPropagation();
    const frame = get('live-frame');
    if (!frame) return;
    const startX = event.clientX;
    const startY = event.clientY;
    const origW = frame.offsetWidth || liveFrameSize.w;
    const origH = frame.offsetHeight || liveFrameSize.h;
    liveFrameResize.setPointerCapture(event.pointerId);
    spatialViewport?.classList.add('is-panning');
    const onMove = e => {
      liveFrameSize.w = Math.max(360, Math.min(1600, Math.round(origW + (e.clientX - startX) / canvasScale)));
      liveFrameSize.h = Math.max(260, Math.min(1080, Math.round(origH + (e.clientY - startY) / canvasScale)));
      frame.style.width = liveFrameSize.w + 'px';
      frame.style.height = liveFrameSize.h + 'px';
    };
    const onUp = () => {
      liveFrameResize.removeEventListener('pointermove', onMove);
      liveFrameResize.removeEventListener('pointerup', onUp);
      liveFrameResize.removeEventListener('pointercancel', onUp);
      spatialViewport?.classList.remove('is-panning');
    };
    liveFrameResize.addEventListener('pointermove', onMove);
    liveFrameResize.addEventListener('pointerup', onUp);
    liveFrameResize.addEventListener('pointercancel', onUp);
  });
}
get('canvas-zoom-out')?.addEventListener('click', () => zoomCanvasAt((camTarget ? camTarget.s : canvasScale) - 0.16, undefined, undefined, true));
get('canvas-zoom-in')?.addEventListener('click', () => zoomCanvasAt((camTarget ? camTarget.s : canvasScale) + 0.16, undefined, undefined, true));
get('canvas-zoom-reset')?.addEventListener('click', () => zoomCanvasAt(1, undefined, undefined, true));
get('canvas-focus')?.addEventListener('click', () => focusCanvas(true, false));
get('canvas-lasso')?.addEventListener('click', () => {
  lassoMode = !lassoMode;
  pressed(get('canvas-lasso'), lassoMode);
  if (lassoMode) showToast('框选模式已开启：在画布空白处拖动即可框选多个版本与卡片');
});
get('canvas-add-note')?.addEventListener('click', () => {
  const x = Math.round(liveFramePos.x + (liveFrameSize.w || 920) + 32);
  const y = Math.round(liveFramePos.y + (cardsCache.length % 4) * 124);
  backend?.addCanvasNote?.('画布便签', '双击这里写下修改想法或验收要点…', x, y);
  showToast('已在画布右侧添加便签卡片', 'success');
});
get('canvas-add-ref')?.addEventListener('click', () => {
  backend?.addReferenceImage?.(id => {
    if (id) showToast('已添加参考图卡片到画布', 'success');
  });
});

// Live Experience Recorder & Pending Feedback Panel (Q8)
function setRecordMode(active) {
  recordMode = Boolean(active);
  const btn = get('toggle-record');
  if (btn) {
    pressed(btn, recordMode);
    label(btn, recordMode ? '停止录制 ■' : '录制 ●');
  }
  get('rec-status-dot')?.classList.toggle('is-recording', recordMode);
  get('live-viewport')?.contentWindow?.postMessage({type: 'nxs-record-mode', enabled: recordMode}, '*');
  if (recordMode) {
    recordStart = Date.now();
    recordedEvents = [];
    lastCompiledPlan = null;
    updateRecTestButtons();
    const statusEl = get('rec-test-status');
    if (statusEl) statusEl.hidden = true;
    const panel = get('feedback-queue-panel');
    if (panel) panel.hidden = false;
    pressed(get('toggle-feedback-queue'), true);
    showToast('已开始录制体验：点击与输入将同步记入清单，并可一键转译为 Playwright 验收计划', 'success');
  } else {
    showToast('已停止录制，可生成验收计划试跑，或打包发给 AI');
  }
}
function updateRecTestButtons() {
  const hasEvents = recordedEvents.length > 0;
  const genBtn = get('fb-gen-test');
  const runBtn = get('fb-run-test');
  if (genBtn) genBtn.disabled = !hasEvents || !backend?.compileRecordedTest;
  if (runBtn) runBtn.disabled = !hasEvents || !backend?.runRecordedTest || Boolean(state?.demo || state?.viewOnly);
}
function showRecTestStatus(text) {
  const el = get('rec-test-status');
  if (!el) return;
  el.hidden = !text;
  label(el, text || '');
}
get('toggle-record')?.addEventListener('click', () => setRecordMode(!recordMode));
get('toggle-feedback-queue')?.addEventListener('click', () => {
  const panel = get('feedback-queue-panel');
  if (!panel) return;
  panel.hidden = !panel.hidden;
  pressed(get('toggle-feedback-queue'), !panel.hidden);
  if (!panel.hidden) {
    const insp = get('element-inspector');
    if (insp) insp.hidden = true;
  }
});
get('fb-panel-close')?.addEventListener('click', () => {
  const panel = get('feedback-queue-panel');
  if (panel) panel.hidden = true;
  pressed(get('toggle-feedback-queue'), false);
});
function addManualFeedback() {
  const field = get('fb-note-input');
  const text = field?.value.trim();
  if (!text) return;
  backend?.stageFeedback?.(activeBuildId || (buildsCache[0]?.id || 'demo-v2'), 'feedback', text);
  field.value = '';
  showToast('已加入待发送反馈清单', 'success');
}
get('fb-note-add')?.addEventListener('click', addManualFeedback);
get('fb-note-input')?.addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); addManualFeedback(); }
});
get('fb-clear')?.addEventListener('click', () => {
  for (const item of [...feedbackCache]) backend?.removeFeedback?.(item.id);
  recordedEvents = [];
  lastCompiledPlan = null;
  updateRecTestButtons();
  showRecTestStatus('');
  showToast('已清空待发送反馈与录制步骤');
});
get('fb-gen-test')?.addEventListener('click', () => {
  if (!recordedEvents.length || !backend?.compileRecordedTest || !activeBuildId) return;
  const payload = JSON.stringify({
    events: recordedEvents,
    task: '画布录制验收（' + recordedEvents.length + ' 步操作）',
  });
  showRecTestStatus('正在编译录制操作流为验收计划…');
  backend.compileRecordedTest(activeBuildId, payload, raw => {
    let res;
    try { res = JSON.parse(raw || '{}'); } catch { res = {}; }
    if (!res.ok) {
      showRecTestStatus('生成失败：' + (res.error || '未知错误'));
      showToast(res.error || '生成验收计划失败');
      return;
    }
    lastCompiledPlan = res.plan || null;
    const savedHint = res.planPath ? (' · 已保存 ' + res.planPath) : '';
    showRecTestStatus('已生成 ' + res.actionsCount + ' 步 Playwright 验收计划' + savedHint);
    showToast('已生成可执行 Playwright 验收计划', 'success');
  });
});
get('fb-run-test')?.addEventListener('click', () => {
  if (!recordedEvents.length || !backend?.runRecordedTest || !activeBuildId || state?.demo || state?.viewOnly) return;
  const runBtn = get('fb-run-test');
  if (runBtn) runBtn.disabled = true;
  showRecTestStatus('正在离线浏览器中回放验收…');
  const payload = JSON.stringify(lastCompiledPlan ? {plan: lastCompiledPlan} : {events: recordedEvents});
  backend.runRecordedTest(activeBuildId, payload, raw => {
    updateRecTestButtons();
    let res;
    try { res = JSON.parse(raw || '{}'); } catch { res = {}; }
    if (!res.ok) {
      showRecTestStatus('试跑失败：' + (res.error || '未知错误'));
      showToast(res.error || '离线验收试跑失败');
      return;
    }
    if (res.passed) {
      showRecTestStatus('✔ 离线回放通过（' + res.actionsCount + ' 步，' + res.runs + ' 轮实测）');
      showToast('录制验收回放通过', 'success');
    } else {
      showRecTestStatus('✘ 回放未通过：' + (res.failure || '验收断言失败'));
      showToast('录制验收回放未通过');
    }
  });
});
get('fb-send-all')?.addEventListener('click', () => {
  const listEl = get('fb-list');
  const checked = [...(listEl?.querySelectorAll('input[type="checkbox"]:checked') || [])].map(el => el.dataset.fbId);
  const picked = feedbackCache.filter(f => checked.includes(f.id));
  if (!picked.length) {
    showToast('请至少勾选一条反馈再发送');
    return;
  }
  const lines = picked.map((f, i) => (i + 1) + '. ' + f.body).join('\n');
  input.value = '基于以下实测体验反馈优化当前成品：\n' + lines;
  for (const f of picked) backend?.removeFeedback?.(f.id);
  const panel = get('feedback-queue-panel');
  if (panel) panel.hidden = true;
  pressed(get('toggle-feedback-queue'), false);
  if (recordMode) setRecordMode(false);
  if (!input.disabled) input.focus();
  showToast('已打包 ' + picked.length + ' 条反馈填入指令栏，回车即可发送', 'success');
});

get('clear-selection')?.addEventListener('click', () => {
  selectedBuilds.clear();
  selectedCards.clear();
  syncSpatialNodeStates();
});
get('blend-selected')?.addEventListener('click', () => {
  if (selectedBuilds.size + selectedCards.size < 2) return;
  const chosenBuilds = buildsCache.filter(b => selectedBuilds.has(b.id));
  const chosenCards = cardsCache.filter(c => selectedCards.has(c.id));
  const parts = [];
  if (chosenBuilds.length) {
    parts.push('版本：' + chosenBuilds.map(b => (b.shortId || b.id) + '（' + (b.goal || '未命名') + '）').join(' + '));
  }
  if (chosenCards.length) {
    parts.push('画布卡片：' + chosenCards.map(c => c.title + '（' + (c.body || '').slice(0, 40) + '）').join(' + '));
  }
  input.value = '融合以下画布内容的优点并生成新候选版本：\n' + parts.join('\n');
  selectedBuilds.clear();
  selectedCards.clear();
  syncSpatialNodeStates();
  if (!input.disabled) input.focus();
  showToast('已填入融合指令，可微调后回车发送', 'success');
});
window.addEventListener('resize', () => {
  if (home && !frameFullscreen) focusCanvas(false, true);
});
for (const button of document.querySelectorAll('[data-studio]')) {
  button.onclick = () => action('studio', button.dataset.studio);
}

function setIsland(active) {
  islandMode = active;
  const island = get('dynamic-island');
  island.hidden = !active;
  document.body.classList.toggle('island-mode', active);
  for (const id of ['top-bar', 'main-workspace-shell', 'dock']) get(id).inert = active;
  const nav = document.querySelector('.workspace-actions');
  if (nav) nav.inert = active;
  if (active) { motion.wave(null); island.focus(); }
  else {
    const waiting = state?.stages.find(stage => stage.status === 'running' && !stage.log && !stage.error);
    if (waiting && !state.board) motion.wave(cards.get(waiting.key)?.wave);
    get('background-mode').focus();
  }
}

function updateTimer() {
  if (!state) return;
  const seconds = state.started ? Date.now() / 1000 - state.started : state.elapsed;
  const elapsed = Math.max(0, Math.floor(seconds));
  const clock = String(Math.floor(elapsed / 60)).padStart(2, '0') + ':' + String(elapsed % 60).padStart(2, '0');
  label(get('timer'), clock);
  label(get('island-time'), clock);
}

function newStage(stage) {
  const card = get('stage-template').content.firstElementChild.cloneNode(true);
  const pick = selector => card.querySelector(selector);
  card.dataset.key = stage.key;
  const ui = {
    card, index: pick('.stage-index'), name: pick('.stage-name'), baton: pick('.baton-badge'),
    status: pick('.stage-status > span'), radar: pick('.radar-dot'), check: pick('.status-check'),
    model: pick('.stage-model'), nextEngine: pick('.stage-next'), meta: pick('.stage-meta'),
    scroll: pick('.stage-body'), empty: pick('.stage-empty'), stream: pick('.stage-stream'),
    caret: pick('.typing-caret'), artifact: pick('.artifact'), inspect: pick('.inspect-stage'),
    scrollBottom: pick('.scroll-bottom'), wave: pick('.wait-wave'), retry: pick('.retry-banner'),
  };
  ui.inspect.addEventListener('click', () => openInspector(stage.key));
  const syncScrollBtn = () => {
    const gap = ui.scroll.scrollHeight - ui.scroll.clientHeight - ui.scroll.scrollTop;
    ui.scrollBottom.hidden = ui.stream.hidden || gap < 48;
  };
  ui.scroll.addEventListener('scroll', syncScrollBtn, {passive: true});
  ui.scrollBottom.addEventListener('click', () => {
    ui.scroll.scrollTo({top: ui.scroll.scrollHeight, behavior: 'smooth'});
    ui.scrollBottom.hidden = true;
  });
  ui.syncScrollBtn = syncScrollBtn;
  get('stages').append(card);

  const link = makeButton(String(stage.index).padStart(2, '0') + ' ' + stage.name, 'stage-link');
  link.addEventListener('click', () => {
    pinnedStage = stage.key;
    if (state.board) action('single');
    renderStages();
    if (get('stages').clientWidth <= 730) ui.card.scrollIntoView({block: 'nearest'});
  });
  link.replaceChildren(document.createElement('b'),document.createElement('strong'),
                       document.createElement('small'),document.createElement('span'));
  get('stage-links').append(link);
  ui.link = link;
  return ui;
}

get('follow-stage').onclick = () => {
  pinnedStage = null;
  renderStages();
};

const stageStates = {idle:'待命', running:'执行中', done:'已完成', failed:'失败', blocked:'受阻',
  aborted:'中止', cancelled:'已取消', skipped:'已跳过', pending:'等待中', retry:'返工中'};

function renderStages() {
  pressed(get('follow-stage'), !pinnedStage);
  for (const [key, ui] of cards) {
    if (!state.stages.some(stage => stage.key === key)) {
      ui.card.remove();
      ui.link.remove();
      cards.delete(key);
      if (pinnedStage === key) pinnedStage = null;
    }
  }
  const focus = pinnedStage || state.stages.find(stage => stage.baton && stage.status === 'running')?.key ||
    state.stages.find(stage => stage.status === 'running')?.key ||
    (state.retry && lastRunningKey) ||
    state.stages.findLast(stage => stage.status !== 'idle')?.key || state.stages[0]?.key;
  for (const stage of state.stages) {
    if (!cards.has(stage.key)) cards.set(stage.key, newStage(stage));
    const ui = cards.get(stage.key);
    const active = stage.key === focus;
    const running = stage.status === 'running';
    const retrying = active && (state.retry || ['repair', 'repairing'].includes(state.phase));
    ui.card.classList.toggle('is-active', active);
    ui.card.classList.toggle('is-done', stage.status === 'done');
    ui.card.classList.toggle('is-fault', !retrying && faults.has(stage.status));
    ui.card.classList.toggle('is-retry', Boolean(retrying));
    ui.card.dataset.status = stage.status;
    pressed(ui.link, active);
    label(ui.index, String(stage.index).padStart(2, '0'));
    label(ui.name, stage.name);
    ui.baton.hidden = !(active && running && stage.baton);
    ui.radar.hidden = !running || Boolean(retrying);
    ui.check.hidden = stage.status !== 'done' || Boolean(retrying);
    const status = retrying ? '返工中' : stageStates[stage.status] || stage.status;
    label(ui.status, status + (stage.attempt > 1 ? ' · 第 ' + stage.attempt + ' 次' : ''));
    ui.link.dataset.status = stage.status;
    label(ui.link.children[0], String(stage.index).padStart(2, '0'));
    label(ui.link.children[1], stage.name);
    label(ui.link.children[2], status);
    label(ui.link.children[3], stage.engine);
    ui.link.title = stage.role + ' · ' + stage.engine;
    ui.retry.hidden = !retrying;
    if (retrying) {
      const retry = state.retry;
      ui.retry.style.setProperty('--retry-offset', retry ? (100 * (1 - retry.remaining / retry.duration)) + '%' : '30%');
      label(ui.retry.lastElementChild, retry ? retry.label : '验收未通过，正在返工');
    }
    label(ui.model, stage.role + ' · ' + stage.engine);
    ui.model.title = ui.model.textContent;
    ui.nextEngine.hidden = stage.selectedEngine === stage.engine;
    label(ui.nextEngine, '下次 · ' + stage.selectedEngine);
    label(ui.meta, [stage.elapsed ? stage.elapsed.toFixed(1) + 's' : '', stage.lines ? stage.lines + ' 行' : ''].filter(Boolean).join(' · '));
    label(ui.artifact, stage.artifact || stage.stamp);
    ui.artifact.title = ui.artifact.textContent;
    const content = stage.log || stage.error;
    const hadText = Boolean(ui.stream.textContent);
    const follows = ui.scroll.scrollHeight - ui.scroll.clientHeight - ui.scroll.scrollTop < 38;
    if (content !== ui.stream.textContent) {
      const previousText = ui.stream.textContent;
      const interactive = content && active && running && !state.board && !islandMode;
      if (interactive && hadText && content !== previousText) {
        const offset = content.lastIndexOf('\n') + 1;
        const last = document.createElement('span');
        last.className = 'stream-line';
        last.textContent = content.slice(offset);
        ui.stream.replaceChildren(document.createTextNode(content.slice(0, offset)), last);
        motion.stream(last, true);
      } else {
        label(ui.stream, content);
      }
      if (content && !hadText && active && running) {
        motion.stream(ui.stream, true);
        const beam = document.createElement('span');
        beam.className = 'scanline';
        ui.card.append(beam);
        setTimeout(() => beam.remove(), 600);
      }
    }
    ui.stream.hidden = !content;
    ui.empty.hidden = Boolean(content);
    const empty = running ? '等待首段输出' : stage.status === 'idle' ? '等待任务进入这一阶段' : '暂无阶段输出';
    label(ui.empty.lastElementChild, empty);
    ui.caret.hidden = !(active && running && content);
    ui.inspect.disabled = !state.run && !content;
    if (follows && running && content) ui.scroll.scrollTop = ui.scroll.scrollHeight;
    ui.scroll.classList.toggle('tail-overflow', running && ui.scroll.scrollHeight > ui.scroll.clientHeight + 18);
    ui.syncScrollBtn();
  }
}

function renderTimeline() {
  get('river-bar').style.width = Math.round(state.progress * 100) + '%';
  get('timeline-live').hidden = state.selected === null;
  label(get('timeline-label'), state.selected === null ? '时间河' : '检查点 ' + String(state.selected).padStart(2, '0'));
  const signature = JSON.stringify([state.ticks, state.human, state.selected]);
  if (signature === pinSignature) return;
  pinSignature = signature;
  get('pin-tooltip').hidden = true;
  const pins = state.ticks.map((tick, index) => {
    const pin = makeButton('', 'pin');
    pin.setAttribute('aria-label', '检查点 ' + tick.index + ' ' + tick.label);
    pressed(pin, state.selected === tick.index);
    attachPinTooltip(pin, tick.label);
    pin.addEventListener('click', () => action('checkpoint', index));
    pin.addEventListener('dblclick', () => {
      action('resumeCommand', index);
      showToast('已复制续跑命令', 'success');
    });
    return pin;
  });
  state.human.forEach((item, index) => {
    const pin = makeButton('', 'pin shadow');
    const title = '人工修改 · ' + item.count + ' 个文件 · ' + item.ts;
    pin.setAttribute('aria-label', title);
    attachPinTooltip(pin, title);
    pin.addEventListener('click', () => action('shadow', index));
    pins.push(pin);
  });
  get('pins').replaceChildren(...pins);
}

function attachPinTooltip(pin, text) {
  const tooltip = get('pin-tooltip');
  const show = () => {
    const rect = pin.getBoundingClientRect();
    tooltip.textContent = text;
    tooltip.hidden = false;
    const half = tooltip.offsetWidth / 2 + 6;
    tooltip.style.left = Math.max(half, Math.min(innerWidth - half, rect.left + rect.width / 2)) + 'px';
    tooltip.style.top = rect.top - 3 + 'px';
  };
  const hide = () => { tooltip.hidden = true; };
  pin.addEventListener('pointerenter', show);
  pin.addEventListener('pointerleave', hide);
  pin.addEventListener('focus', show);
  pin.addEventListener('blur', hide);
}

function renderQueue() {
  const signature = JSON.stringify([state.queue, state.queueSize]);
  if (signature === queueSignature) return;
  queueSignature = signature;
  const items = [...state.queue];
  if (state.queueSize > items.length) items.push('+' + (state.queueSize - items.length));
  get('queue').hidden = !items.length;
  get('queue').replaceChildren(...items.map(text => {
    const item = document.createElement('span');
    item.className = 'queue-item floating-glass';
    item.textContent = text;
    item.title = text;
    return item;
  }));
}

let scale = 1;
function zoomGraph(step) {
  scale = step ? Math.max(0.5, Math.min(2, scale + step)) : 1;
  get('dag-graph').style.zoom = String(scale);
  label(get('reset-scale'), Math.round(scale*100) + '%');
  get('less').disabled = scale <= 0.5;
  get('more').disabled = scale >= 2;
}
get('less').onclick = () => zoomGraph(-0.25);
get('more').onclick = () => zoomGraph(0.25);
get('reset-scale').onclick = () => zoomGraph(0);

function renderDag() {
  label(get('dag-count'), state.dag.length + ' 项任务');
  const progEl = get('dag-progress');
  const prog = state.dagProgress || {};
  if (progEl) {
    if (prog.total > 0) {
      const parts = [prog.done + '/' + prog.total + ' 已完成'];
      if (prog.running > 0) {
        parts.push(prog.running > 1 ? (prog.running + ' 并发运行中') : '1 运行中');
        if (Array.isArray(prog.activeTitles) && prog.activeTitles.length) {
          parts.push(prog.activeTitles.join(' / '));
        }
      } else if (prog.failed > 0 || prog.blocked > 0) {
        if (prog.failed > 0) parts.push(prog.failed + ' 失败');
        if (prog.blocked > 0) parts.push(prog.blocked + ' 阻断');
      }
      label(progEl, parts.join(' · '));
      progEl.classList.toggle('is-running', prog.running > 0);
      progEl.hidden = false;
    } else {
      progEl.hidden = true;
      progEl.classList.remove('is-running');
    }
  }
  get('reset-scale').parentElement.hidden = !state.dag.length;
  const batches = JSON.stringify(state.dagBatches);
  if (dagBatchSignature !== batches) {
    dagBatchSignature = batches;
    dagHistory.replaceChildren(...state.dagBatches.map(batch => new Option(batch.title, batch.id)));
  }
  dagHistory.hidden = !state.dagBatches.length;
  dagHistory.value = state.dagBatch;
  const signature = JSON.stringify(state.dag);
  if (dagSignature === signature) return;
  dagSignature = signature;
  const graph = get('dag-graph');
  graph.replaceChildren();
  get('dag-empty').hidden = Boolean(state.dag.length);
  if (!state.dag.length) return;
  const width = Math.max(...state.dag.map(card => card.x + 218));
  const height = Math.max(...state.dag.map(card => card.y + 94));
  graph.style.width = width + 'px';
  graph.style.height = height + 'px';
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.classList.add('dag-lines');
  svg.setAttribute('width', width);
  svg.setAttribute('height', height);
  svg.setAttribute('aria-hidden', 'true');
  graph.append(svg);
  const positions = new Map(state.dag.map(card => [card.id, card]));
  for (const card of state.dag) {
    for (const dependency of card.deps) {
      const source = positions.get(dependency);
      if (!source) continue;
      const fromX = source.x + 190;
      const fromY = source.y + 33;
      const toY = card.y + 33;
      const mid = (fromX + card.x) / 2;
      const edge = document.createElementNS(ns, 'path');
      const curve = ['M', fromX, fromY, 'C', mid, fromY, mid, toY, card.x, toY].join(' ');
      edge.setAttribute('d', curve);
      svg.append(edge);
      if (source.status === 'running' || card.status === 'running') {
        edge.classList.add('dag-active-edge');
        const packet = document.createElementNS(ns, 'circle');
        packet.classList.add('dag-packet');
        packet.setAttribute('r', '3.3');
        packet.style.offsetPath = 'path("' + curve + '")';
        svg.append(packet);
      }
    }
    const node = makeButton('', 'dag-node');
    const title = document.createElement('strong');
    const meta = document.createElement('small');
    title.textContent = card.title;
    meta.textContent = [card.kindText, card.statusText].filter(Boolean).join(' · ');
    meta.className = 'mono';
    node.append(title, meta);
    node.title = [card.title, card.detail].filter(Boolean).join('\n');
    node.dataset.status = card.status;
    node.style.left = card.x + 'px';
    node.style.top = card.y + 'px';
    node.addEventListener('click', () => openDagDetail(card.id));
    graph.append(node);
  }
}

function openDagDetail(cardId) {
  const request = store ? store.nextTicket('dag') : ++dagRequest;
  const batch = state.dagBatch;
  backend.dagDetails(cardId, payload => {
    if ((store ? !store.isLatestTicket('dag', request) : request !== dagRequest) || !state.board || state.dagBatch !== batch ||
        !state.dag.some(card => card.id === cardId)) return;
    const card = JSON.parse(payload);
    if (!card.title) return;
    label(get('dag-detail-title'), card.title);
    label(get('dag-detail-status'), card.status);
    const sections = [
      ['目标', card.goal], ['验收标准', card.acceptance], ['测试建议', card.tests],
      ['运行状态', card.detail], ['结果', card.result?.summary],
      ['证据', Array.isArray(card.result?.evidence) ? card.result.evidence.join('\n') : ''],
    ];
    const body = get('dag-detail-body');
    body.replaceChildren();
    for (const [heading, text] of sections) {
      if (!text) continue;
      const section = document.createElement('section');
      const title = document.createElement('h3');
      const content = document.createElement('p');
      title.textContent = heading;
      content.textContent = text;
      section.append(title, content);
      body.append(section);
    }
    const log = get('dag-run-log');
    log.hidden = !card.run;
    log.onclick = () => {
      dagDetail.close();
      action('dagRun', cardId);
    };
    const retryBox = get('dag-retry-box');
    const retryHint = get('dag-retry-hint');
    const retryBtn = get('dag-retry-btn');
    if (retryBox && retryBtn) {
      retryBox.hidden = !card.canRetry;
      if (retryHint) retryHint.value = '';
      retryBtn.disabled = false;
      retryBtn.onclick = () => {
        if (!backend?.retryDagCard) return;
        retryBtn.disabled = true;
        const hint = retryHint ? retryHint.value.trim() : '';
        backend.retryDagCard(cardId, hint, ok => {
          retryBtn.disabled = false;
          if (ok) {
            dagDetail.close();
            showToast('已启动单卡原地重跑（复用已完成上游）', 'success');
          } else {
            showToast('当前无法发起重跑，请先处理待决事项或切回执行项目');
          }
        });
      };
    }
    if (!dagDetail.open) dagDetail.showModal();
  });
}

dagHistory.addEventListener('change', () => { if (store) store.nextTicket('dag'); else dagRequest++; action('dagBatch', dagHistory.value); });
get('close-dag-detail').addEventListener('click', () => dagDetail.close());

let lastInspectPoll = 0;

function refreshOpenInspector() {
  if (!backend || !inspector.open || !inspected || inspectTab !== 'log') return;
  const now = Date.now();
  if (now - lastInspectPoll < 450) return;
  lastInspectPoll = now;
  const stageObj = state?.stages?.find(s => s.key === inspected);
  if (stageObj) label(get('inspect-title'), stageObj.name || '');
  if (state?.run) label(get('inspect-run'), state.run);
  const request = store ? store.nextTicket('inspect') : ++inspectRequest;
  backend.inspect(inspected, 'log', text => {
    if (!inspector.open || (store ? !store.isLatestTicket('inspect', request) : request !== inspectRequest) || inspectTab !== 'log') return;
    const body = get('inspect-body');
    const next = text || '暂无阶段日志';
    if (body.textContent === next) return;
    const atBottom = body.scrollHeight - body.clientHeight - body.scrollTop < 48;
    get('copy').disabled = !text;
    body.textContent = next;
    if (atBottom) body.scrollTop = body.scrollHeight;
  });
}

function openInspector(key) {
  if (!backend) return;
  inspected = key;
  lastInspectPoll = Date.now();
  label(get('inspect-title'), state.stages.find(stage => stage.key === key)?.name || '');
  label(get('inspect-run'), state.run);
  inspector.showModal();
  changeInspectTab('log');
}

function changeInspectTab(tab) {
  inspectTab = tab;
  const request = store ? store.nextTicket('inspect') : ++inspectRequest;
  for (const button of inspector.querySelectorAll('[data-tab]')) pressed(button, button.dataset.tab === tab);
  const body = get('inspect-body');
  body.textContent = '正在读取…';
  get('copy').disabled = true;
  backend.inspect(inspected, tab, text => {
    if (!inspector.open || (store ? !store.isLatestTicket('inspect', request) : request !== inspectRequest) || inspectTab !== tab) return;
    get('copy').disabled = !text;
    if (tab !== 'diff' || !text) {
      body.textContent = text || {log: '暂无阶段日志', diff: '暂无运行差异', artifact: '暂无阶段产物'}[tab];
      return;
    }
    const fragment = document.createDocumentFragment();
    for (const line of text.split('\n')) {
      const row = document.createElement('span');
      if (/^(diff |@@ |\+\+\+ |--- )/.test(line)) row.className = 'diff-header';
      else if (line.startsWith('+')) row.className = 'diff-add';
      else if (line.startsWith('-')) row.className = 'diff-remove';
      row.textContent = line + '\n';
      fragment.append(row);
    }
    body.replaceChildren(fragment);
    body.scrollTop = 0;
  });
}

const tasteDialog = get('taste-memory');
get('taste-close')?.addEventListener('click', () => tasteDialog?.close());

function renderTasteMemories(payload) {
  const body = get('taste-body');
  if (!body) return;
  if (!payload?.ok || !Array.isArray(payload.entries)) {
    label(get('taste-summary'), payload?.error || '无法读取项目记忆库');
    body.replaceChildren();
    return;
  }
  const entries = payload.entries;
  const approvedCount = entries.filter(e => e.status === 'approved').length;
  const pendingCount = entries.filter(e => e.status === 'pending').length;
  const addedHint = payload.added ? (' · 新增 ' + payload.added + ' 条待审') : '';
  label(get('taste-summary'), '共 ' + entries.length + ' 条 · 已启用 ' + approvedCount + ' · 待审核 ' + pendingCount + addedHint);

  if (!entries.length) {
    const empty = document.createElement('p');
    empty.className = 'taste-meta';
    empty.textContent = '暂无蒸馏出的品味或防坑记忆。在 ShadowWatcher 捕获人类手改或任务完成后会自动提炼待审规则。';
    body.replaceChildren(empty);
    return;
  }

  const frag = document.createDocumentFragment();
  for (const item of entries) {
    const card = document.createElement('section');
    card.className = 'taste-card';
    card.dataset.id = item.id;

    const head = document.createElement('div');
    head.className = 'taste-head';
    const title = document.createElement('strong');
    title.className = 'mono';
    title.textContent = item.id;
    const badge = document.createElement('span');
    badge.className = 'taste-badge';
    badge.dataset.status = item.status;
    badge.textContent = item.status === 'approved' ? '已启用' : item.status === 'disabled' ? '已停用' : '待审核';
    head.append(title, badge);

    const rule = document.createElement('p');
    rule.className = 'taste-rule';
    rule.textContent = item.rule;

    const meta = document.createElement('p');
    meta.className = 'taste-meta';
    const skillNote = item.promotedSkillPath ? (' · Skill: ' + item.promotedSkillPath) : '';
    meta.textContent = '触发：' + (item.trigger || '通用') + ' · 来源：' + (item.source || 'shadow') + skillNote;

    const actions = document.createElement('div');
    actions.className = 'taste-actions';
    const canManage = Boolean(payload.canManage && backend?.setTasteMemoryStatus);
    if (item.status !== 'approved') {
      const approveBtn = makeButton('批准启用', 'mag-btn bordered primary-btn');
      approveBtn.disabled = !canManage;
      approveBtn.onclick = () => {
        approveBtn.disabled = true;
        backend.setTasteMemoryStatus(item.id, 'approved', raw => {
          let next;
          try { next = JSON.parse(raw || '{}'); } catch { next = {}; }
          if (next.ok) {
            renderTasteMemories({ok: true, added: 0, entries: next.entries || [], canManage: payload.canManage});
            showToast('已启用记忆 ' + item.id, 'success');
          } else {
            approveBtn.disabled = false;
            showToast(next.error || '更新记忆状态失败');
          }
        });
      };
      actions.append(approveBtn);
    }
    if (item.status === 'approved' && backend?.promoteTasteMemory) {
      const promoteBtn = makeButton(
        item.promotedSkillPath ? '同步 Skill' : '晋升为 Skill',
        'mag-btn bordered'
      );
      promoteBtn.disabled = !canManage;
      promoteBtn.onclick = () => {
        promoteBtn.disabled = true;
        backend.promoteTasteMemory(item.id, raw => {
          let next;
          try { next = JSON.parse(raw || '{}'); } catch { next = {}; }
          if (next.ok) {
            renderTasteMemories({ok: true, added: 0, entries: next.entries || [], canManage: payload.canManage});
            showToast('已写入正式 Skill：' + (next.skillPath || item.id), 'success');
          } else {
            promoteBtn.disabled = false;
            showToast(next.error || '晋升 Skill 失败');
          }
        });
      };
      actions.append(promoteBtn);
    }
    if (item.status !== 'disabled') {
      const disableBtn = makeButton('停用', 'mag-btn bordered');
      disableBtn.disabled = !canManage;
      disableBtn.onclick = () => {
        disableBtn.disabled = true;
        backend.setTasteMemoryStatus(item.id, 'disabled', raw => {
          let next;
          try { next = JSON.parse(raw || '{}'); } catch { next = {}; }
          if (next.ok) {
            renderTasteMemories({ok: true, added: 0, entries: next.entries || [], canManage: payload.canManage});
            showToast('已停用记忆 ' + item.id);
          } else {
            disableBtn.disabled = false;
            showToast(next.error || '更新记忆状态失败');
          }
        });
      };
      actions.append(disableBtn);
    }

    card.append(head, rule, meta, actions);
    frag.append(card);
  }
  body.replaceChildren(frag);
}

function showTasteMemories() {
  if (!tasteDialog || !backend?.tasteMemories) return;
  const req = store ? store.nextTicket('taste') : 0;
  label(get('taste-summary'), '正在提炼并加载记忆库…');
  get('taste-body')?.replaceChildren();
  if (!tasteDialog.open) tasteDialog.showModal();
  backend.tasteMemories(raw => {
    if (store && !store.isLatestTicket('taste', req)) return;
    let data;
    try { data = JSON.parse(raw || '{}'); } catch { data = {}; }
    renderTasteMemories(data);
  });
}
window.__nxsOpenTasteMemories = showTasteMemories;

function toggleCommandPalette(scope) {
  if (engineDialog.open) return;
  if (commandDialog.open) { commandDialog.close(); return; }
  if (inspector.open) inspector.close();
  if (islandMode) setIsland(false);
  const version = ++paletteVersion;
  const projectsOnly = scope === 'projects';
  commandDialog.setAttribute('aria-label', projectsOnly ? '切换项目' : '命令面板');
  commandInput.placeholder = projectsOnly ? '搜索项目或目录…' : '输入命令或项目名…';
  commandInput.setAttribute('aria-label', projectsOnly ? '搜索项目' : '搜索命令');
  commandInput.value = '';
  commands = [];
  renderCommands();
  commandDialog.showModal();
  commandInput.focus();
  motion.pressKey(byAction('palette').querySelector('kbd'));
  backend.commands(scope, payload => {
    if (!commandDialog.open || version !== paletteVersion) return;
    commands = JSON.parse(payload);
    renderCommands();
  });
}

function openEngineSettings() {
  if (engineDialog.open) return;
  if (commandDialog.open) commandDialog.close();
  if (inspector.open) inspector.close();
  const session = ++settingsSession;
  routeList.replaceChildren();
  engineFeedback.dataset.status = '';
  label(engineFeedback, '正在读取…');
  engineDialog.showModal();
  backend.engineRoutes(payload => {
    if (!engineDialog.open || settingsSession !== session) return;
    const routes = JSON.parse(payload);
    const toggle = get('allow-uncontained-toggle');
    if (toggle) toggle.checked = Boolean(routes[0]?.allowUncontained);
    for (const route of routes) {
      const row = document.createElement('section');
      row.className = 'engine-route';
      row.dataset.role = route.key;
      const title = document.createElement('h3');
      title.textContent = route.name;
      const controls = document.createElement('div');
      const options = document.createElement('div');
      options.className = 'engine-options';
      options.setAttribute('role', 'group');
      options.setAttribute('aria-label', route.name + '引擎');
      for (const option of route.options) {
        const choice = makeButton(option.label, 'mag-btn engine-choice');
        choice.dataset.engine = option.id;
        choice.disabled = !option.enabled;
        choice.addEventListener('click', () => selectEngine(route.key, option.id));
        options.append(choice);
      }
      const note = document.createElement('p');
      note.className = 'engine-route-note';
      controls.append(options, note);
      row.append(title, controls);
      routeList.append(row);
      updateEngineRoute(row, route);
    }
    label(engineFeedback, '点选即保存');
  });
  loadEngineRadar(session);
}

function renderEngineRadar(data) {
  const body = get('engine-radar-body');
  const summary = get('engine-radar-summary');
  if (!body) return;
  if (!data?.ok) {
    if (summary) label(summary, data?.error || '无法加载胜率雷达');
    body.replaceChildren();
    return;
  }
  const activePolicy = data.policy || 'balanced';
  const canManage = Boolean(data.canManage && backend?.setRoutingPolicy);
  for (const btn of document.querySelectorAll('#routing-policy-group .policy-choice')) {
    pressed(btn, btn.dataset.policy === activePolicy);
    btn.disabled = !canManage;
  }
  if (summary) {
    label(summary, '近 ' + (data.windowDays || 30) + ' 天 · ' + (data.totalSamples || 0) + ' 次样本');
  }
  const domainLabels = new Map((data.domains || []).map(d => [d.id, d.label]));
  const rows = (data.engines || []).filter(e => e.samples > 0 || e.cooldown || ['codex', 'claude', 'agy'].includes(e.engine));
  const frag = document.createDocumentFragment();
  for (const item of rows) {
    const card = document.createElement('div');
    card.className = 'radar-engine-row';
    const top = document.createElement('div');
    top.className = 'radar-engine-top';
    const name = document.createElement('strong');
    name.className = 'mono';
    name.textContent = item.engine;
    const stat = document.createElement('span');
    stat.className = 'mono';
    stat.textContent = item.samples > 0
      ? ('胜率 ' + Math.round((item.overallWinRate || 0) * 100) + '% · 均耗 ' + item.avgSeconds + 's · ' + item.samples + ' 次')
      : '暂无近期样本';
    const health = document.createElement('span');
    health.className = 'radar-health' + (item.cooldown ? ' is-cooled' : '');
    health.textContent = item.cooldown ? ('冷却 ' + item.cooldownRemainingSec + 's') : '健康';
    top.append(name, stat, health);
    card.append(top);

    const domKeys = Object.keys(item.domains || {});
    if (domKeys.length) {
      const domBar = document.createElement('div');
      domBar.className = 'radar-domains';
      for (const dk of domKeys) {
        const d = item.domains[dk];
        const pill = document.createElement('span');
        pill.className = 'radar-domain-pill mono';
        pill.textContent = (domainLabels.get(dk) || dk) + ' ' + Math.round((d.winRate || 0) * 100) + '% (' + d.score + ')';
        domBar.append(pill);
      }
      card.append(domBar);
    }
    frag.append(card);
  }
  body.replaceChildren(frag);
}

function loadEngineRadar(session) {
  if (!backend?.engineRadar) return;
  backend.engineRadar(raw => {
    if (!engineDialog.open || settingsSession !== session) return;
    let data;
    try { data = JSON.parse(raw || '{}'); } catch { data = {}; }
    renderEngineRadar(data);
  });
}

for (const btn of document.querySelectorAll('#routing-policy-group .policy-choice')) {
  btn.addEventListener('click', () => {
    const policy = btn.dataset.policy;
    if (!policy || !backend?.setRoutingPolicy) return;
    const session = settingsSession;
    backend.setRoutingPolicy(policy, raw => {
      if (!engineDialog.open || settingsSession !== session) return;
      let res;
      try { res = JSON.parse(raw || '{}'); } catch { res = {}; }
      if (res.ok && res.radar) {
        renderEngineRadar(res.radar);
        label(engineFeedback, '已切换路由策略：' + btn.textContent);
      } else {
        label(engineFeedback, res.error || '切换路由策略失败');
      }
    });
  });
}

function updateEngineRoute(row, route) {
  for (const choice of row.querySelectorAll('.engine-choice')) {
    const opt = route.options.find(o => o.id === choice.dataset.engine);
    if (opt) choice.disabled = !opt.enabled;
    pressed(choice, choice.dataset.engine === route.current);
  }
  const note = row.querySelector('.engine-route-note');
  const fallback = route.fallback.length ? '后备 · ' + route.fallback.join(' → ') : '';
  const restricted = route.key === 'worker' && route.options.some(option => !option.enabled);
  const writing = restricted ? '写入项目需通过隔离校验，目前仅 Codex 已通过' :
    route.key === 'assistant' && route.writeRestricted ? '当前助理可接只读小任务' : '';
  label(note, [fallback, writing].filter(Boolean).join(' · '));
  note.hidden = !note.textContent;
}

function selectEngine(key, engine) {
  const session = settingsSession;
  backend.selectEngine(key, engine, payload => {
    if (!engineDialog.open || settingsSession !== session) return;
    const {routes, error} = JSON.parse(payload);
    for (const row of routeList.children) {
      updateEngineRoute(row, routes.find(route => route.key === row.dataset.role));
    }
    const route = routes.find(route => route.key === key);
    const option = route.options.find(option => option.id === route.current);
    engineFeedback.dataset.status = error ? 'error' : 'saved';
    label(engineFeedback, error || route.name + ' · ' + option.label + ' 已生效');
  });
}

function renderCommands() {
  const query = commandInput.value.trim().toLowerCase();
  visibleCommands = commands.map((command, index) => ({...command, index})).filter(command =>
    (command.title + ' ' + command.detail).toLowerCase().includes(query));
  get('command-rows').replaceChildren(...visibleCommands.map((command, index) => {
    const row = makeButton('', 'command-row');
    const title = document.createElement('span');
    const detail = document.createElement('small');
    title.textContent = command.title;
    detail.textContent = command.detail;
    detail.className = 'mono';
    row.append(title, detail);
    row.addEventListener('pointerenter', () => pickCommand(index));
    row.addEventListener('focus', () => pickCommand(index));
    row.addEventListener('click', () => runCommand(index));
    return row;
  }));
  const empty = get('command-empty');
  if (empty) empty.hidden = !commands.length || Boolean(visibleCommands.length);
  const counter = get('command-count');
  if (counter) {
    label(counter, !commands.length ? '加载中…' : query ?
      '匹配 ' + visibleCommands.length + ' / ' + commands.length + ' 项' : '共 ' + commands.length + ' 项');
  }
  pickCommand(0);
}

function pickCommand(index) {
  commandIndex = index;
  const highlight = get('command-highlight');
  const row = get('command-rows').children[index];
  highlight.hidden = !row;
  if (!row) return;
  highlight.style.height = row.offsetHeight + 'px';
  highlight.style.transform = 'translateY(' + row.offsetTop + 'px)';
  row.scrollIntoView({block: 'nearest'});
}

function runCommand(index) {
  const command = visibleCommands[index];
  if (!command) return;
  commandDialog.close();
  backend.command(command.index);
}

commandInput.addEventListener('input', renderCommands);
commandInput.addEventListener('keydown', event => {
  if (event.isComposing || event.keyCode === 229 || !visibleCommands.length) return;
  if (event.key === 'Enter') {
    event.preventDefault();
    runCommand(commandIndex);
  } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault();
    const step = event.key === 'ArrowDown' ? 1 : -1;
    pickCommand((commandIndex + step + visibleCommands.length) % visibleCommands.length);
  }
});
commandDialog.addEventListener('click', event => {
  if (event.target === commandDialog) {
    const rect = commandDialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) commandDialog.close();
  }
});

get('task-form').addEventListener('submit', event => {
  event.preventDefault();
  const text = input.value.trim();
  if (!backend || !text || input.disabled || busySending) return;
  if (typeof window.__nxsHandleBottomSubmit === 'function' && window.__nxsHandleBottomSubmit(text)) {
    motion.pressKey(get('send').querySelector('kbd'));
    if (input.value.trim() === text) input.value = '';
    history.push(text);
    if (history.length > 200) history.shift();
    historyIndex = history.length;
    draft = '';
    return;
  }
  busySending = true;
  get('send').disabled = true;
  get('send').classList.add('is-loading');
  const chosenMode = (dagMode.value && dagMode.value !== '__more__') ? dagMode.value : 'auto';
  backend.submit(text, chosenMode, accepted => {
    busySending = false;
    get('send').classList.remove('is-loading');
    get('send').disabled = input.disabled;
    if (!accepted) return;
    if (state?.demo) {
      activeBuildId = '';
      showToast('已在画布生成新候选版本', 'success');
    } else {
      home = false;
      renderChrome();
      renderStages();
    }
    motion.pressKey(get('send').querySelector('kbd'));
    if (input.value.trim() === text) input.value = '';
    history.push(text);
    if (history.length > 200) history.shift();
    historyIndex = history.length;
    draft = '';
  });
});

let composing = false;
input.addEventListener('compositionstart', () => { composing = true; });
input.addEventListener('compositionend', () => { composing = false; });
input.addEventListener('keydown', event => {
  if (composing || event.isComposing || event.keyCode === 229) return;
  if (event.key === 'Enter' && event.altKey && !event.shiftKey) {
    event.preventDefault();
    const text = input.value.trim();
    if (!backend || !text || input.disabled || busySending) return;
    if (state?.running && backend.steerCurrent) {
      busySending = true;
      backend.steerCurrent(text, 'auto', raw => {
        busySending = false;
        try {
          const res = JSON.parse(raw || '{}');
          if (res.ok) {
            showToast(res.detail || '已发送实时纠偏', 'success');
            if (input.value.trim() === text) input.value = '';
            history.push(text);
            if (history.length > 200) history.shift();
            historyIndex = history.length;
            draft = '';
          } else {
            showToast(res.error || '发送纠偏失败', 'info');
          }
        } catch {
          showToast('已发送实时纠偏', 'success');
          if (input.value.trim() === text) input.value = '';
        }
      });
      return;
    }
    get('task-form').requestSubmit();
  } else if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault();
    get('task-form').requestSubmit();
  } else if (['ArrowUp', 'ArrowDown'].includes(event.key) && !input.value.includes('\n') && history.length) {
    event.preventDefault();
    if (historyIndex === history.length) draft = input.value;
    const step = event.key === 'ArrowUp' ? -1 : 1;
    historyIndex = Math.min(history.length, Math.max(0, historyIndex + step));
    input.value = historyIndex === history.length ? draft : history[historyIndex];
  }
});

document.addEventListener('click', event => {
  const button = event.target.closest('[data-action]');
  if (button) {
    motion.pressKey(button.querySelector('kbd'));
    if (state && ['single','dag'].includes(button.dataset.action)) {
      home = false;
      renderChrome();
      renderStages();
    }
    action(button.dataset.action);
  }
  const tab = event.target.closest('[data-tab]');
  if (tab && inspector.open) changeInspectTab(tab.dataset.tab);
});
document.addEventListener('keydown', event => {
  if (composing || event.isComposing || event.keyCode === 229) return;
  if (event.key === 'Escape' && dagDetail.open) {
    event.preventDefault();
    dagDetail.close();
    return;
  }
  if (event.key === 'Escape' && engineDialog.open) {
    event.preventDefault();
    engineDialog.close();
    return;
  }
  if (event.key === 'Escape' && frameFullscreen) {
    event.preventDefault();
    setFrameFullscreen(false);
    return;
  }
  if (event.key === 'Escape' && islandMode) {
    event.preventDefault();
    setIsland(false);
  } else if (event.key === 'Escape' && !inspector.open && !commandDialog.open && !get('interrupt').disabled) {
    event.preventDefault();
    motion.pressKey(get('interrupt').querySelector('kbd'));
    action('interrupt');
  }
});
get('top-bar').addEventListener('pointerdown', event => {
  if (event.button === 0 && !event.target.closest('button, input, .telemetry-capsule, .canvas-tabs-bar')) action('drag');
});

// Frameless Window 8-Direction Edge Resize (Native startSystemResize over WebEngine)
(() => {
  const EDGE = 7;
  const detectEdge = e => {
    let s = '';
    if (e.clientY <= EDGE) s += 't';
    else if (e.clientY >= window.innerHeight - EDGE) s += 'b';
    if (e.clientX <= EDGE) s += 'l';
    else if (e.clientX >= window.innerWidth - EDGE) s += 'r';
    return s;
  };
  const cursorMap = {
    t: 'ns-resize', b: 'ns-resize', l: 'ew-resize', r: 'ew-resize',
    tl: 'nwse-resize', br: 'nwse-resize', tr: 'nesw-resize', bl: 'nesw-resize',
  };
  let lastCur = '';
  document.addEventListener('pointermove', e => {
    const edge = detectEdge(e);
    const next = cursorMap[edge] || '';
    if (next !== lastCur) {
      lastCur = next;
      document.documentElement.style.cursor = next;
    }
  }, true);
  document.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    const edge = detectEdge(e);
    if (edge && backend?.startResize) {
      e.preventDefault();
      e.stopPropagation();
      backend.startResize(edge);
    }
  }, true);
})();
get('close-inspector').addEventListener('click', () => inspector.close());
get('close-engine-settings').addEventListener('click', () => engineDialog.close());
get('allow-uncontained-toggle')?.addEventListener('change', event => {
  const checked = Boolean(event.currentTarget.checked);
  const session = settingsSession;
  backend?.setAllowUncontained?.(checked, payload => {
    if (!engineDialog.open || settingsSession !== session) return;
    const {routes, error} = JSON.parse(payload);
    for (const row of routeList.children) {
      updateEngineRoute(row, routes.find(route => route.key === row.dataset.role));
    }
    engineFeedback.dataset.status = error ? 'error' : 'saved';
    label(engineFeedback, error || (checked ? '已解锁非沙箱执行者，可直接点选切换' : '已恢复执行者仅限 Codex 沙箱'));
  });
});
engineDialog.addEventListener('click', event => {
  if (event.target !== engineDialog) return;
  const rect = engineDialog.getBoundingClientRect();
  if (event.clientX < rect.left || event.clientX > rect.right ||
      event.clientY < rect.top || event.clientY > rect.bottom) engineDialog.close();
});
inspector.addEventListener('click', event => {
  if (event.target !== inspector) return;
  const rect = inspector.getBoundingClientRect();
  if (event.clientX < rect.left || event.clientX > rect.right ||
      event.clientY < rect.top || event.clientY > rect.bottom) inspector.close();
});
get('copy').addEventListener('click', () => {
  const text = get('inspect-body').textContent;
  if (!text) return;
  backend?.copy(text);
  const btn = get('copy');
  clearTimeout(copyResetTimer);
  label(btn, '已复制 ✓');
  showToast('已复制到剪贴板', 'success');
  copyResetTimer = setTimeout(() => label(btn, '复制内容'), 1600);
});
get('motion-tier').addEventListener('click', event => motion.cycle(event.currentTarget));
get('audio-toggle').addEventListener('click', async event => {
  const btn = event.currentTarget;
  await motion.toggleAudio(btn);
  showToast(btn.getAttribute('aria-pressed') === 'true' ? '机械音效已开启' : '机械音效已关闭');
});
get('background-mode').addEventListener('click', () => { if (!state?.gate) setIsland(true); });
get('dynamic-island').addEventListener('click', () => setIsland(false));


window.showToast = showToast;
window.__nxsCanvasScale = () => canvasScale;
window.__nxsGetBuilds = () => buildsCache;
window.__nxsReturnToCanvas = returnToCanvas;
window.__nxsOpenRunView = openRunView;
window.__nxsFocusWorldRect = focusWorldRect;
window.__nxsSetLiveFrameVisible = setLiveFrameVisible;
window.__nxsIsLiveFrameVisible = () => !get('live-frame')?.hidden;
window.__nxsGetCamera = () => ({panX, panY, canvasScale});
window.__nxsSetCamera = cam => {
  if (!cam) return;
  cancelCameraAnim();
  if (Number.isFinite(cam.panX)) panX = cam.panX;
  if (Number.isFinite(cam.panY)) panY = cam.panY;
  if (Number.isFinite(cam.canvasScale)) canvasScale = cam.canvasScale;
  applyCanvasTransform();
};
window.__nxsGetProductTitle = () => (get('product-name')?.textContent || '').trim();
window.__nxsOpenStageLog = key => openInspector(key);
window.__nxsSetMainHistoryVisible = visible => {
  const nodes = get('spatial-nodes');
  const cards = get('spatial-cards');
  const edges = get('spatial-edges');
  if (nodes) nodes.hidden = !visible;
  if (cards) cards.hidden = !visible;
  if (edges) edges.hidden = !visible;
};

if (window.qt?.webChannelTransport && window.QWebChannel) {
  new QWebChannel(window.qt.webChannelTransport, channel => {
    backend = channel.objects.workbench;
    window.__nxsBackend = backend;
    backend.updated.connect(applyState);
    if (backend.deltaUpdated) backend.deltaUpdated.connect(applyDelta);
    backend.paletteRequested.connect(toggleCommandPalette);
    backend.settingsRequested.connect(openEngineSettings);
    backend.ready();
    setInterval(updateTimer, 1000);
  });
}
