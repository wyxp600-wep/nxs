// Runs in the preview's isolated script world. The application receives geometry and an id.
(() => {
  if (window === window.top) {
    if (globalThis.nxsTimelineControl) return;
    window.addEventListener("message", event => {
      const frame = document.getElementById("candidate");
      const value = event.data;
      if (frame && event.source === frame.contentWindow && event.origin === "null" &&
          globalThis.nxsTimeline && value?.type === "nxs-event") {
        const fields = ["button", "x", "y", "dx", "dy", "pressure", "tiltX", "tiltY", "delay"];
        const entry = {ms: Math.round(performance.now() - globalThis.nxsTimeline.started)};
        if (["down", "up", "move", "wheel", "shortcut", "release", "pen", "canvas", "ink", "unreadable", "unchanged"].includes(value.action)) {
          entry.action = value.action;
          for (const field of fields) {
            if (Number.isFinite(value[field])) entry[field] = Math.round(value[field]);
          }
          if (typeof value.key === "string" && value.key.length <= 24) entry.key = value.key;
          if (globalThis.nxsTimeline.events.length < 6000) globalThis.nxsTimeline.events.push(entry);
        }
        return;
      }
      if (!frame || event.source !== frame.contentWindow || event.origin !== "null" ||
          !value || value.type !== "nxs-mark" ||
          !["x", "y", "width", "height", "dx", "dy"].every(key => Number.isFinite(value[key]))) {
        return;
      }
      globalThis.nxsLastMark = {
        id: typeof value.id === "string" && /^[a-zA-Z][a-zA-Z0-9_-]{0,79}$/.test(value.id)
          ? value.id : "",
        x: value.x, y: value.y, width: value.width, height: value.height,
        dx: value.dx, dy: value.dy,
        stroke: Array.isArray(value.stroke) ? value.stroke.slice(0, 240).filter(p =>
          Array.isArray(p) && p.length === 2 && p.every(Number.isFinite)) : [],
      };
    });
    globalThis.nxsTimelineControl = (enabled, measure = false) => {
      const frame = document.getElementById("candidate");
      if (enabled) {
        globalThis.nxsTimeline = {started: performance.now(), events: []};
        frame?.contentWindow?.postMessage({type: "nxs-timeline", enabled: true, measure}, "*");
        return [];
      }
      frame?.contentWindow?.postMessage({type: "nxs-timeline", enabled: false}, "*");
      const events = globalThis.nxsTimeline?.events || [];
      globalThis.nxsTimeline = null;
      return events;
    };
    return;
  }

  let preview;
  const modifierKey = "__NXS_MODIFIER__";
  let locked = false;
  let previousTap = 0;
  document.addEventListener("keydown", event => {
    if (event.key !== modifierKey || event.repeat) return;
    const now = performance.now();
    if (previousTap && now - previousTap < 360) {
      locked = !locked;
      if (!locked) outline?.remove();
      previousTap = 0;
    } else previousTap = now;
  },true);
  window.addEventListener("message", event => {
    if (event.source !== window.parent || event.data?.type !== "nxs-style") return;
    preview?.remove();
    if (!event.data.css || typeof event.data.css !== "string" || event.data.css.length > 500) return;
    preview = document.createElement("style");
    preview.textContent = event.data.css;
    document.head?.append(preview);
  });
  let recording = false;
  let lastMove = 0;
  let measure = false;
  let sampling = false;
  const observeStroke = event => {
    if (!measure || sampling) return;
    const source = event.target;
    const rect = source.getBoundingClientRect();
    const x = Math.floor((event.clientX - rect.left) * source.width / rect.width);
    const y = Math.floor((event.clientY - rect.top) * source.height / rect.height);
    const tile = document.createElement("canvas");
    tile.width = tile.height = 9;
    const ctx = tile.getContext("2d", {willReadFrequently: true});
    const read = () => {
      ctx.clearRect(0, 0, 9, 9);
      ctx.drawImage(source, x-4, y-4, 9, 9, 0, 0, 9, 9);
      return ctx.getImageData(0, 0, 9, 9).data;
    };
    let before;
    try { before = read(); } catch { emit("unreadable", {}); return; }
    sampling = true;
    const probe = () => {
      sampling = false;
      if (!recording || !measure) return;
      let after;
      try { after = read(); } catch { emit("unreadable", {}); return; }
      const delay = performance.now() - event.timeStamp;
      if (after.some((v, i) => Math.abs(v - before[i]) >= 2)) emit("ink", {delay});
      else if (delay >= 250) emit("unchanged", {});
      else {
        sampling = true;
        requestAnimationFrame(probe);
      }
    };
    requestAnimationFrame(probe);
  };
  window.addEventListener("message", event => {
    if (event.source === window.parent && event.data?.type === "nxs-timeline") {
      recording = event.data.enabled === true;
      measure = recording && event.data.measure === true;
    }
  });
  const emit = (action, values) => {
    if (recording) window.parent.postMessage({type: "nxs-event", action, ...values}, "*");
  };
  document.addEventListener("pointerdown", event => emit("down", {
    x: event.clientX, y: event.clientY, button: event.button,
  }), true);
  document.addEventListener("pointerup", event => emit("up", {
    x: event.clientX, y: event.clientY, button: event.button,
  }), true);
  document.addEventListener("pointermove", event => {
    if (event.buttons && performance.now() - lastMove >= 50) {
      lastMove = performance.now();
      if (recording && event.isTrusted && event.target instanceof HTMLCanvasElement) {
        const started = event.timeStamp;
        observeStroke(event);
        requestAnimationFrame(() => emit("canvas", {delay: performance.now() - started}));
      }
      emit(event.pointerType === "pen" ? "pen" : "move", {x: event.clientX, y: event.clientY,
        button: event.buttons, pressure: Math.round(event.pressure*1000), tiltX: event.tiltX, tiltY: event.tiltY});
    }
  }, true);
  document.addEventListener("wheel", event => emit("wheel", {
    x: event.clientX, y: event.clientY, dx: event.deltaX, dy: event.deltaY,
  }), {capture: true, passive: true});
  for (const name of ["keydown","keyup"]) document.addEventListener(name, event => {
    const target = event.target;
    if (target instanceof Element && target.closest("input, textarea, [contenteditable]")) return;
    const modifier = [event.ctrlKey && "Ctrl", event.altKey && "Alt", event.shiftKey && "Shift",
      event.metaKey && "Meta"].filter(Boolean);
    if (modifier.length && /^(?:Key[A-Z]|Arrow\w+|Escape|Enter|Tab|F\d{1,2})$/.test(event.code)) {
      emit(name === "keydown" ? "shortcut" : "release", {key: [...modifier, event.code].join("+")});
    }
  }, true);

  let mark = null;
  let outline = null;
  document.addEventListener("pointerdown", event => {
    if (!((event.getModifierState(modifierKey) || locked) && event.button === 0 || event.button === 3)
        || !(event.target instanceof Element)) {
      return;
    }
    event.preventDefault();
    event.stopImmediatePropagation();
    const target = event.target.closest("[id]") || event.target;
    const rect = target.getBoundingClientRect();
    mark = {id: target.id, x: rect.x, y: rect.y, width: rect.width, height: rect.height,
      startX: event.clientX, startY: event.clientY};
    outline?.remove();
    if (event.shiftKey) {
      mark.stroke = [[event.clientX,event.clientY]];
      mark.id = "";
      outline = document.createElement("canvas");
      outline.width = innerWidth;
      outline.height = innerHeight;
      Object.assign(outline.style,{position:"fixed",inset:"0",pointerEvents:"none",zIndex:2147483647});
      document.body.append(outline);
      const brush = outline.getContext("2d");
      brush.strokeStyle="#d34e30";
      brush.lineWidth=3;
      brush.moveTo(event.clientX,event.clientY);
      return;
    }
    outline = document.createElement("span");
    Object.assign(outline.style, {
      position: "fixed", pointerEvents: "none", outline: "2px solid #41756a",
      background: "rgba(87, 144, 120, .12)", zIndex: 2147483647,
      top: rect.y + "px", left: rect.x + "px", width: rect.width + "px", height: rect.height + "px",
    });
    document.body.append(outline);
  }, true);
  document.addEventListener("pointermove", event => {
    if (mark?.stroke) {
      if (mark.stroke.length < 240) {
        mark.stroke.push([event.clientX,event.clientY]);
        const brush=outline.getContext("2d");
        brush.lineTo(event.clientX,event.clientY);
        brush.stroke();
      }
      return;
    }
    if (mark && outline) {
      outline.style.transform = `translate(${event.clientX - mark.startX}px, ${event.clientY - mark.startY}px)`;
    }
  }, true);
  document.addEventListener("pointerup", event => {
    if (!mark) {
      return;
    }
    event.preventDefault();
    event.stopImmediatePropagation();
    if (mark.stroke) {
      const xs=mark.stroke.map(p=>p[0]), ys=mark.stroke.map(p=>p[1]);
      const x=Math.min(...xs), y=Math.min(...ys);
      window.parent.postMessage({type:"nxs-mark",id:"",x,y,width:Math.max(...xs)-x,
        height:Math.max(...ys)-y,dx:0,dy:0,stroke:mark.stroke}, "*");
      mark=null;
      return;
    }
    window.parent.postMessage({type: "nxs-mark", ...mark,
      dx: event.clientX - mark.startX, dy: event.clientY - mark.startY}, "*");
    mark = null;
  }, true);
  document.addEventListener("pointercancel", () => {
    mark = null;
    outline?.remove();
  }, true);
  document.addEventListener("click", event => {
    if (locked || event.getModifierState(modifierKey)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, true);
})();
