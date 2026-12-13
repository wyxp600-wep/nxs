'use strict';

// Lightweight GPU-friendly motion hooks (no background canvas loop).
window.workbenchMotion = (() => {
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const levels = [
    {id: 'cinema', name: '精致'},
    {id: 'subtle', name: '轻量'},
    {id: 'extreme', name: '极致'},
  ];
  let currentLevel = 0;
  let audio = null;
  let audioEnabled = false;
  let lastTick = 0;
  let themeTimer = 0;
  let wipeAnim = null;

  const liveMotion = () => !reduced.matches;

  function cardMotion(card, name, duration) {
    if (!card || !liveMotion()) return;
    const cl = 'fx-' + name;
    card.classList.remove(cl);
    requestAnimationFrame(() => card.classList.add(cl));
    setTimeout(() => card.classList.remove(cl), duration);
  }

  function tone(shape, from, to, length, volume, delay = 0) {
    if (!audioEnabled || audio?.state !== 'running' || document.hidden) return;
    const start = audio.currentTime + delay;
    const osc = audio.createOscillator();
    const gain = audio.createGain();
    osc.type = shape;
    osc.frequency.setValueAtTime(from, start);
    osc.frequency.exponentialRampToValueAtTime(to, start + length);
    gain.gain.setValueAtTime(volume, start);
    gain.gain.exponentialRampToValueAtTime(0.0008, start + length);
    osc.connect(gain).connect(audio.destination);
    osc.start(start);
    osc.stop(start + length);
  }

  function chime() {
    [880, 1318.5, 1760].forEach((freq, i) => tone('sine', freq, freq, 0.45, 0.035 / (i + 1), i * 0.04));
  }

  function updateLevel(button) {
    const level = levels[currentLevel];
    document.documentElement.dataset.motion = level.id;
    if (button) button.textContent = '动效 · ' + (liveMotion() ? level.name : '随系统减弱');
  }

  function themeChange(dark, button) {
    clearTimeout(themeTimer);
    wipeAnim?.cancel();
    const apply = () => { document.documentElement.dataset.theme = dark ? 'dark' : 'light'; };
    if (!liveMotion() || !button) { apply(); return; }
    const veil = document.getElementById('theme-wipe');
    if (!veil) { apply(); return; }
    const rect = button.getBoundingClientRect();
    const x = rect.left + rect.width / 2;
    const y = rect.top + rect.height / 2;
    const r = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
    const origin = ` at ${x}px ${y}px)`;
    veil.style.backgroundColor = dark ? '#0e1018' : '#f4f5f9';
    wipeAnim = veil.animate([
      {clipPath: 'circle(0px' + origin, opacity: 0.85},
      {clipPath: `circle(${r}px` + origin, opacity: 0},
    ], {duration: 360, easing: 'cubic-bezier(.22,1,.36,1)'});
    themeTimer = setTimeout(apply, 110);
  }

  function scramble(node, text) {
    if (!node) return;
    node.setAttribute('aria-label', text || '');
    node.textContent = text || '';
  }

  function stream(node, first) {
    if (liveMotion() && first && node?.animate) {
      node.animate([{backgroundColor: '#10b98120'}, {backgroundColor: 'transparent'}], {duration: 140});
    }
    if (audioEnabled && performance.now() - lastTick > 110) {
      lastTick = performance.now();
      tone('sine', 760, 820, 0.025, 0.015);
    }
  }

  async function toggleAudio(button) {
    if (!window.AudioContext) return;
    audioEnabled = !audioEnabled;
    button?.setAttribute('aria-pressed', String(audioEnabled));
    if (audioEnabled) {
      audio ||= new AudioContext();
      try { await audio.resume(); chime(); }
      catch { audioEnabled = false; button?.setAttribute('aria-pressed', 'false'); }
    }
  }

  function pressKey(node) {
    if (liveMotion() && node?.animate) {
      node.animate([{transform: 'translateY(1px) scale(.92)'}, {transform: 'none'}], {duration: 140});
    }
  }

  updateLevel(document.getElementById('motion-tier'));
  reduced.addEventListener('change', () => updateLevel(document.getElementById('motion-tier')));

  return {
    handoff(_source, target) { cardMotion(target, 'recoil', 420); chime(); },
    complete(target) { cardMotion(target, 'pop', 360); chime(); },
    fault(card, kind) { cardMotion(card, kind === 'abort' ? 'brake' : 'shake', 460); },
    themeChange,
    scramble,
    stream,
    toggleAudio,
    cycle(button) { currentLevel = (currentLevel + 1) % levels.length; updateLevel(button); },
    pressKey,
    pop(node) { cardMotion(node, 'pop', 280); },
    wave() {},
  };
})();
