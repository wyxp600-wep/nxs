'use strict';

// Zero-dependency centralized frontend store + monotonic request tickets
// to eliminate ad-hoc QWebChannel callback races across workbench.js and canvas_studio.js.
window.workbenchStore = (() => {
  const state = {
    snapshot: null,
    rev: 0,
    activeBuildId: '',
    loadedBuildId: '',
    dagModesExpanded: false,
    lastValidDagMode: 'auto',
  };
  const tickets = new Map();
  const listeners = new Set();

  function notify(type, payload) {
    for (const fn of listeners) {
      try { fn(state, type, payload); } catch {}
    }
  }

  return {
    getState() {
      return state;
    },
    get(key) {
      return state[key];
    },
    dispatch(type, payload = {}) {
      if (type === 'STATE_SYNC') {
        state.snapshot = payload.snapshot ?? state.snapshot;
        if (typeof payload.rev === 'number') state.rev = payload.rev;
      } else if (type === 'BUILD_ACTIVE') {
        state.activeBuildId = String(payload.buildId || '');
      } else if (type === 'BUILD_LOADED') {
        state.loadedBuildId = String(payload.buildId || '');
      } else if (type === 'DAG_MODE') {
        if (typeof payload.expanded === 'boolean') state.dagModesExpanded = payload.expanded;
        if (typeof payload.mode === 'string' && payload.mode) state.lastValidDagMode = payload.mode;
      } else if (type === 'PROJECT_RESET') {
        state.activeBuildId = '';
        state.loadedBuildId = '';
        tickets.clear();
      }
      notify(type, payload);
      return state;
    },
    nextTicket(channel) {
      const next = (tickets.get(channel) || 0) + 1;
      tickets.set(channel, next);
      return next;
    },
    isLatestTicket(channel, token) {
      return tickets.get(channel) === token;
    },
    currentTicket(channel) {
      return tickets.get(channel) || 0;
    },
    subscribe(fn) {
      if (typeof fn !== 'function') return () => {};
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
  };
})();
