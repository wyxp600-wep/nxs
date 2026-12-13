'use strict';

(() => {
  const byId = id => document.getElementById(id);
  const ENGINES = [
    {id: 'claude', name: 'Claude', defaultRole: '架构规划', desc: '深度拆解与边界推理'},
    {id: 'codex', name: 'Codex', defaultRole: '代码实现', desc: '沙箱代码实现与自测'},
    {id: 'gemini', name: 'Gemini', defaultRole: '视觉设计', desc: '界面美学与交互审校'},
    {id: 'pi', name: 'Pi', defaultRole: '代码实现', desc: '轻量极速直出'},
    {id: 'agy', name: 'AGY', defaultRole: '测试挑错', desc: '独立探索与挑刺'},
  ];
  const ROLES = [
    {id: '架构规划', desc: '拆解规格文档与边界约束'},
    {id: '主指挥', desc: '核对源码现状、拆解改动计划与验收标准'},
    {id: '视觉设计', desc: '界面布局、配色与交互细节'},
    {id: '代码实现', desc: '编写可运行功能与自测'},
    {id: '视觉审校', desc: '排查排版层级与动效手感'},
    {id: '测试挑错', desc: '边界用例、防误触与回归检查'},
  ];
  const ROLE_DEFAULT_PROMPTS = {
    '架构规划': '梳理用户目标、核心体验、显性/隐性边界与验收标准；明确「做什么、不做什么、怎么验」，输出下游主指挥可直接拆解的规格与风险假设，不写实现代码。',
    '主指挥': '只读核对真实代码与上游规格，把需求拆成写集互斥、顺序清晰的文件级改动清单与可复制验收命令；明确执行者与助理边界，禁止留下模糊技术决策。',
    '视觉设计': '定义信息层级、版式网格、配色对比度、留白节奏与交互反馈规范；保持领域原生感，剔除无意义装饰与模板化卡片，输出下游可直接落地的视觉约束。',
    '代码实现': '严格按上游规格与分配写集高完成度落地，打通真实状态流转、空状态、异常兜底与防误触；自跑全部验收项并附真实结果，不改无关文件、不执行 Git 提交。',
    '视觉审校': '对照真实运行界面逐项核查排版对齐、视觉层次、配色对比度、深浅色与动效节奏；指出具体组件与可落地修法，拒绝模板化堆砌，发现硬伤直接退回。',
    '测试挑错': '以零先验用户与红队视角攻击核心路径、极值输入、中断恢复与人工保护项；只认真实操作与日志证据，列出可复现步骤与阻断缺陷，绝不放过假通过。',
  };
  const KNOWN_DEFAULT_PROMPTS = new Set([
    ...Object.values(ROLE_DEFAULT_PROMPTS),
    ...ENGINES.map(e => e.desc),
    ...ROLES.map(r => r.desc),
    '拆解规格文档，锁定核心交互与状态边界',
    '高完成度实现功能并做防误触兜底',
    '检查排版层级、配色对比度与微动效手感',
    '核对源码现状、拆解改动计划与验收标准',
  ]);
  function defaultPromptForRole(role) {
    return ROLE_DEFAULT_PROMPTS[role] || ROLES.find(r => r.id === role)?.desc || '';
  }

  const svgIco = (paths) => `<svg class="studio-svg-ico" viewBox="0 0 24 24" aria-hidden="true">${paths}</svg>`;
  const ICONS = {
    req: svgIco('<path d="M4 6h16M4 12h10M4 18h7"/><circle cx="18" cy="15" r="3"/><path d="M18 10v2m0 6v2m3-5h2m-8 0h-2"/>'),
    spec: svgIco('<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/><path d="M14 3v5h5M9 13h6M9 17h4"/>'),
    agent: svgIco('<rect x="4" y="6" width="16" height="12" rx="3"/><path d="M9 11h.01M15 11h.01M9 15h6M12 3v3"/>'),
    auto: svgIco('<path d="m12 3 1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9Z"/><path d="M19 16v4M17 18h4"/>'),
    preset: svgIco('<path d="M4 7.5 12 3l8 4.5v9L12 21l-8-4.5Z"/><path d="m4 7.5 8 4.5 8-4.5M12 12v9"/>'),
    run: svgIco('<polygon points="7 5 19 12 7 19 7 5"/>'),
    ui: svgIco('<path d="M12 3a9 9 0 1 0 0 18h1.5a2.5 2.5 0 0 0 0-5H13a1.5 1.5 0 0 1 0-3h3a4 4 0 0 0 4-4 6 6 0 0 0-8-6Z"/><circle cx="8.5" cy="10.5" r="1"/><circle cx="11.5" cy="7.5" r="1"/>'),
    compare: svgIco('<rect x="3" y="4" width="8" height="16" rx="2"/><rect x="13" y="4" width="8" height="16" rx="2"/>'),
    modules: svgIco('<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>'),
    viewport: svgIco('<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4"/>'),
    log: svgIco('<rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="m7 9 3 2.5L7 14M12.5 14h4.5"/>'),
    caret: '<svg class="btn-caret" viewBox="0 0 16 16" aria-hidden="true"><path d="m4 6 4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    check: '<svg class="nxs-pop-check" viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8.5 6.5 11.5 12.5 4.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  };

  const ROLE_TO_STAGE = {
    '架构规划': 'strategist',
    '视觉设计': 'strategist',
    '军师': 'strategist',
    '视觉审校': 'commander',
    '测试挑错': 'commander',
    '主指挥': 'commander',
    '代码实现': 'worker',
    '执行者': 'worker',
  };
  const STAGE_META = {
    strategist: {name: '军师', defaultRole: '架构规划'},
    commander: {name: '主指挥', defaultRole: '主指挥'},
    worker: {name: '执行者', defaultRole: '代码实现'},
  };
  const STAGE_STATUS_TEXT = {
    idle: '待命',
    pending: '等待中',
    running: '执行中…',
    done: '已完成',
    failed: '失败',
    aborted: '已中止',
    cancelled: '已中止',
    blocked: '受阻',
    skipped: '已跳过',
    retry: '返工中…',
  };
  let lastBackendState = null;
  let draggingCardId = '';
  let awaitingRun = null; // {tabId, startedAt, prevRunId}
  let stepGateEnabled = true;
  let captainTickTimer = null;

  function activeTabObj() {
    return studio.tabs.find(t => t.id === studio.activeTabId) || null;
  }

  function formatClock(sec) {
    const n = Math.max(0, Math.floor(Number(sec) || 0));
    return String(Math.floor(n / 60)).padStart(2, '0') + ':' + String(n % 60).padStart(2, '0');
  }

  function formatElapsed(sec) {
    const n = Math.max(0, Math.round(Number(sec) || 0));
    if (!n) return '';
    return String(Math.floor(n / 60)).padStart(2, '0') + ':' + String(n % 60).padStart(2, '0');
  }

  function mentionTokenFor(engine, role) {
    const engName = ENGINES.find(e => e.id === engine)?.name || engine || 'Agent';
    return `${engName}(${role || '执行'})`;
  }

  let activePopMenu = null;
  function closePopMenu() {
    if (activePopMenu) {
      activePopMenu.remove();
      activePopMenu = null;
    }
  }
  document.addEventListener('pointerdown', e => {
    if (activePopMenu && !activePopMenu.contains(e.target)) closePopMenu();
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && activePopMenu) closePopMenu();
  });

  function openPopMenu(anchorEl, items, currentValue, onPick) {
    closePopMenu();
    const menu = document.createElement('div');
    menu.className = 'nxs-pop-menu';
    menu.setAttribute('role', 'menu');
    for (const item of items) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'nxs-pop-item' + (item.value === currentValue ? ' is-selected' : '');
      btn.innerHTML = `
        ${item.dot ? `<span class="nxs-pop-dot" data-eng="${item.dot}"></span>` : ''}
        <span class="nxs-pop-copy">
          <span class="nxs-pop-name">${item.label}</span>
          ${item.desc ? `<span class="nxs-pop-desc">${item.desc}</span>` : ''}
        </span>
        ${item.value === currentValue ? ICONS.check : ''}
      `;
      btn.onclick = e => {
        e.stopPropagation();
        closePopMenu();
        onPick(item.value);
      };
      menu.append(btn);
    }
    document.body.append(menu);
    const rect = anchorEl.getBoundingClientRect();
    const mw = menu.offsetWidth || 220;
    const mh = menu.offsetHeight || 200;
    const left = Math.max(8, Math.min(window.innerWidth - mw - 8, rect.left));
    const top = rect.bottom + mh + 10 > window.innerHeight ? Math.max(8, rect.top - mh - 6) : rect.bottom + 6;
    menu.style.left = left + 'px';
    menu.style.top = top + 'px';
    activePopMenu = menu;
  }

  const DEFAULT_PARAMS = {
    appName: '',
    platform: 'desktop',
    layout: 'canvas',
    audience: 'personal_pro',
    features: ['shortcuts', 'undo_history', 'offline'],
    customFeatures: '',
    style: 'editorial',
    theme: 'light',
    accent: '#4c58cc',
    radius: 12,
    fontStyle: 'sans',
    density: 'balanced',
    motion: 'spring',
    undoLevel: 'preview_undo',
    speedProfile: 'instant',
    techStack: 'vanilla',
    storage: 'local_offline',
    perfScale: 'lightweight',
    acceptance: ['runnable', 'demo_data', 'responsive'],
    excluded: '无复杂登录注册、无弹窗广告、无多余二级表单',
  };

  const studio = {
    initialized: false,
    sculptorTab: 'form',
    params: {...DEFAULT_PARAMS},
    grillHistory: [],
    grillActive: true,
    specMarkdown: '',
    specVisible: false,
    sculptorVisible: false,
    compareVisible: false,
    compareBuildId: '',
    compareLeftBuildId: '',
    compareMode: 'split', // 'split' | 'curtain'
    compareSync: true,
    compareThemeSync: true,
    compareViewport: 'auto', // 'auto' | '360x640' | '1280x800' | '1920x1080'
    compareSliderPct: 50,
    inboxOpen: false,
    modulesVisible: false,
    projectModules: [],
    lockedModules: [],
    agentNodes: [
      {id: 'ag-claude', engine: 'claude', role: '架构规划', prompt: ROLE_DEFAULT_PROMPTS['架构规划'], x: 1090, y: 150},
      {id: 'ag-codex', engine: 'codex', role: '代码实现', prompt: ROLE_DEFAULT_PROMPTS['代码实现'], x: 1380, y: 150},
      {id: 'ag-gemini', engine: 'gemini', role: '视觉审校', prompt: ROLE_DEFAULT_PROMPTS['视觉审校'], x: 1670, y: 150},
    ],
    wires: [
      {from: 'ag-claude', to: 'ag-codex'},
      {from: 'ag-codex', to: 'ag-gemini'},
    ],
    positions: {
      'card-sculptor': {x: -660, y: 120},
      'card-spec': {x: -660, y: 580},
      'card-compare': {x: 120, y: 720},
      'card-modules': {x: -240, y: 150},
      'element-inspector': {x: 1090, y: 390},
    },
    engineCursor: 0,
    runningAgents: new Set(),
    linkingFrom: null,
    tabs: [],
    activeTabId: 'tab-main',
  };

  function makeDefaultAgents() {
    return [
      {id: 'ag-claude', engine: 'claude', role: '架构规划', prompt: ROLE_DEFAULT_PROMPTS['架构规划'], x: 1090, y: 150},
      {id: 'ag-codex', engine: 'codex', role: '代码实现', prompt: ROLE_DEFAULT_PROMPTS['代码实现'], x: 1380, y: 150},
      {id: 'ag-gemini', engine: 'gemini', role: '视觉审校', prompt: ROLE_DEFAULT_PROMPTS['视觉审校'], x: 1670, y: 150},
    ];
  }
  function makeDefaultWires() {
    return [
      {from: 'ag-claude', to: 'ag-codex'},
      {from: 'ag-codex', to: 'ag-gemini'},
    ];
  }
  function makeDefaultPositions() {
    return {
      'card-sculptor': {x: -660, y: 120},
      'card-spec': {x: -660, y: 610},
      'card-compare': {x: 120, y: 720},
      'card-modules': {x: -240, y: 150},
      'element-inspector': {x: 1090, y: 390},
    };
  }

  function createBlankTab(title = '新画布', liveVisible = false, isMain = false) {
    return {
      id: isMain ? 'tab-main' : ('tab-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 5)),
      title,
      params: {...DEFAULT_PARAMS, features: [...DEFAULT_PARAMS.features], acceptance: [...DEFAULT_PARAMS.acceptance]},
      grillHistory: [],
      specMarkdown: '',
      agentNodes: [],
      wires: [],
      positions: makeDefaultPositions(),
      lockedModules: [],
      sculptorVisible: false,
      specVisible: false,
      compareVisible: false,
      modulesVisible: false,
      liveFrameVisible: liveVisible,
      camera: null,
      boundRunId: '',
    };
  }

  function snapshotActiveTab() {
    let tab = studio.tabs.find(t => t.id === studio.activeTabId);
    if (!tab) {
      tab = createBlankTab('主画布', true);
      tab.id = studio.activeTabId;
      studio.tabs.push(tab);
    }
    tab.params = JSON.parse(JSON.stringify(studio.params));
    tab.grillHistory = JSON.parse(JSON.stringify(studio.grillHistory.slice(-24)));
    tab.specMarkdown = studio.specMarkdown;
    tab.agentNodes = JSON.parse(JSON.stringify(studio.agentNodes));
    tab.wires = JSON.parse(JSON.stringify(studio.wires));
    tab.positions = JSON.parse(JSON.stringify(studio.positions));
    tab.lockedModules = [...studio.lockedModules];
    tab.sculptorVisible = studio.sculptorVisible;
    tab.specVisible = studio.specVisible;
    tab.compareVisible = studio.compareVisible;
    tab.modulesVisible = studio.modulesVisible;
    tab.liveFrameVisible = window.__nxsIsLiveFrameVisible ? window.__nxsIsLiveFrameVisible() : true;
    tab.camera = window.__nxsGetCamera ? window.__nxsGetCamera() : null;
  }

  function applyTabToDom(tab) {
    if (!tab) return;
    studio.activeTabId = tab.id;
    studio.params = {...DEFAULT_PARAMS, ...(tab.params || {})};
    studio.grillHistory = Array.isArray(tab.grillHistory) ? JSON.parse(JSON.stringify(tab.grillHistory)) : [];
    studio.specMarkdown = tab.specMarkdown || '';
    studio.agentNodes = Array.isArray(tab.agentNodes) ? JSON.parse(JSON.stringify(tab.agentNodes)) : [];
    studio.wires = Array.isArray(tab.wires) ? JSON.parse(JSON.stringify(tab.wires)) : [];
    studio.positions = {...makeDefaultPositions(), ...(tab.positions || {})};
    studio.lockedModules = Array.isArray(tab.lockedModules) ? [...tab.lockedModules] : [];
    studio.sculptorVisible = Boolean(tab.sculptorVisible);
    studio.specVisible = Boolean(tab.specVisible);
    studio.compareVisible = Boolean(tab.compareVisible);
    studio.modulesVisible = Boolean(tab.modulesVisible);
    window.__nxsSetMainHistoryVisible?.(tab.id === 'tab-main');

    const place = (id, visible) => {
      const el = byId(id);
      if (!el) return;
      const pos = studio.positions[id];
      if (pos) { el.style.left = pos.x + 'px'; el.style.top = pos.y + 'px'; }
      if (typeof visible === 'boolean') el.hidden = !visible;
    };
    place('card-sculptor', studio.sculptorVisible);
    place('card-spec', studio.specVisible);
    place('card-compare', studio.compareVisible);
    place('card-modules', studio.modulesVisible);
    place('element-inspector');
    if (byId('spec-textarea')) byId('spec-textarea').value = studio.specMarkdown;
    if (studio.sculptorVisible) { renderSculptorControls(); renderGrillStream(); }
    if (studio.compareVisible) refreshCompareCard();
    if (studio.modulesVisible) refreshProjectModules();
    window.__nxsSetLiveFrameVisible?.(tab.liveFrameVisible !== false);
    renderAgentCards();
    renderWires();
    if (tab.camera && window.__nxsSetCamera) window.__nxsSetCamera(tab.camera);
    renderCanvasTabs();
    if (lastBackendState) syncAgentCardsFromState(lastBackendState);
    window.dispatchEvent(new CustomEvent('nxs-live-frame-visibility'));
  }

  function switchCanvasTab(tabId) {
    if (tabId === studio.activeTabId) return;
    snapshotActiveTab();
    const target = studio.tabs.find(t => t.id === tabId);
    if (!target) return;
    window.__nxsReturnToCanvas?.();
    applyTabToDom(target);
    saveStudio();
  }

  function extractTopicName(text) {
    const cleaned = (text || '')
      .replace(/^(我想做|想做|帮我做|帮我写|帮我开发|给我做|我要做|做一个|做个|设计一个|新建一个|开发一个|写一个|打造一个)+/, '')
      .replace(/^(一个|一款|个|套|种)/, '')
      .replace(/[，。！？、,.!?].*$/, '')
      .trim();
    return (cleaned || text || '新画布').slice(0, 14);
  }

  function topicOverlap(a, b) {
    const norm = s => (s || '').toLowerCase().replace(/[\s\-_，。！？、,.!?的了和与个一款工具软件应用系统]/g, '');
    const sa = norm(a), sb = norm(b);
    if (!sa || !sb) return 0;
    if (sa.includes(sb) || sb.includes(sa)) return 1;
    const setA = new Set([...sa]);
    let hit = 0;
    for (const ch of sb) if (setA.has(ch)) hit++;
    return hit / Math.max(1, Math.min(sa.length, sb.length));
  }

  function shouldSpawnNewCanvas(newTopic) {
    const curTab = studio.tabs.find(t => t.id === studio.activeTabId);
    const curSources = [
      studio.params.appName,
      curTab && curTab.title !== '主画布' && curTab.title !== '新画布' ? curTab.title : '',
      window.__nxsIsLiveFrameVisible?.() ? (window.__nxsGetProductTitle?.() || '') : '',
    ].filter(Boolean);
    const hasExistingWork = curSources.length > 0 || studio.grillHistory.some(m => m.role === 'user') || Boolean(studio.specMarkdown);
    if (!hasExistingWork) return false;
    return curSources.every(src => topicOverlap(src, newTopic) < 0.35);
  }

  function renderCanvasTabs() {
    const bar = byId('canvas-tabs-bar');
    if (!bar) return;
    bar.replaceChildren();
    for (const tab of studio.tabs) {
      const btn = document.createElement('div');
      btn.className = 'canvas-tab';
      btn.setAttribute('role', 'tab');
      btn.setAttribute('aria-selected', String(tab.id === studio.activeTabId));
      btn.title = `${tab.title}（单击切换，双击改名）`;
      const dot = document.createElement('span');
      dot.className = 'canvas-tab-dot';
      const lbl = document.createElement('span');
      lbl.className = 'canvas-tab-label';
      lbl.textContent = tab.title || '新画布';
      btn.append(dot, lbl);
      btn.onclick = () => switchCanvasTab(tab.id);
      lbl.ondblclick = e => {
        e.stopPropagation();
        const inp = document.createElement('input');
        inp.type = 'text';
        inp.className = 'canvas-tab-rename';
        inp.value = tab.title;
        lbl.replaceWith(inp);
        inp.focus();
        inp.select();
        const done = commit => {
          const val = inp.value.trim();
          if (commit && val) {
            tab.title = val.slice(0, 18);
            saveStudio();
          }
          renderCanvasTabs();
        };
        inp.onkeydown = ev => {
          if (ev.key === 'Enter') { ev.preventDefault(); done(true); }
          else if (ev.key === 'Escape') { ev.preventDefault(); done(false); }
        };
        inp.onblur = () => done(true);
      };
      if (studio.tabs.length > 1) {
        const close = document.createElement('button');
        close.type = 'button';
        close.className = 'canvas-tab-close';
        close.title = '关闭此画布';
        close.textContent = '×';
        close.onclick = e => {
          e.stopPropagation();
          const idx = studio.tabs.findIndex(t => t.id === tab.id);
          studio.tabs.splice(idx, 1);
          if (tab.id === studio.activeTabId) {
            const next = studio.tabs[Math.max(0, idx - 1)];
            applyTabToDom(next);
          } else {
            renderCanvasTabs();
          }
          saveStudio();
        };
        btn.append(close);
      }
      bar.append(btn);
    }
    const addBtn = document.createElement('button');
    addBtn.type = 'button';
    addBtn.className = 'canvas-tab-add';
    addBtn.title = '新建独立画布';
    addBtn.textContent = '+';
    addBtn.onclick = () => {
      snapshotActiveTab();
      const fresh = createBlankTab(`画布 ${studio.tabs.length + 1}`, false);
      studio.tabs.push(fresh);
      window.__nxsReturnToCanvas?.();
      applyTabToDom(fresh);
      saveStudio();
      toast(`已新建「${fresh.title}」`, 'success');
    };
    bar.append(addBtn);
  }

  function getBackend() {
    return window.__nxsBackend || null;
  }

  function toast(msg, tone = 'info') {
    if (typeof window.showToast === 'function') window.showToast(msg, tone);
  }

  function focusCard(cardEl, extraW = 0, extraH = 0) {
    if (!cardEl || cardEl.hidden) return;
    const x = parseFloat(cardEl.style.left) || 0;
    const y = parseFloat(cardEl.style.top) || 0;
    const w = (cardEl.offsetWidth || 560) + extraW;
    const h = (cardEl.offsetHeight || 420) + extraH;
    requestAnimationFrame(() => window.__nxsFocusWorldRect?.(x, y, w, h));
  }

  function saveStudio() {
    const b = getBackend();
    if (!b?.saveCanvasStudio) return;
    snapshotActiveTab();
    b.saveCanvasStudio(JSON.stringify({
      params: studio.params,
      grillHistory: studio.grillHistory.slice(-24),
      specMarkdown: studio.specMarkdown,
      agentNodes: studio.agentNodes,
      wires: studio.wires,
      positions: studio.positions,
      lockedModules: studio.lockedModules,
      tabs: studio.tabs,
      activeTabId: studio.activeTabId,
    }));
  }

  const DRAG_IGNORE_SELECTOR = [
    'button', 'select', 'input', 'textarea', 'a', 'label', 'iframe',
    '.card-port', '.agent-live-log', '.grill-stream', '.modules-list',
    '.compare-frame-body', '.sc-chip', '.sc-swatch', '.sc-preset-pill',
    '.sculptor-tab', '.grill-opt-btn',
  ].join(', ');

  function makeDraggable(cardEl, handleEl, posKey, onMoveExtra) {
    const dragSurface = cardEl;
    dragSurface.addEventListener('pointerdown', event => {
      if (event.button !== 0 || event.target.closest(DRAG_IGNORE_SELECTOR)) return;
      event.preventDefault();
      event.stopPropagation();
      window.getSelection?.()?.removeAllRanges?.();
      const sx = event.clientX, sy = event.clientY;
      const scale = window.__nxsCanvasScale ? window.__nxsCanvasScale() : 1;
      const ox = parseFloat(cardEl.style.left) || 0;
      const oy = parseFloat(cardEl.style.top) || 0;
      draggingCardId = cardEl.id || posKey || 'card';
      cardEl.classList.add('is-dragging');
      try { dragSurface.setPointerCapture(event.pointerId); } catch {}
      let wireRaf = 0;
      const scheduleWires = () => {
        if (wireRaf) return;
        wireRaf = requestAnimationFrame(() => {
          wireRaf = 0;
          renderWires();
        });
      };
      const onMove = e => {
        const nx = Math.round(ox + (e.clientX - sx) / scale);
        const ny = Math.round(oy + (e.clientY - sy) / scale);
        cardEl.style.left = nx + 'px';
        cardEl.style.top = ny + 'px';
        if (posKey) studio.positions[posKey] = {x: nx, y: ny};
        if (onMoveExtra) onMoveExtra(nx, ny);
        scheduleWires();
      };
      const onUp = () => {
        dragSurface.removeEventListener('pointermove', onMove);
        dragSurface.removeEventListener('pointerup', onUp);
        dragSurface.removeEventListener('pointercancel', onUp);
        if (wireRaf) { cancelAnimationFrame(wireRaf); wireRaf = 0; renderWires(); }
        try { dragSurface.releasePointerCapture(event.pointerId); } catch {}
        cardEl.classList.remove('is-dragging');
        draggingCardId = '';
        saveStudio();
      };
      dragSurface.addEventListener('pointermove', onMove);
      dragSurface.addEventListener('pointerup', onUp);
      dragSurface.addEventListener('pointercancel', onUp);
    });
  }

  // --- Universal Wiring Layer (跨卡片连线喂料 & Agent 工作流连线) ---
  function getCardAnchor(cardId, side) {
    const el = byId(cardId) || document.querySelector(`[data-card-id="${cardId}"]`);
    if (!el || el.hidden) return null;
    const x = parseFloat(el.style.left) || 0;
    const y = parseFloat(el.style.top) || 0;
    const w = el.offsetWidth || 252;
    const h = el.offsetHeight || 160;
    return {x: side === 'out' ? x + w : x, y: y + h / 2};
  }

  function renderWires(draftLine = null) {
    const svg = byId('studio-wires');
    if (!svg) return;
    const ns = 'http://www.w3.org/2000/svg';
    const items = [];
    for (const w of studio.wires) {
      const a = getCardAnchor(w.from, 'out');
      const b = getCardAnchor(w.to, 'in');
      if (!a || !b) continue;
      const dx = Math.max(48, Math.abs(b.x - a.x) * 0.45);
      const d = `M ${a.x} ${a.y} C ${a.x + dx} ${a.y}, ${b.x - dx} ${b.y}, ${b.x} ${b.y}`;
      const path = document.createElementNS(ns, 'path');
      path.setAttribute('d', d);
      path.dataset.from = w.from;
      path.dataset.to = w.to;
      path.classList.add('studio-wire');
      if (studio.runningAgents.has(w.from) || studio.runningAgents.has(w.to)) {
        path.classList.add('is-active');
      }
      path.title = '点击断开此连线';
      path.addEventListener('click', e => {
        e.stopPropagation();
        studio.wires = studio.wires.filter(item => !(item.from === w.from && item.to === w.to));
        renderAgentCards();
        renderWires();
        saveStudio();
        toast('已断开卡片连线');
      });
      items.push(path);
    }
    if (draftLine) {
      const path = document.createElementNS(ns, 'path');
      const dx = Math.max(40, Math.abs(draftLine.x2 - draftLine.x1) * 0.4);
      path.setAttribute('d', `M ${draftLine.x1} ${draftLine.y1} C ${draftLine.x1 + dx} ${draftLine.y1}, ${draftLine.x2 - dx} ${draftLine.y2}, ${draftLine.x2} ${draftLine.y2}`);
      path.classList.add('studio-wire-draft');
      items.push(path);
    }
    svg.replaceChildren(...items);
  }

  function syncWireActiveStates() {
    const svg = byId('studio-wires');
    if (!svg) return;
    for (const path of svg.querySelectorAll('.studio-wire')) {
      const active = studio.runningAgents.has(path.dataset.from) || studio.runningAgents.has(path.dataset.to);
      path.classList.toggle('is-active', active);
    }
  }

  function startWireDrag(fromId, portEl, event) {
    event.preventDefault();
    event.stopPropagation();
    window.getSelection?.()?.removeAllRanges?.();
    const world = byId('spatial-world');
    if (!world) return;
    studio.linkingFrom = fromId;
    portEl.classList.add('is-linking');
    const a = getCardAnchor(fromId, 'out');
    if (!a) return;
    portEl.setPointerCapture(event.pointerId);
    const toWorld = (cx, cy) => {
      const rect = world.getBoundingClientRect();
      const scale = window.__nxsCanvasScale ? window.__nxsCanvasScale() : 1;
      return {x: (cx - rect.left) / scale, y: (cy - rect.top) / scale};
    };
    const onMove = e => {
      const pt = toWorld(e.clientX, e.clientY);
      renderWires({x1: a.x, y1: a.y, x2: pt.x, y2: pt.y});
    };
    const onUp = e => {
      portEl.removeEventListener('pointermove', onMove);
      portEl.removeEventListener('pointerup', onUp);
      portEl.removeEventListener('pointercancel', onUp);
      portEl.classList.remove('is-linking');
      studio.linkingFrom = null;
      const target = document.elementFromPoint(e.clientX, e.clientY);
      const targetCard = target?.closest('.agent-card, #card-spec, #live-frame');
      const toId = targetCard?.id;
      if (toId && toId !== fromId) {
        if (!studio.wires.some(w => w.from === fromId && w.to === toId)) {
          studio.wires.push({from: fromId, to: toId});
          renderAgentCards();
          saveStudio();
          toast('已连接卡片上下文', 'success');
        }
      }
      renderWires();
    };
    portEl.addEventListener('pointermove', onMove);
    portEl.addEventListener('pointerup', onUp);
    portEl.addEventListener('pointercancel', onUp);
  }

  function attachOutPort(cardEl, cardId) {
    if (cardEl.querySelector('.card-port-out')) return;
    const out = document.createElement('span');
    out.className = 'card-port card-port-out';
    out.title = '拖动此端口连线到任意 Agent 卡片，精准喂入上下文';
    out.addEventListener('pointerdown', e => startWireDrag(cardId, out, e));
    cardEl.append(out);
  }

  // --- 🎭 需求捏脸卡 (Requirement Sculptor + Live Style Preview + /grill-me) ---
  function updateSculptorPreview() {
    const pv = byId('sculptor-live-preview');
    if (!pv) return;
    const p = studio.params;
    const dark = p.theme === 'dark';
    const styles = {
      editorial: {bg: dark ? '#13141a' : '#fcfcfb', fg: dark ? '#f3f4f6' : '#14151a', border: dark ? 'rgba(255,255,255,.12)' : 'rgba(15,23,42,.1)'},
      cyber: {bg: dark ? '#0b1020' : '#f1f5ff', fg: dark ? '#e2e8f0' : '#0f172a', border: p.accent},
      paper: {bg: dark ? '#1c1917' : '#faf6ef', fg: dark ? '#f5f5f4' : '#292524', border: dark ? 'rgba(245,158,11,.25)' : 'rgba(180,83,9,.18)'},
      glass: {bg: dark ? 'rgba(24,26,36,.84)' : 'rgba(255,255,255,.82)', fg: dark ? '#f8fafc' : '#0f172a', border: dark ? 'rgba(255,255,255,.18)' : 'rgba(76,88,204,.22)'},
    };
    const st = styles[p.style] || styles.editorial;
    const gap = p.density === 'compact' ? '5px' : p.density === 'airy' ? '12px' : '8px';
    const ctrlH = p.density === 'compact' ? '24px' : p.density === 'airy' ? '34px' : '28px';
    pv.style.setProperty('--sc-bg', st.bg);
    pv.style.setProperty('--sc-fg', st.fg);
    pv.style.setProperty('--sc-border', st.border);
    pv.style.setProperty('--sc-accent', p.accent);
    pv.style.setProperty('--sc-radius', p.radius + 'px');
    pv.style.setProperty('--sc-gap', gap);
    pv.style.setProperty('--sc-ctrl-h', ctrlH);
    const titleEl = pv.querySelector('.slp-title');
    if (titleEl) titleEl.textContent = p.appName || '实时视觉与手感预览';
    const metaEl = pv.querySelector('.slp-meta');
    if (metaEl) metaEl.textContent = `${p.radius}px · ${p.density === 'compact' ? '紧凑' : p.density === 'airy' ? '宽松' : '标准'} · ${p.theme === 'dark' ? '深色' : '浅色'}`;
  }

  function renderSculptorControls() {
    const box = byId('sculptor-controls');
    if (!box) return;
    const p = studio.params;
    const chipGroup = (labelText, key, opts) => {
      const g = document.createElement('div');
      g.className = 'sc-group';
      g.innerHTML = `<div class="sc-label"><span>${labelText}</span></div>`;
      const wrap = document.createElement('div');
      wrap.className = 'sc-chips';
      for (const [val, txt] of opts) {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'sc-chip';
        b.textContent = txt;
        b.setAttribute('aria-pressed', String(p[key] === val));
        b.onclick = () => {
          p[key] = val;
          renderSculptorControls();
          updateSculptorPreview();
          saveStudio();
        };
        wrap.append(b);
      }
      g.append(wrap);
      return g;
    };

    const multiGroup = (labelText, key, opts) => {
      const g = document.createElement('div');
      g.className = 'sc-group';
      const arr = Array.isArray(p[key]) ? p[key] : (p[key] = []);
      g.innerHTML = `<div class="sc-label"><span>${labelText}</span><span class="mono">已选 ${arr.length} 项</span></div>`;
      const wrap = document.createElement('div');
      wrap.className = 'sc-chips';
      for (const [val, txt] of opts) {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'sc-chip';
        b.textContent = txt;
        b.setAttribute('aria-pressed', String(arr.includes(val)));
        b.onclick = () => {
          if (arr.includes(val)) p[key] = arr.filter(x => x !== val);
          else p[key] = [...arr, val];
          renderSculptorControls();
          saveStudio();
        };
        wrap.append(b);
      }
      g.append(wrap);
      return g;
    };

    const textInputGroup = (labelText, key, placeholder) => {
      const g = document.createElement('div');
      g.className = 'sc-group';
      g.innerHTML = `<div class="sc-label"><span>${labelText}</span></div>`;
      const ta = document.createElement('input');
      ta.type = 'text';
      ta.className = 'agent-role-select';
      ta.placeholder = placeholder;
      ta.value = p[key] || '';
      ta.oninput = () => { p[key] = ta.value; if (key === 'appName') updateSculptorPreview(); };
      ta.onchange = saveStudio;
      g.append(ta);
      return g;
    };

    box.replaceChildren();
    if (studio.sculptorTab === 'form') {
      box.append(
        textInputGroup('项目 / 软件名称', 'appName', '例如：极简番茄钟、批量改名器…'),
        chipGroup('运行形态', 'platform', [['desktop', '桌面客户端'], ['web', '独立单页 Web'], ['local', '改造本地项目'], ['widget', '悬浮小工具'], ['cli_ui', 'CLI + 界面']]),
        chipGroup('主界面布局', 'layout', [['canvas', '自由空间画布'], ['workbench', '左右工作台'], ['minimal', '极简单屏'], ['command', '命令面板优先'], ['kanban', '分栏看板']]),
        chipGroup('使用场景', 'audience', [['personal_pro', '个人高频效率'], ['creator', '专业创作工具'], ['team_demo', '团队协作展示'], ['casual', '轻量日常工具']]),
      );
    } else if (studio.sculptorTab === 'features') {
      box.append(
        multiGroup('核心能力模块（可多选）', 'features', [
          ['shortcuts', '快捷键体系'], ['search_filter', '全局搜索筛选'], ['import_export', '导入导出 JSON/CSV'],
          ['undo_history', '撤销重做历史'], ['multi_tabs', '多项目/多标签'], ['timer_notify', '定时与桌面提醒'],
          ['drag_sort', '拖拽排序/编排'], ['offline', '断网离线可用'],
        ]),
        textInputGroup('补充专属核心功能', 'customFeatures', '例如：支持番茄统计热力图、白噪音背景音…'),
      );
    } else if (studio.sculptorTab === 'visual') {
      box.append(
        chipGroup('美学流派', 'style', [['editorial', '极简编辑'], ['glass', '通透玻璃'], ['paper', '温暖纸感'], ['cyber', '赛博精密']]),
        chipGroup('明暗主题', 'theme', [['light', '浅色'], ['dark', '深色'], ['auto', '跟随系统']]),
        chipGroup('字体气质', 'fontStyle', [['sans', '现代无衬线'], ['serif', '编辑衬线'], ['mono', '等宽极客']]),
      );
      const swGroup = document.createElement('div');
      swGroup.className = 'sc-group';
      swGroup.innerHTML = `<div class="sc-label"><span>主强调色</span><span class="mono">${p.accent}</span></div>`;
      const swRow = document.createElement('div');
      swRow.className = 'sc-swatches';
      for (const hex of ['#4c58cc', '#0f8a5f', '#d97706', '#e11d48', '#0284c7', '#7c3aed', '#18181b']) {
        const s = document.createElement('button');
        s.type = 'button';
        s.className = 'sc-swatch';
        s.style.background = hex;
        s.setAttribute('aria-pressed', String(p.accent.toLowerCase() === hex));
        s.onclick = () => {
          p.accent = hex;
          renderSculptorControls();
          updateSculptorPreview();
          saveStudio();
        };
        swRow.append(s);
      }
      const picker = document.createElement('input');
      picker.type = 'color';
      picker.className = 'sc-color-picker';
      picker.title = '自定义强调色';
      picker.value = p.accent;
      picker.oninput = () => { p.accent = picker.value; swGroup.querySelector('.mono').textContent = p.accent; updateSculptorPreview(); };
      picker.onchange = saveStudio;
      swRow.append(picker);
      swGroup.append(swRow);
      const radGroup = document.createElement('div');
      radGroup.className = 'sc-group';
      radGroup.innerHTML = `<div class="sc-label"><span>圆角曲率</span><span class="mono">${p.radius}px</span></div>`;
      const slider = document.createElement('input');
      slider.type = 'range';
      slider.className = 'sc-slider';
      slider.min = '0'; slider.max = '24'; slider.value = String(p.radius);
      slider.oninput = () => {
        p.radius = Number(slider.value);
        radGroup.querySelector('.mono').textContent = p.radius + 'px';
        updateSculptorPreview();
      };
      slider.onchange = saveStudio;
      radGroup.append(slider);
      box.append(swGroup, radGroup);
    } else if (studio.sculptorTab === 'ux') {
      box.append(
        chipGroup('信息密度', 'density', [['compact', '紧凑高效'], ['balanced', '标准平衡'], ['airy', '宽松留白']]),
        chipGroup('动效手感', 'motion', [['spring', '果冻弹簧'], ['crisp', '干脆利落'], ['calm', '克制微动'], ['none', '无动效']]),
        chipGroup('防误触与撤销', 'undoLevel', [['preview_undo', '预览差异 + 一键撤销'], ['snapshot', '自动快照回滚'], ['strict', '危险操作强确认']]),
        chipGroup('响应倾向', 'speedProfile', [['instant', '极致秒开轻量'], ['rich', '丰富完整体验']]),
      );
    } else if (studio.sculptorTab === 'tech') {
      box.append(
        chipGroup('技术栈倾向', 'techStack', [['vanilla', '纯原生零依赖'], ['react', 'React + 现代 CSS'], ['python_gui', 'Python 桌面'], ['follow_repo', '遵循当前项目栈']]),
        chipGroup('数据与存储', 'storage', [['local_offline', '纯本地离线'], ['file_io', '本地文件读写'], ['sqlite', 'SQLite 本地库'], ['memory_only', '仅内存不落盘']]),
        chipGroup('性能与数据规模', 'perfScale', [['lightweight', '极致轻量'], ['standard', '标准平衡'], ['large_data', '支持万级数据量']]),
      );
    } else {
      box.append(
        multiGroup('验收标准（可多选）', 'acceptance', [
          ['runnable', '零报错直接可运行'], ['demo_data', '自带示例数据'], ['responsive', '窗口缩放自适应'],
          ['keyboard_full', '键盘可全流程操作'], ['no_placeholder', '无空壳占位按钮'],
        ]),
        textInputGroup('明确禁做项（红线约束）', 'excluded', '例如：禁止弹窗广告、禁止强制登录、禁止改动主数据库…'),
      );
    }
    updateSculptorPreview();
  }

  function renderGrillStream() {
    const stream = byId('grill-stream');
    if (!stream) return;
    stream.replaceChildren();
    if (!studio.grillHistory.length) {
      studio.grillHistory.push({
        role: 'agent',
        text: '说说你想做什么软件，或给当前本地项目加什么功能？你可以一边点左侧「捏脸参数」实时看视觉效果，一边回答我的追问。**只有你点下方「结束询问」时才会锁定需求。**',
        options: ['做一个本地效率小工具', '做一个数据/文件批量处理器', '改造当前本地项目模块'],
      });
    }
    for (const msg of studio.grillHistory) {
      const el = document.createElement('div');
      el.className = 'grill-msg ' + (msg.role === 'user' ? 'is-user' : 'is-agent');
      el.textContent = msg.text;
      if (msg.role === 'agent' && Array.isArray(msg.options) && msg.options.length && msg === studio.grillHistory[studio.grillHistory.length - 1]) {
        const opts = document.createElement('div');
        opts.className = 'grill-options';
        for (const opt of msg.options) {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'grill-opt-btn';
          btn.textContent = opt;
          btn.onclick = () => sendGrillReply(opt);
          opts.append(btn);
        }
        el.append(opts);
      }
      stream.append(el);
    }
    stream.scrollTop = stream.scrollHeight;
  }

  function sendGrillReply(text) {
    const clean = (text || '').trim();
    if (!clean) return;
    if (!studio.params.appName && clean.length <= 28) studio.params.appName = clean;
    studio.grillHistory.push({role: 'user', text: clean});
    renderGrillStream();
    const b = getBackend();
    if (b?.grillQuestion) {
      b.grillQuestion(clean, JSON.stringify(studio.params), JSON.stringify(studio.grillHistory), raw => {
        try {
          const res = JSON.parse(raw || '{}');
          if (res.paramUpdates && typeof res.paramUpdates === 'object') {
            Object.assign(studio.params, res.paramUpdates);
            renderSculptorControls();
          }
          studio.grillHistory.push({role: 'agent', text: res.reply || '已记录，请继续补充细节。', options: res.options || []});
          renderGrillStream();
          saveStudio();
        } catch {}
      });
    }
  }

  function compileSpecMarkdown() {
    const p = studio.params;
    const labels = {
      desktop: '桌面客户端', web: '独立单页 Web', local: '本地项目改造', widget: '悬浮小工具', cli_ui: 'CLI + 界面',
      editorial: '极简编辑风', glass: '通透玻璃态', paper: '温暖纸感', cyber: '赛博精密风',
      light: '浅色', dark: '深色', auto: '跟随系统',
      sans: '现代无衬线', serif: '编辑衬线', mono: '等宽极客',
      compact: '紧凑高效', balanced: '标准平衡', airy: '宽松留白',
      spring: '果冻弹簧', crisp: '干脆利落', calm: '克制微动', none: '无动效',
      canvas: '自由空间画布', workbench: '左右工作台', minimal: '极简单屏', command: '命令面板优先', kanban: '分栏看板',
      personal_pro: '个人高频效率', creator: '专业创作工具', team_demo: '团队协作展示', casual: '轻量日常工具',
      preview_undo: '预览差异 + 一键撤销', snapshot: '自动快照回滚', strict: '危险操作强确认',
      instant: '极致秒开轻量', rich: '丰富完整体验',
      vanilla: '纯原生零依赖', react: 'React + 现代 CSS', python_gui: 'Python 桌面', follow_repo: '遵循当前项目栈',
      local_offline: '纯本地离线', file_io: '本地文件读写', sqlite: 'SQLite 本地库', memory_only: '仅内存不落盘',
      lightweight: '极致轻量', standard: '标准平衡', large_data: '支持万级数据量',
      shortcuts: '快捷键体系', search_filter: '全局搜索筛选', import_export: '导入导出 JSON/CSV',
      undo_history: '撤销重做历史', multi_tabs: '多项目/多标签', timer_notify: '定时与桌面提醒',
      drag_sort: '拖拽排序/编排', offline: '断网离线可用',
      runnable: '零报错直接可运行', demo_data: '自带示例数据', responsive: '窗口缩放自适应',
      keyboard_full: '键盘可全流程操作', no_placeholder: '无空壳占位按钮',
    };
    const featList = (Array.isArray(p.features) ? p.features : []).map(k => labels[k] || k).join('、') || '按基础核心能力实现';
    const accList = (Array.isArray(p.acceptance) ? p.acceptance : []).map(k => labels[k] || k).join('、') || '可直接运行无报错';
    const qaLines = studio.grillHistory
      .filter(m => m.role === 'user')
      .map((m, i) => `${i + 1}. ${m.text}`)
      .join('\n') || '1. （待补充）';
    return [
      `# ${p.appName || '新产品'} — 需求规格文档`,
      '',
      '## 1. 定位形态与视觉设计',
      `- **运行形态**：${labels[p.platform] || p.platform} ｜ **使用场景**：${labels[p.audience] || p.audience}`,
      `- **主界面布局**：${labels[p.layout] || p.layout}`,
      `- **美学流派**：${labels[p.style] || p.style}（${labels[p.theme] || p.theme}）｜ **字体气质**：${labels[p.fontStyle] || p.fontStyle}`,
      `- **主强调色**：\`${p.accent}\` ｜ **圆角曲率**：\`${p.radius}px\``,
      '',
      '## 2. 核心功能模块',
      `- **已选能力**：${featList}`,
      p.customFeatures ? `- **补充核心功能**：${p.customFeatures}` : null,
      '',
      '## 3. 交互手感与技术架构',
      `- **信息密度**：${labels[p.density] || p.density} ｜ **动效手感**：${labels[p.motion] || p.motion} ｜ **响应倾向**：${labels[p.speedProfile] || p.speedProfile}`,
      `- **防误触与撤销**：${labels[p.undoLevel] || p.undoLevel}`,
      `- **技术栈**：${labels[p.techStack] || p.techStack} ｜ **存储策略**：${labels[p.storage] || p.storage} ｜ **性能规模**：${labels[p.perfScale] || p.perfScale}`,
      '',
      '## 4. 验收标准与红线约束',
      `- **验收项**：${accList}`,
      `- **明确禁做项**：${p.excluded || '无'}`,
      '',
      '## 5. 追问确认的核心需求清单',
      qaLines,
    ].filter(x => x !== null).join('\n');
  }

  function prefillMentionInDialog(engine, role) {
    const inp = byId('task-input');
    if (!inp) return;
    const token = '@' + mentionTokenFor(engine, role) + ' ';
    const existing = inp.value.replace(/^@[^\s：:]+[\s：:]*/, '');
    inp.value = token + existing;
    inp.focus();
    inp.setSelectionRange(token.length, token.length);
    toast(`已点名 ${token.trim()}，直接输入问题回车即可让它改`, 'info');
  }

  function formatNodeLiveLog(node, stage) {
    const parts = [];
    if (node._steerNote) {
      parts.push(`↳ @纠偏：${node._steerNote}`);
    }
    if (stage) {
      const rawLog = (stage.log || '').trim();
      if (rawLog) {
        const lines = rawLog.split(/\r?\n/).map(l => l.trimEnd()).filter(Boolean);
        parts.push(lines.slice(-14).join('\n'));
      }
      if (stage.error) {
        parts.push(`⚠ ${stage.error}`);
      } else if (!rawLog) {
        if (stage.status === 'running') {
          parts.push(`正在启动 ${stage.engine || node.engine}，等待实时输出…`);
        } else if (stage.status === 'aborted' || stage.status === 'cancelled') {
          parts.push('本次阶段已中止 · 点右上角「日志」看详情，或点 @ 直接让它改');
        } else if (stage.status === 'done') {
          parts.push(stage.artifact ? `已完成 · 产物 ${stage.artifact}` : '已完成 · 点击右上角日志图标查看详情');
        }
      }
    } else if (node._liveLog) {
      parts.push(node._liveLog);
    }
    return parts.join('\n').trim();
  }

  function applyNodeRuntimeToDom(card, node) {
    if (!card || !node) return;
    const status = node._status || (studio.runningAgents.has(node.id) ? 'running' : 'idle');
    const isRun = status === 'running' || status === 'retry';
    const isWaitGate = status === 'gate';
    const isAborted = status === 'aborted' || status === 'cancelled';
    const isFault = status === 'failed' || status === 'blocked';
    card.dataset.status = status;
    card.classList.toggle('is-running', isRun);
    card.classList.toggle('is-waiting-gate', isWaitGate);
    card.classList.toggle('is-done', status === 'done');
    card.classList.toggle('is-aborted', isAborted);
    card.classList.toggle('is-fault', isFault);
    const statusEl = card.querySelector('.agent-status-text');
    if (statusEl) statusEl.textContent = node._statusText || STAGE_STATUS_TEXT[status] || '待命';
    const elapsedEl = card.querySelector('.agent-elapsed');
    if (elapsedEl) {
      const meta = [node._elapsedText, node._lines ? `${node._lines} 行` : ''].filter(Boolean).join(' · ');
      elapsedEl.textContent = meta;
      elapsedEl.hidden = !meta;
    }
    const actionEl = card.querySelector('.agent-action-bar');
    if (actionEl) {
      const act = (node._actionText || '').trim();
      actionEl.textContent = act;
      actionEl.hidden = !act;
    }
    const approveBtn = card.querySelector('[data-approve-step]');
    if (approveBtn) {
      approveBtn.hidden = !isWaitGate;
    }
    const wrap = card.querySelector('.agent-live-wrap');
    const logEl = card.querySelector('.agent-live-log');
    if (wrap && logEl) {
      const text = node._liveLog || '';
      wrap.hidden = !text && !isWaitGate;
      if (text && logEl.textContent !== text) {
        const atBottom = logEl.scrollHeight - logEl.clientHeight - logEl.scrollTop < 32;
        logEl.textContent = text;
        if (atBottom) logEl.scrollTop = logEl.scrollHeight;
      }
    }
  }

  // --- 🤖 Agent 编排卡渲染 ---
  function renderAgentCards() {
    const layer = byId('studio-agents-layer');
    if (!layer) return;
    layer.replaceChildren();
    for (const node of studio.agentNodes) {
      const engMeta = ENGINES.find(e => e.id === node.engine) || ENGINES[0];
      const stageKey = node._stageKey || ROLE_TO_STAGE[node.role] || 'worker';
      node._stageKey = stageKey;
      const card = document.createElement('section');
      card.id = node.id;
      card.className = 'studio-card agent-card';
      card.dataset.engine = node.engine;
      card.style.left = node.x + 'px';
      card.style.top = node.y + 'px';

      const wiredIn = studio.wires.filter(w => w.to === node.id).length;
      card.innerHTML = `
        <header class="studio-card-head">
          <button type="button" class="studio-card-badge agent-engine-btn" aria-haspopup="menu" title="点击切换执行此步骤的 Agent">
            <span class="agent-engine-label">${engMeta.name}</span>${ICONS.caret}
          </button>
          <span class="studio-card-title">${node.role}</span>
          <div class="studio-card-actions">
            <button type="button" class="studio-icon-btn agent-at-btn" data-mention="1" title="在底部对话框 @此 Agent 直接纠偏">@</button>
            <button type="button" class="studio-icon-btn" data-inspect="1" title="查看完整阶段日志 / 代码 Diff / 产物">${ICONS.log}</button>
            <button type="button" class="studio-icon-btn is-danger" data-del="1" title="移除此 Agent 卡片">×</button>
          </div>
        </header>
        <div class="studio-card-body">
          <button type="button" class="agent-role-btn" aria-haspopup="menu" title="点击切换 Agent 身份">
            <span class="agent-role-label">身份：${node.role}</span>${ICONS.caret}
          </button>
          <textarea class="agent-prompt-input" placeholder="给这个 Agent 的专属指令…">${node.prompt || ''}</textarea>
          <div class="agent-meta-row mono">
            <span class="agent-status-pill">
              <i class="agent-status-dot" aria-hidden="true"></i>
              <span class="agent-status-text">${node._statusText || '待命'}</span>
              <span class="agent-elapsed" hidden></span>
            </span>
            <span>已接入 ${wiredIn} 份</span>
          </div>
          <div class="agent-action-bar mono" hidden></div>
          <div class="agent-live-wrap" hidden>
            <pre class="agent-live-log mono thin-scroll"></pre>
            <div class="agent-log-foot mono">
              <button type="button" class="agent-approve-btn" data-approve-step="1" hidden>放行下一棒 →</button>
              <span>实时航迹</span>
              <button type="button" class="agent-inline-link" data-inspect-foot="1">完整日志 / Diff ↗</button>
            </div>
          </div>
        </div>
      `;

      const openStageDetail = e => {
        e.stopPropagation();
        if (node._cardId && getBackend()?.dagDetails) {
          getBackend().dagDetails(node._cardId, raw => {
            try {
              const info = JSON.parse(raw || '{}');
              if (info.run) {
                window.__nxsOpenStageLog?.('worker');
                return;
              }
              const summary = info.result?.summary || info.detail || '暂无该节点执行结果';
              toast(`${node.role}（${info.status || node._statusText || ''}）：${String(summary).slice(0, 90)}`, 'info');
            } catch {
              window.__nxsOpenStageLog?.(node._stageKey || ROLE_TO_STAGE[node.role] || 'worker');
            }
          });
          return;
        }
        window.__nxsOpenStageLog?.(node._stageKey || ROLE_TO_STAGE[node.role] || 'worker');
      };
      card.querySelector('[data-inspect]').onclick = openStageDetail;
      card.querySelector('[data-inspect-foot]').onclick = openStageDetail;
      card.querySelector('[data-mention]').onclick = e => {
        e.stopPropagation();
        prefillMentionInDialog(node.engine, node.role);
      };
      card.querySelector('[data-approve-step]').onclick = e => {
        e.stopPropagation();
        resolveCaptainGate('continue', '');
      };

      const portIn = document.createElement('span');
      portIn.className = 'card-port card-port-in';
      portIn.title = '输入端口：可接收其他 Agent 或便签/参考图/模块卡的连线';
      const portOut = document.createElement('span');
      portOut.className = 'card-port card-port-out';
      portOut.title = '输出端口：拖动连线到下一个 Agent 卡片';
      portOut.addEventListener('pointerdown', e => startWireDrag(node.id, portOut, e));
      card.append(portIn, portOut);

      const engBtn = card.querySelector('.agent-engine-btn');
      engBtn.onclick = e => {
        e.stopPropagation();
        openPopMenu(
          engBtn,
          ENGINES.map(en => ({value: en.id, label: en.name, desc: en.desc, dot: en.id})),
          node.engine,
          nextEng => {
            node.engine = nextEng;
            card.dataset.engine = nextEng;
            const picked = ENGINES.find(en => en.id === nextEng);
            card.querySelector('.agent-engine-label').textContent = picked?.name || nextEng;
            saveStudio();
            toast(`已切换为 ${picked?.name || nextEng}（${node.role}）`, 'success');
          }
        );
      };
      const roleBtn = card.querySelector('.agent-role-btn');
      roleBtn.onclick = e => {
        e.stopPropagation();
        openPopMenu(
          roleBtn,
          ROLES.map(r => ({value: r.id, label: r.id, desc: r.desc})),
          node.role,
          nextRole => {
            const curText = (node.prompt || '').trim();
            node.role = nextRole;
            node._stageKey = ROLE_TO_STAGE[nextRole] || 'worker';
            card.querySelector('.studio-card-title').textContent = nextRole;
            card.querySelector('.agent-role-label').textContent = '身份：' + nextRole;
            if (!curText || KNOWN_DEFAULT_PROMPTS.has(curText)) {
              node.prompt = defaultPromptForRole(nextRole);
              ta.value = node.prompt;
            }
            saveStudio();
            if (lastBackendState) syncAgentCardsFromState(lastBackendState);
          }
        );
      };
      const ta = card.querySelector('.agent-prompt-input');
      ta.oninput = () => { node.prompt = ta.value; };
      ta.onchange = saveStudio;
      card.querySelector('[data-del]').onclick = e => {
        e.stopPropagation();
        studio.agentNodes = studio.agentNodes.filter(n => n.id !== node.id);
        studio.wires = studio.wires.filter(w => w.from !== node.id && w.to !== node.id);
        renderAgentCards();
        renderWires();
        saveStudio();
      };
      makeDraggable(card, card.querySelector('.studio-card-head'), null, (nx, ny) => {
        node.x = nx; node.y = ny;
      });
      applyNodeRuntimeToDom(card, node);
      layer.append(card);
    }
    renderWires();
  }

  function applyComposedWorkflow(res, anchorX = null, anchorY = null) {
    if (!res || !Array.isArray(res.nodes)) return;
    const baseX = anchorX !== null ? anchorX : (studio.specVisible ? (studio.positions['card-spec']?.x || 0) + 430 : 1090);
    const baseY = anchorY !== null ? anchorY : (studio.specVisible ? (studio.positions['card-spec']?.y || 120) : 150);
    studio.agentNodes = res.nodes.map((n, idx) => ({
      ...n,
      x: anchorX !== null || studio.specVisible ? baseX + idx * 304 : n.x,
      y: anchorY !== null || studio.specVisible ? baseY + (idx % 2) * 28 : n.y,
    }));
    studio.wires = (res.wires || []).filter(w => w.from !== 'card-spec' || studio.specVisible);
    if (studio.specVisible && studio.agentNodes.length && !studio.wires.some(w => w.from === 'card-spec')) {
      studio.wires.unshift({from: 'card-spec', to: studio.agentNodes[0].id});
    }
    if (studio.sculptorVisible && studio.specVisible && !studio.wires.some(w => w.from === 'card-sculptor' && w.to === 'card-spec')) {
      studio.wires.unshift({from: 'card-sculptor', to: 'card-spec'});
    }
    renderAgentCards();
    if (lastBackendState) syncAgentCardsFromState(lastBackendState);
    saveStudio();
    toast(`已自动编排：${res.name || '最优工作流'}`, 'success');
    if (studio.agentNodes.length) {
      const first = studio.agentNodes[0];
      const totalW = Math.min(960, studio.agentNodes.length * 304);
      requestAnimationFrame(() => window.__nxsFocusWorldRect?.(first.x - (studio.specVisible ? 220 : 0), first.y, totalW + (studio.specVisible ? 220 : 0), 360));
    }
  }

  function resolveCaptainGate(decision, note = '') {
    const b = getBackend();
    if (!b?.resolveGate) return;
    b.resolveGate(decision, note, raw => {
      try {
        const res = JSON.parse(raw || '{}');
        toast(res.detail || res.error || '已处理航点裁决', res.ok ? 'success' : 'info');
      } catch {
        toast('已处理航点裁决', 'success');
      }
    });
  }

  function renderCaptainHud(st) {
    const hud = byId('captain-hud');
    if (!hud) return;
    if (typeof st?.stepGate === 'boolean') stepGateEnabled = st.stepGate;

    const btnStep = byId('cap-mode-step');
    const btnAuto = byId('cap-mode-auto');
    if (btnStep) btnStep.setAttribute('aria-pressed', String(stepGateEnabled));
    if (btnAuto) btnAuto.setAttribute('aria-pressed', String(!stepGateEnabled));

    const dot = byId('cap-live-dot');
    const summaryEl = byId('cap-live-summary');
    const tab = activeTabObj();
    const isBound = Boolean(
      awaitingRun?.tabId === studio.activeTabId ||
      (st?.running && (!tab?.boundRunId || !st.run || tab.boundRunId === st.run)) ||
      (tab?.boundRunId && st?.run && tab.boundRunId === st.run)
    );

    const events = Array.isArray(st?.events) ? st.events : [];
    const latestEvent = events[events.length - 1] || null;
    const gateInfo = st?.gate && st?.gateInfo ? st.gateInfo : null;
    const runningStage = st?.stages?.find(s => s.status === 'running');

    let tone = 'idle';
    let text = '船长待命 · 点击「按文档开始开发」或「运行编排」起航';
    if (gateInfo) {
      tone = 'gate';
      text = `⏸ 航点把关 · ${gateInfo.stage_name || '当前阶段'}已完成，等待船长确认放行或 @纠偏`;
    } else if (awaitingRun && awaitingRun.tabId === studio.activeTabId && !runningStage) {
      const sec = Math.max(1, Math.floor((Date.now() - awaitingRun.startedAt) / 1000));
      if (latestEvent?.level === 'error') {
        tone = 'error';
        text = `✘ 启动受阻：${latestEvent.text}`;
      } else {
        tone = 'running';
        text = `启动中 ${formatClock(sec)} · ${latestEvent?.text || st?.status || '正在唤醒本地调度引擎…'}`;
      }
    } else if (isBound && (st?.running || runningStage)) {
      tone = 'running';
      const stg = runningStage || st?.stages?.[0];
      const clk = formatClock(stg?.elapsed || st?.elapsed || 0);
      const act = stg?.action || latestEvent?.text || st?.status || '执行中…';
      text = `航行中 ${clk} · ${stg ? `${stg.name}(${stg.engine})` : '引擎'} · ${act}`;
    } else if (latestEvent?.level === 'error' && Date.now() / 1000 - (latestEvent.at || 0) < 45) {
      tone = 'error';
      text = `✘ ${latestEvent.text}`;
    } else if (isBound && st?.run) {
      const doneCount = (st.stages || []).filter(s => s.status === 'done').length;
      if (st.phase === 'succeeded' || doneCount === 3) {
        tone = 'done';
        text = `✓ 本画布最近航行已完成（${doneCount}/3 阶段）· 可随时 @Agent 微调`;
      } else if (st.phase === 'aborted' || st.result === 'cancelled') {
        tone = 'warn';
        text = `已中止 · 可直接在底部 @对应Agent 修改方向继续`;
      } else if (st.phase === 'failed' || st.result === 'failed') {
        tone = 'error';
        text = `✘ 本次航行失败 · ${latestEvent?.text || st.status || '点卡片日志查看详情'}`;
      }
    }

    if (dot) dot.dataset.tone = tone;
    if (summaryEl) {
      summaryEl.textContent = text;
      summaryEl.title = text;
    }

    const resumeBtn = byId('cap-resume-btn');
    if (resumeBtn) {
      const canResume = Boolean(
        !st?.running && !st?.gate && !st?.demo && st?.run &&
        (st.phase === 'aborted' || st.phase === 'interrupted' || st.phase === 'failed' ||
         st.result === 'cancelled' || st.result === 'failed' ||
         (Array.isArray(st.stages) && st.stages.some(s => s.status === 'done') && !st.stages.every(s => s.status === 'done')))
      );
      resumeBtn.hidden = !canResume;
      if (canResume) {
        resumeBtn.dataset.runId = st.run;
        resumeBtn.title = `从中断处续跑 ${st.run}（自动跳过已完成阶段）`;
      }
    }

    const stagesRow = byId('cap-stages-row');
    if (stagesRow && Array.isArray(st?.stages)) {
      const gateKey = gateInfo?.stage_key || '';
      stagesRow.replaceChildren(...st.stages.map((stg, idx) => {
        const isGate = Boolean(gateKey && stg.key === gateKey);
        const eff = isGate ? 'gate' : (isBound ? (stg.status || 'idle') : 'idle');
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'cap-stage-pill mono';
        btn.dataset.status = eff;
        btn.title = `点击查看「${stg.name}（${stg.engine || stg.selectedEngine || ''}）」实时日志 / 产物 / Diff`;
        const clk = (isBound && stg.elapsed > 0) ? ` ${formatClock(stg.elapsed)}` : '';
        const stText = isGate ? '等放行' : (STAGE_STATUS_TEXT[eff] || eff);
        btn.innerHTML = `<i class="cap-stage-dot"></i><b>0${idx + 1}</b><span>${stg.name}</span><small>${stg.engine || stg.selectedEngine || ''}</small><em>${stText}${clk}</em>`;
        btn.onclick = () => window.__nxsOpenStageLog?.(stg.key);
        return btn;
      }));
    }

    const steersRow = byId('cap-steers-row');
    if (steersRow) {
      const steers = Array.isArray(st?.pendingSteers) ? st.pendingSteers : [];
      steersRow.hidden = !steers.length;
      if (steers.length) {
        steersRow.replaceChildren(...steers.map(item => {
          const pill = document.createElement('span');
          pill.className = 'cap-steer-pill mono';
          const stageLabel = STAGE_META[item.stage_key]?.name || item.stage_key || '下一棒';
          const shortText = String(item.text || '').replace(/^【[^】]+】\s*/, '').slice(0, 42);
          const textEl = document.createElement('span');
          textEl.className = 'cap-steer-text';
          textEl.textContent = `↳ 待生效 · ${stageLabel}：${shortText}`;
          textEl.title = item.text || '';
          const closeBtn = document.createElement('button');
          closeBtn.type = 'button';
          closeBtn.className = 'cap-steer-cancel';
          closeBtn.title = '撤回此条挂起纠偏';
          closeBtn.setAttribute('aria-label', '撤回此条挂起纠偏');
          closeBtn.textContent = '×';
          closeBtn.onclick = () => {
            getBackend()?.cancelSteer?.(item.id, ok => {
              if (ok) toast('已撤回挂起的纠偏指令', 'info');
            });
          };
          pill.append(textEl, closeBtn);
          return pill;
        }));
      }
    }

    const wp = byId('captain-waypoint');
    if (wp) {
      wp.hidden = !gateInfo;
      if (gateInfo) {
        const titleEl = byId('cap-wp-title');
        const sumEl = byId('cap-wp-summary');
        const filesEl = byId('cap-wp-files');
        if (titleEl) {
          titleEl.textContent = `${gateInfo.badge || '船长航点确认'} · ${gateInfo.engine || ''}`.trim();
        }
        if (sumEl) {
          sumEl.textContent = gateInfo.summary || gateInfo.command || '当前阶段已完成，请确认方向是否符合预期。';
        }
        if (filesEl) {
          const files = Array.isArray(gateInfo.files) ? gateInfo.files : [];
          filesEl.hidden = !files.length;
          filesEl.textContent = files.length ? `拟涉及文件：${files.join(' · ')}` : '';
        }
        wp.dataset.stageKey = gateInfo.stage_key || '';
        wp.dataset.engine = gateInfo.engine || '';
        wp.dataset.stageName = gateInfo.stage_name || '';
      }
    }
  }

  async function executeCanvasWorkflow(promptOverride = '') {
    const b = getBackend();
    if (!b?.runCanvasWorkflow) return;
    if (!studio.agentNodes.length) {
      toast('当前画布还没有 Agent 卡片，先点「自动编排」或「+ Agent」', 'info');
      return;
    }
    const wiredContexts = [];
    if (studio.specMarkdown) wiredContexts.push('【规格文档】\n' + studio.specMarkdown.slice(0, 1800));
    if (studio.lockedModules.length) wiredContexts.push('【锁定本地模块】' + studio.lockedModules.join(', '));
    const finalPrompt = (promptOverride || `按当前画布规格文档为「${studio.params.appName || '新应用'}」生成可运行版本`) +
      (wiredContexts.length ? '\n\n' + wiredContexts.join('\n') : '');

    awaitingRun = {
      tabId: studio.activeTabId,
      startedAt: Date.now(),
      prevRunId: lastBackendState?.run || '',
    };
    const curTab = activeTabObj();
    if (curTab) curTab.boundRunId = '';

    studio.runningAgents.clear();
    studio.runningAgents.add(studio.agentNodes[0].id);
    studio.agentNodes.forEach((n, idx) => {
      n._status = idx === 0 ? 'running' : 'pending';
      n._statusText = idx === 0 ? '启动中…' : '等待上游…';
      n._actionText = idx === 0 ? '正在派发指令并唤醒本地引擎…' : '等待前序航点放行';
      n._elapsedText = idx === 0 ? '00:01' : '';
      n._lines = 0;
      n._steerNote = '';
      n._liveLog = idx === 0 ? '↳ 已派发给本地调度引擎，正在创建运行目录并拉起 CLI…' : '';
      applyNodeRuntimeToDom(byId(n.id), n);
    });
    syncWireActiveStates();
    renderCaptainHud(lastBackendState);
    b.runCanvasWorkflow(JSON.stringify({nodes: studio.agentNodes, wires: studio.wires}), finalPrompt, ok => {
      if (ok) {
        toast(
          stepGateEnabled
            ? '已起航（每步确认模式）：每棒完成后会停下等你放行，也可随时底部 @Agent 纠偏'
            : '已起航（自动直跑模式）：卡片内实时滚动航迹，方向偏了直接底部 @Agent 纠偏',
          'success'
        );
      } else {
        awaitingRun = null;
        const reason = lastBackendState?.status || '当前可能处于查看模式、存在待处理航点或被目录守卫拦截';
        studio.runningAgents.clear();
        studio.agentNodes.forEach((n, idx) => {
          n._status = idx === 0 ? 'failed' : 'idle';
          n._statusText = idx === 0 ? '未启动' : '待命';
          n._actionText = idx === 0 ? `✘ ${reason}` : '';
          n._liveLog = idx === 0 ? `✘ 启动被拦截：${reason}` : '';
          applyNodeRuntimeToDom(byId(n.id), n);
        });
        syncWireActiveStates();
        renderCaptainHud(lastBackendState);
        toast(`未能启动工作流：${reason}`, 'info');
      }
    });
  }

  // In-place runtime sync: NEVER destroys DOM during drag/typing, and isolates each Tab by boundRunId!
  function syncAgentCardsFromState(st) {
    if (!st || !Array.isArray(st.stages)) return;
    lastBackendState = st;
    const tab = activeTabObj();

    // Detect when a newly dispatched run has actually started and bind it to this tab
    if (awaitingRun && awaitingRun.tabId === studio.activeTabId) {
      const switchedToNewRun = Boolean(st.run && st.run !== awaitingRun.prevRunId);
      const activeStage = st.stages.some(s => s.status === 'running');
      if (switchedToNewRun) {
        if (tab) {
          tab.boundRunId = st.run;
          saveStudio();
        }
        awaitingRun = null;
      } else if (!st.running && !activeStage && Date.now() - awaitingRun.startedAt > 2500) {
        const events = Array.isArray(st.events) ? st.events : [];
        const errEvt = [...events].reverse().find(e => e.level === 'error');
        const elapsedSec = Math.floor((Date.now() - awaitingRun.startedAt) / 1000);
        const firstNode = studio.agentNodes[0];
        if (firstNode) {
          firstNode._status = errEvt ? 'failed' : 'running';
          firstNode._statusText = errEvt ? '启动受阻' : '启动中…';
          firstNode._elapsedText = formatClock(elapsedSec);
          firstNode._actionText = errEvt ? `✘ ${errEvt.text}` : (st.status || '等待运行目录建立…');
          firstNode._liveLog = events.slice(-6).map(e => e.text).join('\n') || (st.status || '正在唤醒调度引擎…');
          applyNodeRuntimeToDom(byId(firstNode.id), firstNode);
        }
        if (errEvt) awaitingRun = null;
        renderCaptainHud(st);
        return;
      } else if (awaitingRun && !switchedToNewRun && !activeStage) {
        const firstNode = studio.agentNodes[0];
        if (firstNode) {
          const elapsedSec = Math.max(1, Math.floor((Date.now() - awaitingRun.startedAt) / 1000));
          firstNode._elapsedText = formatClock(elapsedSec);
          firstNode._actionText = st.status || '正在唤醒本地调度引擎…';
          applyNodeRuntimeToDom(byId(firstNode.id), firstNode);
        }
        renderCaptainHud(st);
        return;
      }
    }

    if (!studio.agentNodes.length) {
      renderCaptainHud(st);
      return;
    }

    const tabBoundRun = tab?.boundRunId || '';
    const isThisTabLive = Boolean(
      (st.running || st.gate) && (!tabBoundRun || !st.run || tabBoundRun === st.run)
    );
    const matchesTabRun = Boolean(tabBoundRun && st.run && tabBoundRun === st.run);

    // Prevent stale historical runs from leaking onto a fresh canvas tab!
    if (!isThisTabLive && !matchesTabRun) {
      studio.runningAgents.clear();
      for (const node of studio.agentNodes) {
        if (node._status !== 'idle' || node._liveLog) {
          node._status = 'idle';
          node._statusText = '待命';
          node._actionText = '';
          node._elapsedText = '';
          node._lines = 0;
          node._liveLog = '';
          applyNodeRuntimeToDom(byId(node.id), node);
        }
      }
      syncWireActiveStates();
      renderCaptainHud(st);
      return;
    }

    if (isThisTabLive && st.run && tab && !tab.boundRunId) {
      tab.boundRunId = st.run;
      saveStudio();
    }

    const gateStageKey = (st.gate && st.gateInfo?.kind === 'waypoint') ? (st.gateInfo.stage_key || '') : '';

    const nodeStates = st.canvasNodeStates && typeof st.canvasNodeStates === 'object' ? st.canvasNodeStates : null;
    const hasNativeCanvasDag = Boolean(
      nodeStates && studio.agentNodes.some(n => Boolean(nodeStates[n.id]))
    );

    // Never hide an active backend stage off-canvas: auto-materialize missing active stage card (e.g. 主指挥)
    if (!hasNativeCanvasDag && !draggingCardId && (isThisTabLive || matchesTabRun)) {
      let spawnedMissing = false;
      for (const stage of st.stages) {
        const stageActive = stage.status === 'running' || (gateStageKey && stage.key === gateStageKey);
        if (!stageActive) continue;
        const alreadyOnCanvas = studio.agentNodes.some(n => (ROLE_TO_STAGE[n.role] || 'worker') === stage.key);
        if (alreadyOnCanvas) continue;
        const engId = (stage.engine || stage.selectedEngine || 'claude').toLowerCase();
        const roleName = STAGE_META[stage.key]?.defaultRole || stage.name || '主指挥';
        const stratIdx = studio.agentNodes.findIndex(n => (ROLE_TO_STAGE[n.role] || 'worker') === 'strategist');
        const workIdx = studio.agentNodes.findIndex(n => (ROLE_TO_STAGE[n.role] || 'worker') === 'worker');
        let nx = 1120, ny = 150;
        const newId = `ag-${stage.key}-live`;
        if (stage.key === 'commander' && stratIdx >= 0 && workIdx >= 0) {
          const strat = studio.agentNodes[stratIdx];
          const work = studio.agentNodes[workIdx];
          nx = Math.round(strat.x + 314);
          ny = strat.y;
          if (work.x < nx + 290) work.x = nx + 314;
          const directWire = studio.wires.findIndex(w => w.from === strat.id && w.to === work.id);
          if (directWire >= 0) {
            studio.wires.splice(directWire, 1, {from: strat.id, to: newId}, {from: newId, to: work.id});
          } else {
            studio.wires.push({from: strat.id, to: newId}, {from: newId, to: work.id});
          }
          studio.agentNodes.splice(workIdx, 0, {
            id: newId,
            engine: ENGINES.some(e => e.id === engId) ? engId : 'claude',
            role: roleName,
            prompt: defaultPromptForRole(roleName),
            x: nx,
            y: ny,
          });
        } else {
          const last = studio.agentNodes[studio.agentNodes.length - 1];
          if (last) { nx = last.x + 314; ny = last.y; }
          studio.agentNodes.push({
            id: newId,
            engine: ENGINES.some(e => e.id === engId) ? engId : 'claude',
            role: roleName,
            prompt: defaultPromptForRole(roleName),
            x: nx,
            y: ny,
          });
        }
        spawnedMissing = true;
      }
      if (spawnedMissing) {
        renderAgentCards();
        saveStudio();
      }
    }

    studio.runningAgents.clear();
    for (const node of studio.agentNodes) {
      const nativeState = hasNativeCanvasDag ? nodeStates[node.id] : null;
      if (nativeState) {
        const effStatus = nativeState.status || 'pending';
        const isRun = effStatus === 'running';
        node._cardId = nativeState.cardId || '';
        node._runId = nativeState.runId || '';
        node._stageKey = ROLE_TO_STAGE[node.role] || 'worker';
        if (isRun) studio.runningAgents.add(node.id);
        node._status = effStatus;
        node._statusText = nativeState.statusText || STAGE_STATUS_TEXT[effStatus] || effStatus;
        node._actionText = nativeState.detail || (isRun ? `独立节点执行中（${nativeState.engine || node.engine}）…` : '');
        const stageFallback = isRun ? st.stages.find(s => s.status === 'running') : null;
        node._elapsedText = stageFallback ? formatElapsed(stageFallback.elapsed) : '';
        node._lines = stageFallback ? (stageFallback.lines || 0) : 0;
        node._liveLog = stageFallback ? formatNodeLiveLog(node, stageFallback) : (nativeState.detail || '');
        applyNodeRuntimeToDom(byId(node.id), node);
        continue;
      }
      node._cardId = '';
      node._runId = '';
      const sk = ROLE_TO_STAGE[node.role] || 'worker';
      const stage = st.stages.find(s => s.key === sk);
      if (!stage) continue;
      node._stageKey = stage.key;
      const isGateHere = Boolean(gateStageKey && stage.key === gateStageKey);
      const isRun = !isGateHere && stage.status === 'running' && (st.running || st.demo);
      const isRetry = isRun && Boolean(st.retry || ['repair', 'repairing'].includes(st.phase));
      const effStatus = isGateHere ? 'gate' : (isRetry ? 'retry' : (isRun ? 'running' : (stage.status || 'idle')));
      if (isRun) studio.runningAgents.add(node.id);
      if (isRun && stage.log && node._steerNote && stage.lines > (node._steerBaseLines || 0)) {
        node._steerNote = '';
      }
      node._status = effStatus;
      node._statusText = isGateHere ? '等船长放行' : (STAGE_STATUS_TEXT[effStatus] || effStatus);
      if (stage.attempt > 1 && isRun) node._statusText += ` · 第${stage.attempt}次`;
      node._elapsedText = formatElapsed(stage.elapsed);
      node._lines = stage.lines || 0;
      node._actionText = isGateHere
        ? '⏸ 已完成本棒，等待船长确认方向或 @纠偏'
        : (stage.action || '');
      node._liveLog = formatNodeLiveLog(node, stage);
      applyNodeRuntimeToDom(byId(node.id), node);
    }
    syncWireActiveStates();
    renderCaptainHud(st);
  }

  window.addEventListener('nxs-state-updated', ev => {
    syncAgentCardsFromState(ev.detail);
    updateMorningInboxBadge(ev.detail);
    if (studio.compareVisible && studio.compareThemeSync) syncCompareIframeFlags();
  });

  // 1s live heartbeat so elapsed stopwatch on active/starting card never looks frozen
  if (!captainTickTimer) {
    captainTickTimer = setInterval(() => {
      if (awaitingRun || lastBackendState?.running) {
        if (lastBackendState) syncAgentCardsFromState(lastBackendState);
        else renderCaptainHud(lastBackendState);
      }
    }, 1000);
  }

  // --- 🪞 双版本活体同步对照工作台 + 晨间决策收件箱 ---
  function applyCompareViewportStyle() {
    const body = byId('compare-frame-body');
    const stage = byId('compare-stage');
    if (!body || !stage) return;
    stage.dataset.mode = studio.compareMode || 'split';
    const preset = studio.compareViewport || 'auto';
    if (preset === 'auto') {
      stage.style.removeProperty('--cmp-pane-w');
      stage.style.removeProperty('--cmp-pane-h');
      stage.dataset.preset = 'auto';
    } else {
      const [w, h] = preset.split('x').map(Number);
      stage.dataset.preset = preset;
      stage.style.setProperty('--cmp-pane-w', `${w}px`);
      stage.style.setProperty('--cmp-pane-h', `${h}px`);
    }
    const pct = Math.max(8, Math.min(92, Number(studio.compareSliderPct) || 50));
    stage.style.setProperty('--cmp-curtain', `${pct}%`);
    const slider = byId('compare-curtain-slider');
    if (slider) slider.value = String(pct);
    syncCompareIframeFlags();
  }

  function syncCompareIframeFlags() {
    const isDark = document.documentElement.dataset.theme === 'dark';
    for (const [id, pane] of [['compare-viewport-a', 'cmp-a'], ['compare-viewport', 'cmp-b']]) {
      const frame = byId(id);
      if (!frame?.contentWindow) continue;
      frame.contentWindow.postMessage({type: 'nxs-sync-enable', enabled: Boolean(studio.compareSync), pane}, '*');
      if (studio.compareThemeSync) {
        frame.contentWindow.postMessage({type: 'nxs-sync-theme', dark: isDark}, '*');
      }
    }
  }

  function loadComparePane(iframeEl, buildId, paneName) {
    const b = getBackend();
    if (!b || !iframeEl || !buildId) return;
    iframeEl.dataset.buildId = buildId;
    const attach = srcUrl => {
      if (!srcUrl || buildId !== iframeEl.dataset.buildId) return;
      iframeEl.onload = () => {
        iframeEl.contentWindow?.postMessage({type: 'nxs-sync-enable', enabled: Boolean(studio.compareSync), pane: paneName}, '*');
        if (studio.compareThemeSync) {
          iframeEl.contentWindow?.postMessage({type: 'nxs-sync-theme', dark: document.documentElement.dataset.theme === 'dark'}, '*');
        }
      };
      iframeEl.src = srcUrl;
    };
    const loadHtml = () => {
      if (!b.buildHtml) return;
      b.buildHtml(buildId, html => {
        if (html) attach('data:text/html;charset=utf-8,' + encodeURIComponent(html));
      });
    };
    const previewUrl = b.interactivePreviewUrl || b.buildPreviewUrl;
    if (previewUrl) {
      previewUrl(buildId, url => {
        if (url && /^http:\/\/127\.0\.0\.1:\d+\/p\//.test(url)) attach(url);
        else loadHtml();
      });
    } else {
      loadHtml();
    }
  }

  function refreshCompareCard() {
    const card = byId('card-compare');
    if (!card || card.hidden) return;
    const selA = byId('compare-build-select-a');
    const selB = byId('compare-build-select');
    const iframeA = byId('compare-viewport-a');
    const iframeB = byId('compare-viewport');
    const builds = window.__nxsGetBuilds ? window.__nxsGetBuilds() : [];
    if (builds.length) {
      const stable = builds.find(b => b.stable)?.id || builds[builds.length - 1]?.id || builds[0].id;
      const latest = builds.find(b => !b.stable)?.id || builds[0].id;
      const leftId = studio.compareLeftBuildId && builds.some(b => b.id === studio.compareLeftBuildId)
        ? studio.compareLeftBuildId : stable;
      const rightId = studio.compareBuildId && builds.some(b => b.id === studio.compareBuildId)
        ? studio.compareBuildId : (latest === leftId && builds[1] ? builds[1].id : latest);
      studio.compareLeftBuildId = leftId;
      studio.compareBuildId = rightId;
      const fillSelect = (sel, chosen) => {
        if (!sel) return;
        sel.replaceChildren(...builds.map(b => {
          const opt = document.createElement('option');
          opt.value = b.id;
          const tag = (b.stable ? ' [稳定]' : '') + (b.isBundle ? ' [多文件]' : '') +
            (b.raceGroup ? ' [赛马 ' + b.raceGroup.slice(0, 5) + ']' : '');
          opt.textContent = (b.shortId || b.id) + tag + ' · ' + (b.goal || '').slice(0, 14);
          opt.selected = b.id === chosen;
          return opt;
        }));
      };
      fillSelect(selA, leftId);
      fillSelect(selB, rightId);
      loadComparePane(iframeA, leftId, 'cmp-a');
      loadComparePane(iframeB, rightId, 'cmp-b');
    }
    applyCompareViewportStyle();
  }

  function openCompareForBuilds(leftId, rightId) {
    const card = byId('card-compare');
    if (!card) return;
    if (leftId) studio.compareLeftBuildId = leftId;
    if (rightId) studio.compareBuildId = rightId;
    studio.compareVisible = true;
    card.hidden = false;
    refreshCompareCard();
    byId('launch-compare')?.setAttribute('aria-pressed', 'true');
    window.__nxsFocusWorldRect?.(
      studio.positions['card-compare']?.x || 120,
      studio.positions['card-compare']?.y || 720,
      card.offsetWidth || 780,
      card.offsetHeight || 520,
    );
  }

  window.__nxsOpenCompareForBuilds = openCompareForBuilds;

  function updateMorningInboxBadge(st) {
    const btn = byId('morning-inbox-btn');
    if (!btn) return;
    const sum = st?.product?.inboxSummary || null;
    if (!sum) {
      btn.hidden = true;
      return;
    }
    const parts = [];
    if (sum.unseen > 0) parts.push(`新候选 ${sum.unseen}`);
    if (sum.deadEnds > 0) parts.push(`已放弃 ${sum.deadEnds}`);
    if (sum.pending > 0) parts.push(`待拍板 ${sum.pending}`);
    btn.hidden = !parts.length && !studio.inboxOpen;
    btn.textContent = parts.length ? parts.join(' · ') : '收件箱';
  }

  function renderMorningInbox() {
    const drawer = byId('morning-inbox-drawer');
    const body = byId('morning-inbox-body');
    const b = getBackend();
    if (!drawer || !body || !b?.morningInbox) return;
    b.morningInbox(raw => {
      let data;
      try { data = JSON.parse(raw || '{}'); } catch { data = {}; }
      const stableId = data.stableId || '';
      const unseen = Array.isArray(data.unseenBuilds) ? data.unseenBuilds : [];
      const deadEnds = Array.isArray(data.deadEnds) ? data.deadEnds : [];
      const pending = Array.isArray(data.pendingDecisions) ? data.pendingDecisions : [];
      const frag = document.createDocumentFragment();

      const addSection = (title, count) => {
        const h = document.createElement('div');
        h.className = 'inbox-sec-title mono';
        h.textContent = `${title} (${count})`;
        frag.append(h);
      };

      const handleDecision = (buildId, decision, note = '') => {
        b.resolveBuildDecision?.(buildId, decision, note, resRaw => {
          try {
            const res = JSON.parse(resRaw || '{}');
            if (res.prompt) {
              const inp = byId('task-input');
              if (inp) { inp.value = res.prompt; inp.focus(); }
              toast('已填入双版本融合指令，回车发送', 'success');
            } else if (res.ok) {
              toast(res.detail || '已处理版本决策', 'success');
            } else {
              toast(res.detail || res.error || '决策未完成', 'info');
            }
          } catch {
            toast('已处理版本决策', 'success');
          }
          renderMorningInbox();
        });
      };

      addSection('新产出的未阅候选', unseen.length);
      if (!unseen.length) {
        const empty = document.createElement('p');
        empty.className = 'inbox-empty';
        empty.textContent = '暂无未阅候选版本。';
        frag.append(empty);
      } else {
        for (const item of unseen) {
          const card = document.createElement('article');
          card.className = 'inbox-item';
          const gates = item.gates || {};
          const gateLabels = [['hard', '硬线'], ['experience', '体验'], ['quality', '品质'], ['improvement', '提升']];
          const gateHtml = gateLabels.map(([k, lbl]) => {
            const st = gates[k] || 'missing';
            return `<span class="inbox-gate" data-state="${st}">${lbl}:${st === 'pass' ? '✓' : st === 'fail' ? '✘' : '·'}</span>`;
          }).join('');
          let perfLine = '';
          if (item.perfDelta) {
            const fmt = (k, unit) => typeof item.perfDelta[k] === 'number'
              ? `${k.replace('max_', '').replace('_ms', '').replace('_mb', '')} ${item.perfDelta[k] > 0 ? '+' : ''}${item.perfDelta[k]}${unit}`
              : '';
            perfLine = [fmt('start_ms', 'ms'), fmt('max_frame_ms', 'ms'), fmt('max_heap_mb', 'MB')].filter(Boolean).join(' · ');
          }
          card.innerHTML = `
            <div class="inbox-item-head mono">
              <strong>${item.shortId}</strong>
              <span>${item.deliverable ? '可定稿' : '待复核'}</span>
            </div>
            <div class="inbox-item-goal"></div>
            <div class="inbox-gates mono">${gateHtml}</div>
            ${perfLine ? `<div class="inbox-perf mono">相对稳定版：${perfLine}</div>` : ''}
            <div class="inbox-item-actions">
              <button type="button" class="pill-action" data-act="focus">定位</button>
              <button type="button" class="pill-action" data-act="compare">双视口对比</button>
              <button type="button" class="pill-primary" data-act="adopt">采纳定稿</button>
              <button type="button" class="pill-action" data-act="blend">融合</button>
              <button type="button" class="pill-action is-danger" data-act="reject">驳回</button>
            </div>
          `;
          const goal = card.querySelector('.inbox-item-goal');
          goal.textContent = item.goal || '候选版本';
          const summary = window.__nxsGetBuilds?.().find(build => build.id === item.id);
          const extras = window.__nxsBuildExtras?.(summary || item);
          if (extras) goal.after(extras);
          card.querySelector('[data-act="focus"]').onclick = () => {
            b.markBuildSeen?.(item.id, () => {});
            window.__nxsFocusWorldRect?.(item.x || 120, item.y || 40, 240, 120);
          };
          card.querySelector('[data-act="compare"]').onclick = () => {
            b.markBuildSeen?.(item.id, () => {});
            openCompareForBuilds(stableId || item.parents?.[0] || item.id, item.id);
          };
          card.querySelector('[data-act="adopt"]').onclick = () => handleDecision(item.id, 'adopt_stable');
          card.querySelector('[data-act="blend"]').onclick = () => handleDecision(item.id, 'blend_with_stable');
          card.querySelector('[data-act="reject"]').onclick = () => handleDecision(item.id, 'reject');
          frag.append(card);
        }
      }

      addSection('待拍板与挂起项', pending.length);
      for (const p of pending.slice(0, 6)) {
        const row = document.createElement('div');
        row.className = 'inbox-note-row';
        row.dataset.kind = p.kind || 'candidate';
        row.innerHTML = `<span class="mono">${p.shortId || ''}</span><strong></strong><small></small>`;
        row.querySelector('strong').textContent = p.title || '';
        row.querySelector('small').textContent = p.detail || '';
        if (p.buildId) {
          row.style.cursor = 'pointer';
          row.onclick = () => openCompareForBuilds(stableId || p.buildId, p.buildId);
        }
        frag.append(row);
      }

      addSection('已放弃路线（死胡同清单）', deadEnds.length);
      if (!deadEnds.length) {
        const empty = document.createElement('p');
        empty.className = 'inbox-empty';
        empty.textContent = '暂无已记录的证伪/放弃路线。';
        frag.append(empty);
      } else {
        for (const d of deadEnds.slice(0, 8)) {
          const row = document.createElement('div');
          row.className = 'inbox-note-row';
          row.dataset.kind = 'dead_end';
          row.innerHTML = `<span class="mono">${d.shortId || ''}</span><strong></strong><small></small>`;
          row.querySelector('strong').textContent = d.buildGoal || '实验分支';
          row.querySelector('small').textContent = d.body || '';
          frag.append(row);
        }
      }
      body.replaceChildren(frag);
    });
  }

  window.addEventListener('message', ev => {
    const d = ev.data;
    if (!d || d.type !== 'nxs-sync-event' || !studio.compareSync) return;
    const frameA = byId('compare-viewport-a');
    const frameB = byId('compare-viewport');
    const target = d.pane === 'cmp-a' ? frameB : d.pane === 'cmp-b' ? frameA : null;
    if (target?.contentWindow) {
      target.contentWindow.postMessage({
        type: 'nxs-sync-replay',
        event: d.event,
        scrollX: d.scrollX,
        scrollY: d.scrollY,
        rx: d.rx,
        ry: d.ry,
        selector: d.selector,
        value: d.value,
        checked: d.checked,
      }, '*');
    }
  });

  // --- 📦 本地项目模块锁定卡 ---
  function refreshProjectModules() {
    const b = getBackend();
    const list = byId('modules-list');
    if (!b?.scanProjectModules || !list) return;
    b.scanProjectModules(raw => {
      try {
        const data = JSON.parse(raw || '{}');
        studio.projectModules = data.items || [];
        const headTitle = byId('modules-root-name');
        if (headTitle && data.root) headTitle.textContent = data.root;
        list.replaceChildren(...studio.projectModules.map(item => {
          const row = document.createElement('label');
          row.className = 'module-row';
          const chk = document.createElement('input');
          chk.type = 'checkbox';
          chk.checked = studio.lockedModules.includes(item.path);
          chk.onchange = () => {
            if (chk.checked) {
              if (!studio.lockedModules.includes(item.path)) studio.lockedModules.push(item.path);
            } else {
              studio.lockedModules = studio.lockedModules.filter(p => p !== item.path);
            }
            saveStudio();
          };
          const name = document.createElement('span');
          name.textContent = (item.kind === 'dir' ? '📁 ' : '📄 ') + item.path;
          const meta = document.createElement('span');
          meta.className = 'module-meta mono';
          meta.textContent = item.meta || '';
          row.append(chk, name, meta);
          return row;
        }));
      } catch {}
    });
  }

  // --- Mount All Studio Cards & Launcher into #spatial-world ---
  function mountStudio() {
    if (studio.initialized) return;
    const world = byId('spatial-world');
    const overview = byId('overview');
    if (!world || !overview) return;
    studio.initialized = true;

    // 0. Browser-Style Multi-Canvas Tab Bar inside #top-bar
    const topBar = byId('top-bar');
    if (topBar && !byId('canvas-tabs-bar')) {
      const tabsBar = document.createElement('nav');
      tabsBar.id = 'canvas-tabs-bar';
      tabsBar.className = 'canvas-tabs-bar';
      tabsBar.setAttribute('role', 'tablist');
      tabsBar.setAttribute('aria-label', '多画布标签页');
      const toolsEl = topBar.querySelector('.tools');
      if (toolsEl) topBar.insertBefore(tabsBar, toolsEl);
      else topBar.append(tabsBar);
    }
    if (!studio.tabs.length) {
      const mainTab = createBlankTab('主画布', true, true);
      studio.tabs = [mainTab];
      studio.activeTabId = mainTab.id;
    }

    // 1. SVG Wire Layer
    const wireSvg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    wireSvg.id = 'studio-wires';
    wireSvg.setAttribute('class', 'studio-wires');
    world.prepend(wireSvg);

    // 2. Agent Cards Container
    const agentLayer = document.createElement('div');
    agentLayer.id = 'studio-agents-layer';
    world.append(agentLayer);

    // 3. 需求定义卡 (#card-sculptor)
    const sculptor = document.createElement('section');
    sculptor.id = 'card-sculptor';
    sculptor.className = 'studio-card sculptor-card';
    sculptor.hidden = true;
    sculptor.style.left = studio.positions['card-sculptor'].x + 'px';
    sculptor.style.top = studio.positions['card-sculptor'].y + 'px';
    sculptor.innerHTML = `
      <header class="studio-card-head">
        <span class="studio-card-badge">${ICONS.req} 需求</span>
        <span class="studio-card-title">多维参数定制 + Agent 深度追问</span>
        <div class="studio-card-actions">
          <button type="button" class="studio-icon-btn" id="sc-close" title="收起卡片">×</button>
        </div>
      </header>
      <div class="studio-card-body">
        <div class="sculptor-presets-bar">
          <span class="sculptor-presets-label">快捷模板：</span>
          <button type="button" class="sc-preset-pill" data-scpreset="utility">极简效率</button>
          <button type="button" class="sc-preset-pill" data-scpreset="dashboard">数据看板</button>
          <button type="button" class="sc-preset-pill" data-scpreset="refactor">项目改造</button>
          <button type="button" class="sc-preset-pill" data-scpreset="creative">创意互动</button>
        </div>
        <div class="sculptor-grid">
          <div class="sculptor-left">
            <div class="sculptor-tabs" role="tablist">
              <button type="button" class="sculptor-tab" data-sctab="form" aria-selected="true">定位形态</button>
              <button type="button" class="sculptor-tab" data-sctab="features" aria-selected="false">核心功能</button>
              <button type="button" class="sculptor-tab" data-sctab="visual" aria-selected="false">视觉设计</button>
              <button type="button" class="sculptor-tab" data-sctab="ux" aria-selected="false">交互手感</button>
              <button type="button" class="sculptor-tab" data-sctab="tech" aria-selected="false">技术架构</button>
              <button type="button" class="sculptor-tab" data-sctab="qa" aria-selected="false">验收红线</button>
            </div>
            <div id="sculptor-controls" class="sculptor-controls"></div>
            <div id="sculptor-live-preview" class="sculptor-live-preview">
              <div class="slp-top"><span>实时手感预览</span><span class="slp-meta mono">12px · 标准 · 浅色</span></div>
              <div class="slp-title">实时视觉与手感预览</div>
              <div class="slp-row">
                <div class="slp-input">输入示例内容…</div>
                <div class="slp-btn">立即执行</div>
              </div>
            </div>
          </div>
          <div class="sculptor-right">
            <div id="grill-stream" class="grill-stream thin-scroll"></div>
            <div class="grill-reply-bar">
              <input id="grill-input" type="text" placeholder="回答 Agent 或补充细节，回车继续追问…">
              <button id="grill-send" type="button" class="pill-action">回复</button>
            </div>
          </div>
        </div>
      </div>
      <footer class="studio-card-foot">
        <span class="mono studio-foot-hint">未点击结束前，Agent 将持续追问细化</span>
        <button id="sc-finish-btn" type="button" class="pill-primary">结束询问 → 生成规格文档</button>
      </footer>
    `;
    attachOutPort(sculptor, 'card-sculptor');
    world.append(sculptor);
    makeDraggable(sculptor, sculptor.querySelector('.studio-card-head'), 'card-sculptor');

    const SC_PRESETS = {
      utility: {platform: 'desktop', layout: 'minimal', style: 'editorial', theme: 'light', accent: '#4c58cc', radius: 12, density: 'compact', motion: 'crisp', features: ['shortcuts', 'undo_history', 'offline']},
      dashboard: {platform: 'web', layout: 'workbench', style: 'glass', theme: 'dark', accent: '#0284c7', radius: 14, density: 'balanced', motion: 'calm', features: ['search_filter', 'import_export', 'multi_tabs']},
      refactor: {platform: 'local', layout: 'workbench', style: 'editorial', theme: 'light', accent: '#0f8a5f', radius: 10, density: 'compact', motion: 'crisp', techStack: 'follow_repo', storage: 'file_io', features: ['undo_history', 'shortcuts']},
      creative: {platform: 'web', layout: 'canvas', style: 'paper', theme: 'light', accent: '#e11d48', radius: 18, density: 'airy', motion: 'spring', features: ['drag_sort', 'undo_history', 'import_export']},
    };
    sculptor.querySelectorAll('[data-scpreset]').forEach(btn => {
      btn.onclick = () => {
        const preset = SC_PRESETS[btn.dataset.scpreset];
        if (!preset) return;
        Object.assign(studio.params, preset);
        renderSculptorControls();
        saveStudio();
        toast(`已套用「${btn.textContent}」需求模板`, 'success');
      };
    });
    sculptor.querySelectorAll('.sculptor-tab').forEach(tab => {
      tab.onclick = () => {
        studio.sculptorTab = tab.dataset.sctab;
        sculptor.querySelectorAll('.sculptor-tab').forEach(t => t.setAttribute('aria-selected', String(t === tab)));
        renderSculptorControls();
      };
    });
    byId('sc-close').onclick = () => { sculptor.hidden = true; studio.sculptorVisible = false; syncLauncher(); renderWires(); };
    byId('grill-send').onclick = () => { const inp = byId('grill-input'); sendGrillReply(inp.value); inp.value = ''; };
    byId('grill-input').addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); const inp = byId('grill-input'); sendGrillReply(inp.value); inp.value = ''; }
    });
    byId('sc-finish-btn').onclick = () => {
      studio.specMarkdown = compileSpecMarkdown();
      const specCard = byId('card-spec');
      const specArea = byId('spec-textarea');
      const sx = parseFloat(sculptor.style.left) || -660;
      const sy = parseFloat(sculptor.style.top) || 120;
      const specX = sx;
      const specY = sy + (sculptor.offsetHeight || 480) + 36;
      studio.positions['card-spec'] = {x: specX, y: specY};
      if (specArea) specArea.value = studio.specMarkdown;
      if (specCard) {
        specCard.style.left = specX + 'px';
        specCard.style.top = specY + 'px';
        specCard.hidden = false;
        studio.specVisible = true;
      }
      if (!studio.wires.some(w => w.from === 'card-sculptor' && w.to === 'card-spec')) {
        studio.wires.push({from: 'card-sculptor', to: 'card-spec'});
      }
      getBackend()?.saveSpecDoc?.(studio.specMarkdown);
      syncLauncher();
      saveStudio();
      toast('已生成规格文档（.nexus/spec.md），正在自动编排最优 Agent 工作流…', 'success');
      const b = getBackend();
      if (b?.autoComposeWorkflow) {
        b.autoComposeWorkflow(studio.specMarkdown, 'auto', raw => {
          try {
            applyComposedWorkflow(JSON.parse(raw), specX + 430, specY);
          } catch {
            renderAgentCards();
            renderWires();
            focusCard(specCard);
          }
        });
      } else {
        renderAgentCards();
        renderWires();
        focusCard(specCard);
      }
    };

    // 4. 📄 规格文档卡 (#card-spec)
    const specCard = document.createElement('section');
    specCard.id = 'card-spec';
    specCard.className = 'studio-card spec-card';
    specCard.hidden = true;
    specCard.style.left = studio.positions['card-spec'].x + 'px';
    specCard.style.top = studio.positions['card-spec'].y + 'px';
    specCard.innerHTML = `
      <header class="studio-card-head">
        <span class="studio-card-badge">${ICONS.spec} 规格文档</span>
        <span class="studio-card-title">.nexus/spec.md</span>
        <div class="studio-card-actions">
          <button type="button" class="studio-icon-btn" id="spec-close" title="收起卡片">×</button>
        </div>
      </header>
      <div class="studio-card-body">
        <textarea id="spec-textarea" class="spec-textarea thin-scroll" placeholder="完成需求定义后自动生成，也可直接在此编辑…"></textarea>
      </div>
      <footer class="studio-card-foot">
        <button id="spec-auto-wf" type="button" class="pill-action">自动编排工作流</button>
        <button id="spec-run-btn" type="button" class="pill-primary">按文档开始开发</button>
      </footer>
    `;
    const specIn = document.createElement('span');
    specIn.className = 'card-port card-port-in';
    specCard.append(specIn);
    attachOutPort(specCard, 'card-spec');
    world.append(specCard);
    makeDraggable(specCard, specCard.querySelector('.studio-card-head'), 'card-spec');
    byId('spec-close').onclick = () => { specCard.hidden = true; studio.specVisible = false; syncLauncher(); renderWires(); };
    byId('spec-textarea').addEventListener('change', e => {
      studio.specMarkdown = e.target.value;
      getBackend()?.saveSpecDoc?.(studio.specMarkdown);
      saveStudio();
    });
    byId('spec-auto-wf').onclick = () => {
      getBackend()?.autoComposeWorkflow?.(studio.specMarkdown, 'auto', raw => {
        try { applyComposedWorkflow(JSON.parse(raw)); } catch {}
      });
    };
    byId('spec-run-btn').onclick = () => executeCanvasWorkflow('按规格文档生成新版本');

    // 5. 🪞 双版本活体同步对照工作台 (#card-compare)
    const cmpCard = document.createElement('section');
    cmpCard.id = 'card-compare';
    cmpCard.className = 'studio-card compare-card';
    cmpCard.hidden = true;
    cmpCard.style.left = studio.positions['card-compare'].x + 'px';
    cmpCard.style.top = studio.positions['card-compare'].y + 'px';
    cmpCard.innerHTML = `
      <header class="studio-card-head">
        <span class="studio-card-badge">${ICONS.compare} 双视口联动</span>
        <select id="compare-build-select-a" class="compare-select" aria-label="左侧基准版本"></select>
        <span class="compare-vs mono">VS</span>
        <select id="compare-build-select" class="compare-select" aria-label="右侧候选版本"></select>
        <div class="studio-card-actions">
          <button type="button" class="pill-primary" id="cmp-adopt-btn" title="采纳右侧候选为稳定基线">采纳稳定</button>
          <button type="button" class="pill-action" id="cmp-blend-btn">融合两版</button>
          <button type="button" class="pill-action is-danger" id="cmp-reject-btn" title="驳回右侧候选">驳回</button>
          <button type="button" class="studio-icon-btn" id="cmp-close">×</button>
        </div>
      </header>
      <div class="compare-toolbar mono">
        <button type="button" class="pill-action" id="cmp-sync-toggle" aria-pressed="true" title="两侧同步滚动、点击与输入">同步操作：开</button>
        <button type="button" class="pill-action" id="cmp-mode-toggle" title="切换并排对比与滑块卷帘">并排 / 卷帘</button>
        <select id="compare-viewport-preset" class="compare-select" aria-label="统一视口尺寸">
          <option value="auto">自适应</option>
          <option value="360x640">360×640 手机</option>
          <option value="1280x800">1280×800 桌面</option>
          <option value="1920x1080">1920×1080 宽屏</option>
        </select>
        <button type="button" class="pill-action" id="cmp-theme-sync" aria-pressed="true" title="深浅色与工作台同步">深浅色同步</button>
        <input id="compare-curtain-slider" class="compare-curtain-slider" type="range" min="8" max="92" value="50" hidden aria-label="卷帘分割比例">
      </div>
      <div id="compare-frame-body" class="compare-frame-body">
        <div id="compare-stage" class="compare-stage" data-mode="split" data-preset="auto">
          <div class="compare-pane compare-pane-a">
            <iframe id="compare-viewport-a" class="compare-iframe" sandbox="allow-scripts allow-forms" title="左侧基准活体视口"></iframe>
          </div>
          <div class="compare-pane compare-pane-b">
            <iframe id="compare-viewport" class="compare-iframe" sandbox="allow-scripts allow-forms" title="右侧候选活体视口"></iframe>
          </div>
          <div class="compare-curtain-line" aria-hidden="true"></div>
        </div>
      </div>
    `;
    world.append(cmpCard);
    makeDraggable(cmpCard, cmpCard.querySelector('.studio-card-head'), 'card-compare');
    byId('compare-build-select-a').onchange = e => { studio.compareLeftBuildId = e.target.value; refreshCompareCard(); };
    byId('compare-build-select').onchange = e => { studio.compareBuildId = e.target.value; refreshCompareCard(); };
    byId('cmp-sync-toggle').onclick = () => {
      studio.compareSync = !studio.compareSync;
      const btn = byId('cmp-sync-toggle');
      if (btn) {
        btn.setAttribute('aria-pressed', String(studio.compareSync));
        btn.textContent = studio.compareSync ? '同步操作：开' : '同步操作：关';
      }
      syncCompareIframeFlags();
    };
    byId('cmp-mode-toggle').onclick = () => {
      studio.compareMode = studio.compareMode === 'curtain' ? 'split' : 'curtain';
      const slider = byId('compare-curtain-slider');
      if (slider) slider.hidden = studio.compareMode !== 'curtain';
      applyCompareViewportStyle();
    };
    byId('compare-viewport-preset').onchange = e => {
      studio.compareViewport = e.target.value || 'auto';
      applyCompareViewportStyle();
    };
    byId('cmp-theme-sync').onclick = () => {
      studio.compareThemeSync = !studio.compareThemeSync;
      byId('cmp-theme-sync')?.setAttribute('aria-pressed', String(studio.compareThemeSync));
      syncCompareIframeFlags();
    };
    byId('compare-curtain-slider').oninput = e => {
      studio.compareSliderPct = Number(e.target.value) || 50;
      applyCompareViewportStyle();
    };
    byId('cmp-close').onclick = () => { cmpCard.hidden = true; studio.compareVisible = false; syncLauncher(); };
    byId('cmp-adopt-btn').onclick = () => {
      if (!studio.compareBuildId) return;
      getBackend()?.resolveBuildDecision?.(studio.compareBuildId, 'adopt_stable', '', raw => {
        try {
          const res = JSON.parse(raw || '{}');
          toast(res.detail || res.error || '已处理定稿请求', res.ok ? 'success' : 'info');
        } catch { toast('已处理定稿请求', 'info'); }
        refreshCompareCard();
      });
    };
    byId('cmp-reject-btn').onclick = () => {
      if (!studio.compareBuildId) return;
      getBackend()?.resolveBuildDecision?.(studio.compareBuildId, 'reject', '双视口对比后驳回', raw => {
        try {
          const res = JSON.parse(raw || '{}');
          toast(res.detail || '已驳回此候选', 'info');
        } catch { toast('已驳回此候选', 'info'); }
      });
    };
    byId('cmp-blend-btn').onclick = () => {
      const inp = byId('task-input');
      if (inp) {
        inp.value = `对比左侧版本（${studio.compareLeftBuildId || '基线'}）与右侧版本（${studio.compareBuildId}），融合两者最顺手的交互与视觉细节生成新候选版本。`;
        inp.focus();
        toast('已填入双版本融合指令，回车发送', 'success');
      }
    };

    // 5b. 晨间决策收件箱抽屉绑定
    const inboxBtn = byId('morning-inbox-btn');
    const inboxDrawer = byId('morning-inbox-drawer');
    if (inboxBtn && inboxDrawer) {
      inboxBtn.onclick = () => {
        studio.inboxOpen = !studio.inboxOpen;
        inboxDrawer.hidden = !studio.inboxOpen;
        if (studio.inboxOpen) renderMorningInbox();
      };
      byId('inbox-close')?.addEventListener('click', () => {
        studio.inboxOpen = false;
        inboxDrawer.hidden = true;
      });
      byId('inbox-refresh')?.addEventListener('click', () => renderMorningInbox());
      byId('inbox-mark-all-seen')?.addEventListener('click', () => {
        getBackend()?.markBuildSeen?.('*', () => {
          toast('已将全部未阅候选标记为已阅', 'info');
          renderMorningInbox();
        });
      });
    }

    // 6. 📦 本地项目模块锁定卡 (#card-modules)
    const modCard = document.createElement('section');
    modCard.id = 'card-modules';
    modCard.className = 'studio-card modules-card';
    modCard.hidden = true;
    modCard.style.left = studio.positions['card-modules'].x + 'px';
    modCard.style.top = studio.positions['card-modules'].y + 'px';
    modCard.innerHTML = `
      <header class="studio-card-head">
        <span class="studio-card-badge">${ICONS.modules} 项目模块</span>
        <span id="modules-root-name" class="studio-card-title">本地目录</span>
        <div class="studio-card-actions">
          <button type="button" class="studio-icon-btn" id="mod-refresh" title="刷新扫描">↻</button>
          <button type="button" class="studio-icon-btn" id="mod-close">×</button>
        </div>
      </header>
      <div class="studio-card-body">
        <div id="modules-list" class="modules-list thin-scroll"></div>
      </div>
      <footer class="studio-card-foot">
        <span class="studio-foot-hint">勾选后拖动右侧圆点连线给 Agent</span>
      </footer>
    `;
    attachOutPort(modCard, 'card-modules');
    world.append(modCard);
    makeDraggable(modCard, modCard.querySelector('.studio-card-head'), 'card-modules');
    byId('mod-refresh').onclick = refreshProjectModules;
    byId('mod-close').onclick = () => { modCard.hidden = true; studio.modulesVisible = false; syncLauncher(); renderWires(); };

    // 7. 🎨 Upgrade #element-inspector into a Draggable Canvas Card + Reverse-Sync Style Button!
    const insp = byId('element-inspector');
    if (insp) {
      insp.classList.add('as-canvas-card');
      insp.style.left = studio.positions['element-inspector'].x + 'px';
      insp.style.top = studio.positions['element-inspector'].y + 'px';
      world.append(insp);
      attachOutPort(insp, 'element-inspector');
      makeDraggable(insp, insp.querySelector('.el-insp-head'), 'element-inspector');
      const actions = insp.querySelector('.el-insp-actions');
      if (actions && !byId('el-extract-style')) {
        const syncBtn = document.createElement('button');
        syncBtn.id = 'el-extract-style';
        syncBtn.type = 'button';
        syncBtn.className = 'pill-action';
        syncBtn.title = '把你手调的配色与圆角逆向同步回需求捏脸卡和规格文档';
        syncBtn.textContent = '🧬 提取风格';
        syncBtn.onclick = () => {
          const bg = byId('el-bg')?.value;
          const rad = Number(byId('el-radius')?.value);
          if (bg && bg !== '#ffffff') studio.params.accent = bg;
          if (Number.isFinite(rad) && rad >= 0) studio.params.radius = Math.min(24, rad);
          renderSculptorControls();
          if (studio.specMarkdown) {
            studio.specMarkdown = compileSpecMarkdown();
            if (byId('spec-textarea')) byId('spec-textarea').value = studio.specMarkdown;
            getBackend()?.saveSpecDoc?.(studio.specMarkdown);
          }
          saveStudio();
          toast('已将手调样式逆向同步回捏脸参数与规格文档', 'success');
        };
        actions.prepend(syncBtn);
      }
    }

    // 8. Left-Edge Unified Card Launcher + Workflow Preset Popover
    const launcher = document.createElement('nav');
    launcher.id = 'card-launcher';
    launcher.className = 'card-launcher floating-glass';
    launcher.setAttribute('aria-label', '画布卡片工具箱');
    launcher.innerHTML = `
      <button type="button" class="card-launcher-btn" id="launch-sculptor" aria-pressed="false">${ICONS.req}<span>需求</span></button>
      <button type="button" class="card-launcher-btn" id="launch-spec" aria-pressed="false">${ICONS.spec}<span>规格文档</span></button>
      <div class="card-launcher-sep"></div>
      <button type="button" class="card-launcher-btn" id="launch-add-agent">${ICONS.agent}<span>+ Agent</span></button>
      <button type="button" class="card-launcher-btn" id="launch-auto-wf">${ICONS.auto}<span>自动编排</span></button>
      <button type="button" class="card-launcher-btn" id="launch-presets" aria-pressed="false">${ICONS.preset}<span>配方库</span></button>
      <button type="button" class="card-launcher-btn" id="launch-run-wf">${ICONS.run}<span>运行编排</span></button>
      <button type="button" class="card-launcher-btn" id="launch-run-view" title="切到「任务执行」全景页，实时看三棒推理与日志">${ICONS.log}<span>任务执行</span></button>
      <div class="card-launcher-sep"></div>
      <button type="button" class="card-launcher-btn" id="launch-viewport" aria-pressed="true">${ICONS.viewport}<span>成品视口</span></button>
      <button type="button" class="card-launcher-btn" id="launch-ui-card" aria-pressed="false">${ICONS.ui}<span>UI 精修</span></button>
      <button type="button" class="card-launcher-btn" id="launch-compare" aria-pressed="false">${ICONS.compare}<span>双版对照</span></button>
      <button type="button" class="card-launcher-btn" id="launch-modules" aria-pressed="false">${ICONS.modules}<span>项目模块</span></button>
    `;
    overview.append(launcher);

    // 8b. Captain's Bridge HUD (航行模式切换：每步确认 / 自动直跑 + 实时航迹 + 航点放行卡片)
    const captainHud = document.createElement('section');
    captainHud.id = 'captain-hud';
    captainHud.className = 'captain-hud floating-glass';
    captainHud.setAttribute('aria-label', '船长航行控制台');
    captainHud.innerHTML = `
      <div class="captain-hud-row">
        <div class="captain-mode-seg" role="group" aria-label="航行控制模式">
          <button type="button" class="captain-mode-btn" id="cap-mode-step" aria-pressed="true" title="每棒 Agent 完成后停在交接点，展示摘要等你点放行或 @纠偏">每步确认</button>
          <button type="button" class="captain-mode-btn" id="cap-mode-auto" aria-pressed="false" title="全流程自动流转不中断（随时可底部 @Agent 纠偏）">自动直跑</button>
        </div>
        <span class="captain-hud-sep" aria-hidden="true"></span>
        <span id="cap-live-dot" class="cap-live-dot" data-tone="idle" aria-hidden="true"></span>
        <span id="cap-live-summary" class="captain-hud-summary mono">船长待命 · 点击「按文档开始开发」或「运行编排」起航</span>
        <button type="button" class="pill-action cap-resume-btn" id="cap-resume-btn" hidden>续跑上次 ↻</button>
        <button type="button" class="pill-action cap-runview-btn" id="cap-open-run" title="打开「任务执行」全景实时页">任务执行 ↗</button>
      </div>
      <div id="cap-stages-row" class="captain-stages-row" aria-label="全链路阶段实时观测（点击打开实时日志）"></div>
      <div id="cap-steers-row" class="captain-steers-row" hidden aria-label="待生效纠偏指令"></div>
      <div id="captain-waypoint" class="captain-waypoint" hidden>
        <div class="cap-wp-head">
          <span class="cap-wp-badge">航点把关</span>
          <strong id="cap-wp-title" class="cap-wp-title"></strong>
        </div>
        <pre id="cap-wp-summary" class="cap-wp-summary mono thin-scroll"></pre>
        <div id="cap-wp-files" class="cap-wp-files mono" hidden></div>
        <div class="cap-wp-actions">
          <button type="button" class="pill-primary" id="cap-wp-continue">放行下一棒 →</button>
          <button type="button" class="pill-action" id="cap-wp-steer">@让它修改</button>
          <button type="button" class="pill-action is-danger" id="cap-wp-abort">中止航行</button>
        </div>
      </div>
    `;
    overview.append(captainHud);

    byId('cap-mode-step').onclick = () => {
      stepGateEnabled = true;
      getBackend()?.setStepGate?.(true, () => {});
      renderCaptainHud(lastBackendState);
      toast('已切换为「每步确认」：每个 Agent 跑完会停下等你把关放行', 'success');
    };
    byId('cap-mode-auto').onclick = () => {
      stepGateEnabled = false;
      getBackend()?.setStepGate?.(false, () => {});
      renderCaptainHud(lastBackendState);
      toast('已切换为「自动直跑」：仍可随时在底部 @Agent 纠偏', 'info');
    };
    byId('cap-wp-continue').onclick = () => resolveCaptainGate('continue', '');
    byId('cap-wp-abort').onclick = () => resolveCaptainGate('abort', '');
    byId('cap-open-run').onclick = () => window.__nxsOpenRunView?.();
    byId('launch-run-view').onclick = () => window.__nxsOpenRunView?.();
    byId('cap-resume-btn').onclick = () => {
      const runId = byId('cap-resume-btn')?.dataset.runId || lastBackendState?.run || '';
      const b = getBackend();
      if (!b?.submit || !runId) return;
      const tab = activeTabObj();
      if (tab) {
        tab.boundRunId = runId;
        saveStudio();
      }
      awaitingRun = {tabId: studio.activeTabId, startedAt: Date.now(), prevRunId: ''};
      b.submit(`/resume ${runId}`, 'standard', ok => {
        if (ok) {
          toast(`已续跑 ${runId}：自动跳过已完成阶段，从断点继续执行`, 'success');
        } else {
          awaitingRun = null;
          toast('未能发起续跑，请检查当前状态', 'info');
        }
      });
    };
    byId('cap-wp-steer').onclick = () => {
      const wp = byId('captain-waypoint');
      const eng = wp?.dataset.engine || 'claude';
      const role = wp?.dataset.stageName || '架构规划';
      prefillMentionInDialog(eng, role);
    };

    const presetPop = document.createElement('aside');
    presetPop.id = 'preset-popover';
    presetPop.className = 'preset-popover floating-glass';
    presetPop.hidden = true;
    presetPop.innerHTML = `
      <div class="sc-label"><span>工作流一键配方</span><button type="button" class="studio-icon-btn" id="preset-close">×</button></div>
      <div id="preset-list" class="preset-list-col"></div>
      <div class="preset-save-row">
        <input id="preset-name-input" type="text" class="agent-role-select" placeholder="把当前编排存为新配方…">
        <button id="preset-save-btn" type="button" class="pill-action">保存</button>
      </div>
    `;
    overview.append(presetPop);

    const syncLauncher = () => {
      byId('launch-sculptor')?.setAttribute('aria-pressed', String(studio.sculptorVisible));
      byId('launch-spec')?.setAttribute('aria-pressed', String(studio.specVisible));
      byId('launch-viewport')?.setAttribute('aria-pressed', String(window.__nxsIsLiveFrameVisible ? window.__nxsIsLiveFrameVisible() : true));
      byId('launch-compare')?.setAttribute('aria-pressed', String(studio.compareVisible));
      byId('launch-modules')?.setAttribute('aria-pressed', String(studio.modulesVisible));
      byId('launch-ui-card')?.setAttribute('aria-pressed', String(!byId('element-inspector')?.hidden));
    };
    window.addEventListener('nxs-live-frame-visibility', syncLauncher);
    byId('launch-viewport').onclick = () => {
      const next = !(window.__nxsIsLiveFrameVisible ? window.__nxsIsLiveFrameVisible() : true);
      window.__nxsSetLiveFrameVisible?.(next);
      syncLauncher();
    };

    byId('launch-sculptor').onclick = () => {
      studio.sculptorVisible = !studio.sculptorVisible;
      sculptor.hidden = !studio.sculptorVisible;
      if (studio.sculptorVisible) { renderSculptorControls(); renderGrillStream(); focusCard(sculptor); }
      syncLauncher(); renderWires();
    };
    byId('launch-spec').onclick = () => {
      studio.specVisible = !studio.specVisible;
      if (studio.specVisible && !studio.specMarkdown) studio.specMarkdown = compileSpecMarkdown();
      if (byId('spec-textarea')) byId('spec-textarea').value = studio.specMarkdown;
      specCard.hidden = !studio.specVisible;
      if (studio.specVisible) focusCard(specCard);
      syncLauncher(); renderWires();
    };
    byId('launch-add-agent').onclick = () => {
      const eng = ENGINES[studio.engineCursor % ENGINES.length];
      studio.engineCursor++;
      const idx = studio.agentNodes.length;
      const newNode = {
        id: 'ag-' + eng.id + '-' + Date.now().toString(36).slice(-4),
        engine: eng.id,
        role: eng.defaultRole,
        prompt: defaultPromptForRole(eng.defaultRole),
        x: 1090 + (idx % 3) * 280,
        y: 150 + Math.floor(idx / 3) * 210,
      };
      studio.agentNodes.push(newNode);
      renderAgentCards();
      saveStudio();
      toast(`已在画布添加 ${eng.name} Agent 卡片`, 'success');
    };
    byId('launch-auto-wf').onclick = () => {
      getBackend()?.autoComposeWorkflow?.(studio.specMarkdown, 'auto', raw => {
        try { applyComposedWorkflow(JSON.parse(raw)); } catch {}
      });
    };
    const refreshPresets = () => {
      getBackend()?.listWorkflowPresets?.(raw => {
        try {
          const items = JSON.parse(raw || '[]');
          const list = byId('preset-list');
          list.replaceChildren(...items.map(p => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'preset-row';
            btn.innerHTML = `<span>${p.name}</span><span class="mono preset-tag">${p.builtin ? '内置' : '自定义'}</span>`;
            btn.onclick = () => {
              if (p.builtin) {
                getBackend()?.autoComposeWorkflow?.(studio.specMarkdown, p.id, r => {
                  try { applyComposedWorkflow(JSON.parse(r)); } catch {}
                });
              } else if (p.graph) {
                applyComposedWorkflow({name: p.name, ...p.graph});
              }
              presetPop.hidden = true;
              byId('launch-presets').setAttribute('aria-pressed', 'false');
            };
            return btn;
          }));
        } catch {}
      });
    };
    byId('launch-presets').onclick = () => {
      presetPop.hidden = !presetPop.hidden;
      byId('launch-presets').setAttribute('aria-pressed', String(!presetPop.hidden));
      if (!presetPop.hidden) refreshPresets();
    };
    byId('preset-close').onclick = () => { presetPop.hidden = true; byId('launch-presets').setAttribute('aria-pressed', 'false'); };
    byId('preset-save-btn').onclick = () => {
      const inp = byId('preset-name-input');
      const name = inp.value.trim();
      if (!name) return;
      getBackend()?.saveWorkflowPreset?.(name, JSON.stringify({nodes: studio.agentNodes, wires: studio.wires}), ok => {
        if (ok) { inp.value = ''; refreshPresets(); toast('已保存为我的工作流配方', 'success'); }
      });
    };
    byId('launch-run-wf').onclick = () => executeCanvasWorkflow();
    byId('launch-ui-card').onclick = () => {
      const el = byId('element-inspector');
      if (!el) return;
      el.hidden = !el.hidden;
      if (!el.hidden) { byId('toggle-edit-mode')?.click(); focusCard(el); }
      syncLauncher(); renderWires();
    };
    byId('launch-compare').onclick = () => {
      studio.compareVisible = !studio.compareVisible;
      cmpCard.hidden = !studio.compareVisible;
      if (studio.compareVisible) { refreshCompareCard(); focusCard(cmpCard); }
      syncLauncher();
    };
    byId('launch-modules').onclick = () => {
      studio.modulesVisible = !studio.modulesVisible;
      modCard.hidden = !studio.modulesVisible;
      if (studio.modulesVisible) { refreshProjectModules(); focusCard(modCard); }
      syncLauncher(); renderWires();
    };

    // --- @Agent Mention Autocomplete & Direct Steering in Bottom Dialog ---
    let mentionMenu = null;
    let mentionItems = [];
    let mentionIndex = 0;
    let mentionRange = null;

    function closeMentionMenu() {
      if (mentionMenu) {
        mentionMenu.remove();
        mentionMenu = null;
      }
      mentionItems = [];
      mentionRange = null;
    }

    function buildMentionCandidates() {
      const list = [];
      const coveredStages = new Set();
      for (const node of studio.agentNodes) {
        const engMeta = ENGINES.find(e => e.id === node.engine) || ENGINES[0];
        const sk = node._stageKey || ROLE_TO_STAGE[node.role] || 'worker';
        coveredStages.add(sk);
        const stStage = lastBackendState?.stages?.find(s => s.key === sk);
        const status = node._status || stStage?.status || 'idle';
        list.push({
          token: mentionTokenFor(node.engine, node.role),
          label: `@${engMeta.name} · ${node.role}`,
          desc: stStage ? `${STAGE_META[sk]?.name || sk}阶段 · ${engMeta.desc}` : engMeta.desc,
          engine: node.engine,
          role: node.role,
          stageKey: sk,
          status,
          statusText: STAGE_STATUS_TEXT[status] || '待命',
          nodeId: node.id,
        });
      }
      if (lastBackendState && Array.isArray(lastBackendState.stages)) {
        for (const stg of lastBackendState.stages) {
          if (coveredStages.has(stg.key)) continue;
          const engId = (stg.engine || stg.selectedEngine || 'codex').toLowerCase();
          const engMeta = ENGINES.find(e => e.id === engId) || {id: engId, name: engId};
          const role = stg.name || STAGE_META[stg.key]?.name || stg.key;
          list.push({
            token: `${role}`,
            label: `@${role}（${engMeta.name}）`,
            desc: `${stg.role || '后台阶段'} · 直接纠偏此阶段`,
            engine: engId,
            role,
            stageKey: stg.key,
            status: stg.status || 'idle',
            statusText: STAGE_STATUS_TEXT[stg.status] || '待命',
            nodeId: '',
          });
        }
      }
      return list;
    }

    function resolveMentionTarget(rawToken) {
      const clean = (rawToken || '').trim().replace(/^@/, '');
      if (!clean) return null;
      const lower = clean.toLowerCase();
      const candidates = buildMentionCandidates();
      const exact = candidates.find(c => c.token.toLowerCase() === lower);
      if (exact) return exact;
      const byNode = candidates.find(c => {
        const engName = (ENGINES.find(e => e.id === c.engine)?.name || c.engine).toLowerCase();
        return (
          c.engine.toLowerCase() === lower ||
          engName === lower ||
          c.role.toLowerCase() === lower ||
          `${engName}·${c.role}`.toLowerCase() === lower ||
          `${engName}(${c.role})`.toLowerCase() === lower ||
          c.stageKey === lower ||
          STAGE_META[c.stageKey]?.name === clean
        );
      });
      if (byNode) return byNode;
      const eng = ENGINES.find(e => e.id === lower || e.name.toLowerCase() === lower);
      if (eng) {
        const sk = ROLE_TO_STAGE[eng.defaultRole] || 'worker';
        return {
          token: mentionTokenFor(eng.id, eng.defaultRole),
          label: `@${eng.name} · ${eng.defaultRole}`,
          engine: eng.id,
          role: eng.defaultRole,
          stageKey: sk,
          nodeId: '',
        };
      }
      if (ROLE_TO_STAGE[clean]) {
        const sk = ROLE_TO_STAGE[clean];
        const stg = lastBackendState?.stages?.find(s => s.key === sk);
        const engId = (stg?.engine || stg?.selectedEngine || 'codex').toLowerCase();
        return {
          token: clean,
          label: `@${clean}`,
          engine: engId,
          role: clean,
          stageKey: sk,
          nodeId: '',
        };
      }
      return null;
    }

    function applyMentionPick(item) {
      const inp = byId('task-input');
      if (!inp || !item || !mentionRange) return;
      const before = inp.value.slice(0, mentionRange.start);
      const after = inp.value.slice(mentionRange.end);
      const inserted = `@${item.token} `;
      inp.value = before + inserted + after.replace(/^\s*/, '');
      const pos = before.length + inserted.length;
      inp.focus();
      inp.setSelectionRange(pos, pos);
      closeMentionMenu();
    }

    function renderMentionMenu() {
      const inp = byId('task-input');
      if (!inp || !mentionItems.length) {
        closeMentionMenu();
        return;
      }
      if (!mentionMenu) {
        mentionMenu = document.createElement('div');
        mentionMenu.className = 'nxs-mention-menu';
        mentionMenu.setAttribute('role', 'listbox');
        document.body.append(mentionMenu);
      }
      mentionMenu.innerHTML = `<div class="nxs-mention-head mono">选择要纠偏或修改的 Agent（↑↓ 切换，回车选中）</div>`;
      mentionItems.forEach((item, idx) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'nxs-mention-item' + (idx === mentionIndex ? ' is-active' : '');
        btn.innerHTML = `
          <span class="nxs-pop-dot" data-eng="${item.engine}"></span>
          <span class="nxs-pop-copy">
            <span class="nxs-pop-name">${item.label}</span>
            <span class="nxs-pop-desc">${item.desc}</span>
          </span>
          <span class="nxs-mention-badge mono" data-status="${item.status}">${item.statusText}</span>
        `;
        btn.onmousedown = e => e.preventDefault();
        btn.onclick = e => {
          e.preventDefault();
          e.stopPropagation();
          applyMentionPick(item);
        };
        mentionMenu.append(btn);
      });
      const rect = (byId('task-form') || inp).getBoundingClientRect();
      const mh = mentionMenu.offsetHeight || 180;
      const mw = mentionMenu.offsetWidth || 280;
      mentionMenu.style.left = Math.max(12, Math.min(window.innerWidth - mw - 12, rect.left + 14)) + 'px';
      mentionMenu.style.top = Math.max(12, rect.top - mh - 8) + 'px';
    }

    const taskInput = byId('task-input');
    if (taskInput) {
      taskInput.addEventListener('input', () => {
        const caret = taskInput.selectionStart ?? taskInput.value.length;
        const head = taskInput.value.slice(0, caret);
        const match = head.match(/(^|\s)@([^\s@]*)$/);
        if (!match) {
          closeMentionMenu();
          return;
        }
        const query = (match[2] || '').toLowerCase();
        const atPos = caret - match[2].length - 1;
        mentionRange = {start: atPos, end: caret};
        const all = buildMentionCandidates();
        mentionItems = query
          ? all.filter(c =>
              c.token.toLowerCase().includes(query) ||
              c.label.toLowerCase().includes(query) ||
              c.engine.toLowerCase().includes(query) ||
              c.role.toLowerCase().includes(query) ||
              (STAGE_META[c.stageKey]?.name || '').includes(query)
            )
          : all;
        mentionIndex = 0;
        renderMentionMenu();
      });

      taskInput.addEventListener('keydown', e => {
        if (!mentionMenu || !mentionItems.length) return;
        if (e.key === 'ArrowDown') {
          e.preventDefault();
          e.stopImmediatePropagation();
          mentionIndex = (mentionIndex + 1) % mentionItems.length;
          renderMentionMenu();
        } else if (e.key === 'ArrowUp') {
          e.preventDefault();
          e.stopImmediatePropagation();
          mentionIndex = (mentionIndex - 1 + mentionItems.length) % mentionItems.length;
          renderMentionMenu();
        } else if (e.key === 'Enter' || e.key === 'Tab') {
          e.preventDefault();
          e.stopImmediatePropagation();
          applyMentionPick(mentionItems[mentionIndex]);
        } else if (e.key === 'Escape') {
          e.preventDefault();
          e.stopImmediatePropagation();
          closeMentionMenu();
        }
      }, true);

      document.addEventListener('pointerdown', e => {
        if (mentionMenu && !mentionMenu.contains(e.target) && e.target !== taskInput) closeMentionMenu();
      });
    }

    function dispatchAgentMention(rawToken, problemText) {
      const target = resolveMentionTarget(rawToken);
      if (!target) return false;
      const cleanProblem = (problemText || '').trim();
      if (!cleanProblem) {
        toast(`请在 @${target.token} 后面写明要它修改的问题`, 'info');
        setTimeout(() => {
          const inp = byId('task-input');
          if (inp) {
            inp.value = `@${target.token} `;
            inp.focus();
            inp.setSelectionRange(inp.value.length, inp.value.length);
          }
        }, 0);
        return true;
      }
      const b = getBackend();
      if (!b?.steerAgent) {
        toast('后端纠偏通道尚未就绪，请稍候重试', 'info');
        return true;
      }
      const node = studio.agentNodes.find(n => n.id === target.nodeId) ||
        studio.agentNodes.find(n => (n._stageKey || ROLE_TO_STAGE[n.role]) === target.stageKey);
      if (node) {
        node._steerNote = cleanProblem;
        node._steerBaseLines = node._lines || 0;
        const cardEl = byId(node.id);
        if (cardEl) {
          cardEl.classList.remove('is-steered');
          void cardEl.offsetWidth;
          cardEl.classList.add('is-steered');
        }
      }
      b.steerAgent(target.engine, target.role, target.stageKey, cleanProblem, raw => {
        try {
          const res = JSON.parse(raw || '{}');
          if (res.ok) {
            if (node) {
              if (res.mode === 'next_stage_steer') {
                node._actionText = '已挂载纠偏，等待上游交接后生效';
              } else {
                node._status = 'running';
                node._statusText = res.mode === 'live_steer' ? '热纠偏生效中…' : '收到纠偏重跑中…';
              }
              node._liveLog = formatNodeLiveLog(node, null);
              applyNodeRuntimeToDom(byId(node.id), node);
            }
            if (res.mode === 'direct_dispatch' || res.mode === 'interrupt_and_redirect') {
              awaitingRun = {
                tabId: studio.activeTabId,
                startedAt: Date.now(),
                prevRunId: lastBackendState?.run || '',
              };
            }
            toast(res.detail || `已把问题发给 ${target.label}`, 'success');
          } else {
            toast(res.error || '发送纠偏失败', 'info');
          }
        } catch {
          toast(`已将纠偏发送给 ${target.label}`, 'success');
        }
      });
      return true;
    }

    // Smart Bottom Agent Dialog Intercept:
    // 1) @Agent <问题> -> directly steer/redirect that specific Agent!
    // 2) New app idea -> auto-spawns new Canvas Tab & opens Requirement Sculptor!
    window.__nxsHandleBottomSubmit = text => {
      closeMentionMenu();
      const clean = (text || '').trim();
      if (!clean) return false;
      const mentionMatch = clean.match(/^@([^\s：:]+)(?:[\s：:]+([\s\S]*))?$/);
      if (mentionMatch) {
        if (dispatchAgentMention(mentionMatch[1], mentionMatch[2] || '')) {
          return true;
        }
      }
      // Never hijack slash commands (/resume, /stage, /task, /dag...) into the requirement sculptor!
      if (clean.startsWith('/')) {
        if (/^\/(resume|stage)\b/i.test(clean)) {
          const m = clean.match(/^\/resume\s+([A-Za-z0-9_-]+)/i);
          const tab = activeTabObj();
          if (tab) {
            tab.boundRunId = m ? m[1] : (lastBackendState?.run || '');
            saveStudio();
          }
          awaitingRun = {tabId: studio.activeTabId, startedAt: Date.now(), prevRunId: ''};
        }
        return false;
      }
      const isIdea = /(我想做|想做|帮我做|帮我写|帮我开发|给我做|我要做|做一个|做个|设计一个|新建一个|开发一个|写一个|打造一个)/.test(clean);
      if (!isIdea && !studio.sculptorVisible) return false;
      window.__nxsReturnToCanvas?.();
      let spawnedTitle = '';
      if (isIdea) {
        const topic = extractTopicName(clean);
        if (shouldSpawnNewCanvas(topic)) {
          snapshotActiveTab();
          const newTab = createBlankTab(topic, false);
          newTab.params.appName = topic;
          newTab.sculptorVisible = true;
          studio.tabs.push(newTab);
          applyTabToDom(newTab);
          spawnedTitle = topic;
        } else {
          const curTab = studio.tabs.find(t => t.id === studio.activeTabId);
          if (curTab && (curTab.title === '主画布' || curTab.title.startsWith('画布 ')) && topic) {
            curTab.title = topic;
            renderCanvasTabs();
          }
          if (!studio.params.appName) studio.params.appName = topic;
        }
      }
      studio.sculptorVisible = true;
      sculptor.hidden = false;
      renderSculptorControls();
      renderGrillStream();
      sendGrillReply(clean);
      syncLauncher();
      renderWires();
      focusCard(sculptor);
      setTimeout(() => byId('grill-input')?.focus(), 120);
      toast(
        spawnedTitle
          ? `检测到新主题，已新开画布「${spawnedTitle}」（顶部标签可随时切回原画布）`
          : '已展开「需求」卡片并聚焦镜头：边调参数边回答追问，点「结束询问」自动出文档与工作流',
        'success'
      );
      return true;
    };

    // Load persisted studio state once backend is ready
    const hydrate = () => {
      const b = getBackend();
      if (!b?.loadCanvasStudio) {
        setTimeout(hydrate, 160);
        return;
      }
      b.loadCanvasStudio(raw => {
        try {
          const saved = JSON.parse(raw || '{}');
          if (Array.isArray(saved.tabs) && saved.tabs.length) {
            studio.tabs = saved.tabs;
            studio.activeTabId = saved.activeTabId || saved.tabs[0].id;
            const active = studio.tabs.find(t => t.id === studio.activeTabId) || studio.tabs[0];
            applyTabToDom(active);
            return;
          }
          if (saved.params) Object.assign(studio.params, saved.params);
          if (Array.isArray(saved.grillHistory) && saved.grillHistory.length) studio.grillHistory = saved.grillHistory;
          if (typeof saved.specMarkdown === 'string') studio.specMarkdown = saved.specMarkdown;
          if (Array.isArray(saved.agentNodes) && saved.agentNodes.length) studio.agentNodes = saved.agentNodes;
          if (Array.isArray(saved.wires)) studio.wires = saved.wires;
          if (saved.positions) Object.assign(studio.positions, saved.positions);
          if (Array.isArray(saved.lockedModules)) studio.lockedModules = saved.lockedModules;
        } catch {}
        renderCanvasTabs();
        renderAgentCards();
        renderWires();
      });
    };
    renderCanvasTabs();
    renderAgentCards();
    hydrate();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mountStudio);
  } else {
    mountStudio();
  }
})();
