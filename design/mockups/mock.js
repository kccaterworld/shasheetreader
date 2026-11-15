// Mockup behaviour only: a cursor that walks the real engraving at the chosen tempo, a visual
// count-in and click, mute/solo/feature states, warning highlights and the report dialog.
// There is no audio here; the real player will schedule Web Audio against the same timeline.
(() => {
  const root = document.documentElement;
  const app = document.querySelector('.app');
  const score = document.querySelector('.score');
  const inner = document.querySelector('.score-inner');
  // Two engravings: wide for desktop, narrow for phones. Whichever is showing drives the cursor.
  const svgs = [...inner.querySelectorAll('svg[data-layout]')];
  const cursor = inner.querySelector('.cursor');
  const count = cursor.querySelector('.count');
  const flags = inner.querySelector('.flags');
  let measures = [];
  // Beats per measure as the pipeline measured them (the fermata bars are split 3 + 1).
  const BEATS = [1, 4, 4, 4, 3, 1, 4, 4, 4, 3, 1, 4, 4, 4, 3];
  const TOTAL = BEATS.reduce((a, b) => a + b, 0);
  const starts = BEATS.map((_, i) => BEATS.slice(0, i).reduce((a, b) => a + b, 0));

  let boxes = [];
  function rel(r) {
    const o = inner.getBoundingClientRect();
    return { x: r.left - o.left, y: r.top - o.top, w: r.width, h: r.height };
  }
  function layout() {
    const svg = svgs.find((s) => s.getBoundingClientRect().width > 0) || svgs[0];
    measures = [...svg.querySelectorAll('g.measure')];
    boxes = measures.map((m) => {
      const box = rel(m.getBoundingClientRect());
      const notes = [...m.querySelectorAll('g.note')].map((n) => n.getBoundingClientRect().left);
      const left = notes.length ? rel({ left: Math.min(...notes), top: 0, width: 0, height: 0 }).x - 4 : box.x;
      return { ...box, left, right: box.x + box.w - 6, sys: m.closest('g.system') };
    });
    drawFlags();
    place(beat);
  }

  // Flags: measures a warning points at
  let flagged = [];
  function drawFlags(pulse = false) {
    flags.innerHTML = '';
    // Neighbouring flagged measures on one system share a box (a split bar is one bar to a singer)
    const groups = [];
    for (const i of [...new Set(flagged)].sort((a, b) => a - b)) {
      const b = boxes[i];
      if (!b) continue;
      const g = groups.at(-1);
      if (g && g.last === i - 1 && g.sys === b.sys) {
        const right = Math.max(g.x + g.w, b.x + b.w), bottom = Math.max(g.y + g.h, b.y + b.h);
        const top = Math.min(g.y, b.y);
        Object.assign(g, { y: top, w: right - g.x, h: bottom - top, last: i });
      } else groups.push({ x: b.left - 4, y: b.y, w: b.x + b.w - b.left + 4, h: b.h, last: i, sys: b.sys });
    }
    for (const b of groups) {
      const f = document.createElement('div');
      f.className = 'flag' + (pulse ? ' pulse' : '');
      Object.assign(f.style, { left: `${b.x - 3}px`, top: `${b.y - 4}px`, width: `${b.w + 6}px`, height: `${b.h + 8}px` });
      flags.append(f);
    }
  }
  document.querySelectorAll('[data-measures]').forEach((li) => {
    const ids = li.dataset.measures.split(',').map(Number);
    flagged.push(...ids);
    li.querySelector('[data-show]')?.addEventListener('click', () => {
      drawFlags(true);
      const b = boxes[ids[0]];
      score.scrollTo({ top: Math.max(0, b.y - 40), behavior: 'smooth' });
      score.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    });
  });

  // Playback clock
  let beat = 0, playing = false, last = 0, countIn = 0;
  const tempo = document.querySelector('[data-tempo]');
  const bpmOut = document.querySelector('[data-bpm]');
  const now = document.querySelector('[data-now]');
  const total = document.querySelector('[data-total]');
  const fill = document.querySelector('[data-scrub] .fill');
  const beatDot = document.querySelector('[data-beat]');
  const metronome = document.querySelector('[data-metronome]');
  const countInBox = document.querySelector('[data-countin]');
  const bpm = () => Number(tempo.value);
  const clock = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;

  function place(b) {
    const i = Math.max(0, starts.findLastIndex((s) => s <= b));
    const box = boxes[i];
    if (!box) return;
    const frac = Math.min(1, (b - starts[i]) / BEATS[i]);
    const x = box.left + frac * (box.right - box.left);
    Object.assign(cursor.style, { transform: `translate(${x}px, ${box.y - 6}px)`, height: `${box.h + 12}px` });
    now.textContent = clock((b * 60) / bpm());
    fill.style.width = `${(100 * b) / TOTAL}%`;
    // Keep the cursor in view inside the scrolling score
    const view = score.getBoundingClientRect();
    if (playing && (box.y + box.h > score.scrollTop + view.height || box.y < score.scrollTop)) {
      score.scrollTo({ top: Math.max(0, box.y - 30), behavior: 'smooth' });
    }
  }
  function tick(t) {
    if (!playing) return;
    const dt = (t - last) / 1000;
    last = t;
    const step = (dt * bpm()) / 60;
    if (countIn > 0) {
      const before = Math.ceil(countIn);
      countIn -= step;
      const after = Math.ceil(countIn);
      if (after !== before || !count.classList.contains('show')) pulseBeat(after > 0 ? 5 - after : 0);
      if (countIn <= 0) count.classList.remove('show');
    } else {
      const before = Math.floor(beat);
      beat += step;
      if (Math.floor(beat) !== before && metronome.checked) pulseBeat();
      if (beat >= TOTAL) { beat = TOTAL; stop(); }
    }
    place(beat);
    requestAnimationFrame(tick);
  }
  function pulseBeat(n) {
    if (n) { count.textContent = n; count.classList.add('show'); }
    beatDot.classList.remove('hit');
    void beatDot.offsetWidth;
    beatDot.classList.add('hit');
  }
  function start() {
    if (beat >= TOTAL) beat = 0;
    playing = true;
    app.classList.add('playing');
    cursor.classList.add('on');
    countIn = countInBox.checked && beat === 0 ? 4 : 0;
    last = performance.now();
    requestAnimationFrame(tick);
  }
  function stop() {
    playing = false;
    app.classList.remove('playing');
    count.classList.remove('show');
  }
  document.querySelector('[data-play]').addEventListener('click', () => (playing ? stop() : start()));
  document.addEventListener('keydown', (e) => {
    if (e.code === 'Space' && !e.target.closest('input, textarea, select, button, dialog')) {
      e.preventDefault();
      playing ? stop() : start();
    }
  });
  document.querySelector('[data-scrub]').addEventListener('click', (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    beat = Math.max(0, Math.min(TOTAL, ((e.clientX - r.left) / r.width) * TOTAL));
    cursor.classList.add('on');
    place(beat);
  });
  tempo.addEventListener('input', () => {
    bpmOut.textContent = tempo.value;
    total.textContent = clock((TOTAL * 60) / bpm());
    place(beat);
  });

  // Mixer: mute, solo, feature
  const voices = [...document.querySelectorAll('.voice')];
  function refreshMix() {
    const soloed = voices.filter((v) => v.querySelector('[data-solo]').classList.contains('on'));
    voices.forEach((v) => {
      const muted = v.querySelector('[data-mute]').classList.contains('on');
      const silent = muted || (soloed.length > 0 && !soloed.includes(v));
      v.classList.toggle('silent', silent);
      score.classList.toggle(`off-${v.dataset.v}`, silent);
    });
  }
  voices.forEach((v) => {
    v.querySelectorAll('.tog').forEach((b) =>
      b.addEventListener('click', () => {
        b.classList.toggle('on');
        b.setAttribute('aria-pressed', b.classList.contains('on'));
        refreshMix();
      }),
    );
    v.querySelector('input[type=radio]').addEventListener('change', () => {
      voices.forEach((o) => {
        const on = o === v;
        o.classList.toggle('featured', on);
        o.querySelector('[data-vol]').value = on ? 100 : 60;
        o.querySelector('[data-pan]').value = on ? 0 : (o.dataset.v % 2 ? -25 : 25);
      });
    });
  });
  // Fake level meters while playing
  setInterval(() => {
    voices.forEach((v) => {
      const lvl = playing && !v.classList.contains('silent')
        ? (v.querySelector('[data-vol]').value / 100) * (0.45 + Math.random() * 0.55) : 0;
      v.style.setProperty('--lvl', lvl.toFixed(2));
    });
  }, 110);

  // Order toggle and colour switch
  document.querySelectorAll('.seg button').forEach((b, _, all) =>
    b.addEventListener('click', () => all.forEach((o) => {
      o.classList.toggle('on', o === b);
      o.setAttribute('aria-pressed', o === b);
    })),
  );
  document.querySelector('[data-colour]').addEventListener('change', (e) =>
    score.classList.toggle('mono', !e.target.checked));

  // Report dialog
  const dialog = document.querySelector('[data-report]');
  document.querySelector('[data-open-report]').addEventListener('click', () => {
    dialog.querySelector('.sent').hidden = true;
    dialog.showModal();
  });
  dialog.querySelector('[data-send]').addEventListener('click', (e) => {
    e.preventDefault();
    dialog.querySelector('.sent').hidden = false;
    setTimeout(() => dialog.close(), 1600);
  });
  document.querySelectorAll('a[download]').forEach((a) => a.addEventListener('click', (e) => e.preventDefault()));

  new ResizeObserver(layout).observe(inner);
  document.fonts?.ready.then(layout);
  layout();
  // mock.html#beat=14 parks the cursor mid-piece, for screenshots
  const parked = /beat=(\d+(?:\.\d+)?)/.exec(location.hash);
  if (parked) { beat = Number(parked[1]); cursor.classList.add('on'); place(beat); }
  root.classList.add('ready');
})();
