<script lang="ts">
  import { onMount } from 'svelte';
  import { loadVerovio, ScoreView, type MeasureBox } from '../lib/score';
  import { locate, startOfMeasure, type Timeline } from '../lib/timeline';
  import { NOTE_TYPES, perform, ScoreEditor, type EditAction, type EditResult, type NoteType, type Step } from '../lib/edit';
  import type { Order, PitchMark, Player } from '../lib/types';
  import ScoreEditBar from './ScoreEditBar.svelte';

  let {
    player,
    xml,
    timeline,
    position,
    playing,
    silent,
    flagged,
    focus,
    count,
    marks,
    loopBars,
    goto,
    order = $bindable(),
    colour = $bindable(true),
    onseek,
    onedit,
    onsave,
  }: {
    player: Player;
    xml: string;
    timeline: Timeline;
    position: number;
    playing: boolean;
    silent: number[];
    flagged: number[];
    focus: { measure: number; n: number } | null;
    count: number;
    marks: Map<number, PitchMark>; // pitch-check marks by note index
    loopBars: { first: number; last: number } | null; // measure indices
    goto: { measure: number; n: number } | null; // scroll to a measure (n: each request)
    order: Order;
    colour?: boolean;
    onseek: (q: number) => void;
    /** While edits are unsaved, playback follows them: our note index -> its pitch now, or null
     * where it no longer sounds. `preview`: a note to sound once; `unsaved`: edits not saved. */
    onedit: (retuned: Map<number, number | null>, preview: number | null, unsaved: number) => void;
    /** Keep the corrected score; resolves to the player read from it. */
    onsave: (xml: string) => Promise<Player>;
  } = $props();

  let scroller: HTMLDivElement;
  let inner: HTMLDivElement;
  let host: HTMLDivElement;
  let view: ScoreView | null = null;
  let boxes = $state<MeasureBox[]>([]);
  let phase = $state<'loading' | 'ready' | 'failed'>('loading');
  let lastWidth = 0;

  // Correcting the score. The editor holds the MusicXML as it is now; `saved` is the text last
  // saved (or read). Plain variables, not state: `version` tells the page when they change.
  let editor = $state.raw<ScoreEditor | null>(null); // raw: the document itself, never proxied
  let saved = '';
  let written = new Map<string, number | null>(); // each drawn note's written pitch, as saved
  let retuned = new Map<number, number | null>();
  let editing = $state(false);
  let selected = $state<string | null>(null); // a note or rest
  let bar = $state<number | null>(null); // its bar, or a bar clicked between notes
  let version = $state(0);
  let add = $state(false);
  let saving = $state(false);
  let redrawing = $state(false);
  let message = $state('');
  let timer = 0; // a redraw from the MusicXML, waiting
  let tidying = 0; // a tidier drawing of notes moved in place, waiting
  let slowLayout = false; // a big score: moved notes stay as first drawn until a full redraw

  function draw() {
    if (!view || !host) return;
    const width = host.clientWidth;
    if (Math.abs(width - lastWidth) >= 8 || !host.firstChild) {
      lastWidth = width;
      host.innerHTML = view.render(width);
      view.paint(host);
      mark();
    }
    boxes = view.boxes(inner);
  }

  onMount(() => {
    let alive = true;
    let observer: ResizeObserver | undefined;
    let frame = 0;
    (async () => {
      try {
        const tk = await loadVerovio();
        if (!alive) return;
        view = new ScoreView(tk, player);
        // The editor stamps an id on every note first, so each drawn note can be found again.
        editor = parse(xml);
        saved = editor ? serialize(editor) : xml;
        if (!view.load(saved)) throw new Error('Verovio could not read the recognized score');
        draw();
        remember();
        phase = 'ready';
        if (view.unmatched) console.info(`score: ${view.matched} notes coloured, ${view.unmatched} not sung`);
        observer = new ResizeObserver(() => {
          cancelAnimationFrame(frame);
          frame = requestAnimationFrame(draw);
        });
        observer.observe(scroller);
        void document.fonts?.ready.then(draw); // lyrics move once their font arrives
      } catch (e) {
        console.error(e);
        phase = 'failed';
      }
    })();
    document.addEventListener('keydown', keydown);
    return () => {
      alive = false;
      observer?.disconnect();
      clearTimeout(timer);
      clearTimeout(tidying);
      document.removeEventListener('keydown', keydown);
    };
  });

  const cursor = $derived.by(() => {
    const at = locate(timeline, Math.max(0, position));
    const box = at && boxes[at.segment.measure];
    if (!at || !box) return null;
    return { x: box.left + at.fraction * (box.right - box.left), y: box.y - 6, h: box.h + 12, box };
  });

  // Follow the cursor while playing: scroll when it moves to a system out of view.
  let followed: Element | null = null;
  $effect(() => {
    if (!playing || !cursor || cursor.box.system === followed) return;
    followed = cursor.box.system;
    const { y, h } = cursor.box;
    if (y < scroller.scrollTop || y + h > scroller.scrollTop + scroller.clientHeight - 10) {
      scroller.scrollTo({ top: Math.max(0, y - 30), behavior: 'smooth' });
    }
  });

  // "Show in score": scroll to the warned measure and make the flags pulse.
  $effect(() => {
    if (!focus) return;
    const box = boxes[focus.measure];
    if (!box) return;
    scroller.scrollTo({ top: Math.max(0, box.y - 40), behavior: 'smooth' });
    scroller.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  });

  // The pitch check's marks go on the notes, and stay on through every re-layout.
  $effect(() => {
    const m = marks;
    if (phase !== 'ready' || !view) return;
    view.marks = new Map(m);
    view.paintMarks(host);
  });

  // A bar asked for (a pitch-check result): bring it into view.
  $effect(() => {
    if (!goto) return;
    const box = boxes[goto.measure];
    if (!box) return;
    scroller.scrollTo({ top: Math.max(0, box.y - 40), behavior: 'smooth' });
    scroller.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  });

  /** Boxes over these measures: neighbours on one system share a box (a split bar is one bar). */
  function bands(measures: number[]) {
    const groups: { x: number; y: number; w: number; h: number; last: number; system: Element | null }[] = [];
    for (const i of [...new Set(measures)].sort((a, b) => a - b)) {
      const b = boxes[i];
      if (!b) continue;
      const g = groups.at(-1);
      if (g && g.last === i - 1 && g.system === b.system) {
        const right = Math.max(g.x + g.w, b.x + b.w);
        const top = Math.min(g.y, b.y);
        const bottom = Math.max(g.y + g.h, b.y + b.h);
        Object.assign(g, { y: top, w: right - g.x, h: bottom - top, last: i });
      } else groups.push({ x: b.left - 4, y: b.y, w: b.x + b.w - b.left + 4, h: b.h, last: i, system: b.system });
    }
    return groups;
  }

  const flags = $derived(bands(flagged));
  const loopBands = $derived(
    loopBars ? bands(Array.from({ length: loopBars.last - loopBars.first + 1 }, (_, k) => loopBars.first + k)) : [],
  );

  function seek(e: MouseEvent) {
    if (editing) return pick(e);
    const measure = (e.target as Element).closest('g.measure');
    if (!measure) return;
    const index = [...host.querySelectorAll('g.measure')].indexOf(measure);
    const q = startOfMeasure(timeline, index, position);
    if (q !== null) onseek(q);
  }

  // --- correcting the score ------------------------------------------------------------------

  function parse(text: string): ScoreEditor | null {
    try {
      const doc = new DOMParser().parseFromString(text, 'application/xml');
      if (doc.getElementsByTagName('parsererror').length || doc.documentElement.nodeName !== 'score-partwise') return null;
      return new ScoreEditor(doc);
    } catch {
      return null;
    }
  }
  const serialize = (e: ScoreEditor) => new XMLSerializer().serializeToString(e.doc);

  /** The written pitch of every note playback knows, so an edit can move what it plays. */
  function remember() {
    written = new Map([...(view?.notesOf.keys() ?? [])].map((id) => [id, editor?.midi(id) ?? null]));
  }

  const info = $derived.by(() => {
    void version;
    return editing && selected && editor ? editor.info(selected) : null;
  });
  const barInfo = $derived.by(() => {
    void version;
    if (!editing || !editor || bar === null) return null;
    const time = editor.timeAt(bar);
    return { index: bar, label: editor.barNumber(bar), fifths: editor.keyAt(bar), ...time };
  });
  const parts = $derived.by(() => {
    void version;
    return editing && editor ? editor.partList() : [];
  });
  const history = $derived.by(() => {
    void version;
    return { count: editor?.count ?? 0, undo: !!editor?.canUndo, redo: !!editor?.canRedo };
  });
  const selectedBand = $derived(editing && bar !== null ? bands([bar]) : []);

  function toggleEditing() {
    if (editing && history.count) {
      message = 'Save or discard your changes first.';
      return;
    }
    editing = !editing;
    selected = bar = null;
    message = '';
  }

  /** The selected note glows; nothing else does. */
  function mark() {
    if (!host) return;
    host.querySelectorAll('[data-sel]').forEach((el) => el.removeAttribute('data-sel'));
    const el = editing && selected ? host.querySelector(`[id="${CSS.escape(selected)}"]`) : null;
    el?.setAttribute('data-sel', '');
  }
  $effect(() => {
    void [selected, editing, version];
    mark();
  });

  /** A click picks the note (or rest) under it, else the nearest one, else the bar. */
  function pick(e: MouseEvent) {
    if (!editor) return;
    const target = e.target as Element;
    const measures = [...host.querySelectorAll('g.measure')];
    let measure = target.closest('g.measure');
    if (!measure) {
      const origin = inner.getBoundingClientRect();
      const x = e.clientX - origin.left;
      const y = e.clientY - origin.top;
      measure = measures[boxes.findIndex((b) => x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h)] ?? null;
    }
    let el = target.closest('g.note, g.rest, g.mRest') ?? target.closest('g.chord')?.querySelector('g.note') ?? null;
    if (!el && measure) el = nearest(measure, e.clientX, e.clientY);
    const id = el && editor.has(el.id) ? el.id : null;
    const index = measure ? measures.indexOf(measure) : -1;
    selected = id;
    bar = id ? (editor.info(id)?.measure ?? index) : index >= 0 ? index : null;
    message = '';
  }

  function nearest(measure: Element, x: number, y: number): Element | null {
    let best: Element | null = null;
    let distance = 14; // px: a near miss still picks the note
    for (const el of measure.querySelectorAll('g.note, g.rest, g.mRest')) {
      const r = (el.querySelector('.notehead') ?? el).getBoundingClientRect();
      const d = Math.hypot(Math.max(r.left - x, 0, x - r.right), Math.max(r.top - y, 0, y - r.bottom));
      if (d < distance) {
        distance = d;
        best = el;
      }
    }
    return best;
  }

  /** Keep the selected note in view as the keys move it along. */
  function reveal() {
    const el = selected ? host.querySelector(`[id="${CSS.escape(selected)}"]`) : null;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const s = scroller.getBoundingClientRect();
    if (r.top < s.top + 20 || r.bottom > s.bottom - 20) {
      scroller.scrollBy({ top: r.top - s.top - s.height / 3, behavior: 'smooth' });
    }
  }

  function act(action: EditAction): boolean {
    if (!editor || !view || saving) return false;
    if (action.kind !== 'rename' && !selected && bar === null) {
      message = 'Click a note or a bar first.';
      return false;
    }
    const before = selected;
    const result = perform(editor, selected, bar, action);
    if (!result) {
      message = 'That change does not fit here.';
      version++;
      return false;
    }
    message = '';
    // A note added to a chord is the one to keep working on.
    if (action.kind === 'letter' && action.add) {
      const added = [...result.pitches].find(([id, [was, now]]) => id !== before && was === null && now !== null);
      if (added) selected = added[0];
    }
    show(result, action.kind === 'step' || action.kind === 'letter' || action.kind === 'accidental');
    return true;
  }

  function undo() {
    const result = !saving && editor?.undo();
    if (result) show(result, false);
  }
  function redo() {
    const result = !saving && editor?.redo();
    if (result) show(result, false);
  }

  /** Draw an edit and let playback follow it. */
  function show(result: EditResult, sound: boolean) {
    if (!editor || !view) return;
    version++;
    if (selected && !editor.has(selected)) selected = null;
    if (selected) bar = editor.info(selected)?.measure ?? bar;
    if (result.layout || timer) relayout();
    else {
      // A note moved to another line or space: draw again only the page it is on.
      for (const page of view.move(result.moved)) {
        const old = host.children[page - 1];
        if (!old) continue;
        old.insertAdjacentHTML('afterend', view.renderPage(page));
        old.remove();
      }
      view.paint(host);
      boxes = view.boxes(inner);
      mark();
      tidy();
    }
    follow(result, sound);
  }

  /** Notes moved in place keep their first stems and ledger lines; once the keys rest, lay the
   * score out again (unless that proved slow for this score). */
  function tidy() {
    clearTimeout(tidying);
    if (slowLayout) return;
    tidying = window.setTimeout(() => {
      tidying = 0;
      if (!view || timer) return; // a full redraw is coming anyway
      const start = performance.now();
      view.relayout();
      lastWidth = 0;
      draw();
      if (performance.now() - start > 1500) slowLayout = true;
    }, 700);
  }

  /** Anything but a moved note is laid out again, after a pause so quick keys draw once. */
  function relayout() {
    clearTimeout(timer);
    clearTimeout(tidying);
    tidying = 0;
    redrawing = true;
    timer = window.setTimeout(() => {
      timer = 0;
      if (editor && view) {
        view.reload(serialize(editor));
        lastWidth = 0;
        draw();
      }
      redrawing = false;
    }, 120);
  }

  /** Playback plays the edited pitches before they are saved; a note sounds as it changes. */
  function follow(result: EditResult, sound: boolean) {
    if (!view || !editor) return;
    let preview: number | null = null;
    for (const [id, [, now]] of result.pitches) {
      const was = written.get(id);
      const ours = view.notesOf.get(id) ?? [];
      for (const i of ours) {
        if (was === undefined || was === null) continue;
        const base = view.player.notes[i].pitch;
        const pitch = now === null ? null : base + now - was;
        if (pitch === base) retuned.delete(i);
        else retuned.set(i, pitch);
      }
      if (sound && now !== null && (preview === null || id === selected)) {
        preview = ours.length && was != null ? view.player.notes[ours[0]].pitch + now - was : now;
      }
    }
    onedit(new Map(retuned), preview, editor.count);
  }

  async function save() {
    if (!editor || !view || saving || !editor.count) return;
    saving = true;
    message = '';
    const text = serialize(editor);
    try {
      const fresh = await onsave(text);
      saved = text;
      editor.clearHistory();
      clearTimeout(timer);
      timer = 0;
      redrawing = false;
      // Match the notes again against the score as the server now reads it.
      view.reset(fresh);
      view.reload(text);
      lastWidth = 0;
      draw();
      remember();
      retuned = new Map();
      version++;
    } catch (e) {
      message = e instanceof Error ? e.message : 'The changes could not be saved.';
    } finally {
      saving = false;
    }
  }

  function discard() {
    if (!view || saving) return;
    editor = parse(saved);
    clearTimeout(timer);
    timer = 0;
    redrawing = false;
    view.reload(saved);
    lastWidth = 0;
    draw();
    retuned = new Map();
    selected = bar = null;
    message = '';
    version++;
    onedit(new Map(), null, 0);
  }

  // Leaving the page with changes unsaved asks first.
  $effect(() => {
    if (!history.count) return;
    const stay = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener('beforeunload', stay);
    return () => window.removeEventListener('beforeunload', stay);
  });

  const LENGTH_KEYS: Record<string, NoteType> = { '7': 'whole', '6': 'half', '5': 'quarter', '4': 'eighth', '3': '16th' };

  function keydown(e: KeyboardEvent) {
    if (!editing || !editor) return;
    const t = e.target as HTMLElement;
    if (t.closest?.('input, textarea, select, dialog, [role=slider]')) return;
    const mod = e.ctrlKey || e.metaKey;
    const key = e.key;
    if (mod && key.toLowerCase() === 'z') e.shiftKey ? redo() : undo();
    else if (mod && key.toLowerCase() === 'y') redo();
    else if (key === 'ArrowUp' || key === 'ArrowDown') {
      if (selected) act({ kind: 'step', by: (key === 'ArrowUp' ? 1 : -1) * (mod ? 7 : 1) });
    } else if (mod || e.altKey) return;
    else if (key === 'ArrowLeft' || key === 'ArrowRight') {
      const next = selected && editor.neighbour(selected, key === 'ArrowRight' ? 1 : -1);
      if (next) {
        selected = next;
        bar = editor.info(next)?.measure ?? bar;
        requestAnimationFrame(reveal);
      }
    } else if (/^[a-g]$/i.test(key)) {
      if (selected) act({ kind: 'letter', step: key.toUpperCase() as Step, add: e.shiftKey || add });
    } else if (key === '+' || key === '#') act({ kind: 'accidental', sign: 'sharp' });
    else if (key === '-') act({ kind: 'accidental', sign: 'flat' });
    else if (key === '=') act({ kind: 'accidental', sign: 'natural' });
    else if (key in LENGTH_KEYS) act({ kind: 'length', type: LENGTH_KEYS[key], dots: 0 });
    else if (key === '.') {
      const type = info?.type as NoteType | undefined;
      if (info && type && NOTE_TYPES.includes(type)) act({ kind: 'length', type, dots: info.dots ? 0 : 1 });
    } else if (key === 'Delete' || key === 'Backspace') act({ kind: 'delete' });
    else if (key === 'Escape') selected = bar = null;
    else return;
    e.preventDefault();
  }
</script>

<section class={['score-panel', { editing }]} aria-label="Score">
  <div class="panel-head">
    <h2>Score</h2>
    <div class="seg" role="group" aria-label="Order">
      <button class={{ on: order === 'performed' }} aria-pressed={order === 'performed'} onclick={() => (order = 'performed')}
        >Performed</button
      >
      <button class={{ on: order === 'written' }} aria-pressed={order === 'written'} onclick={() => (order = 'written')}
        >As written</button
      >
    </div>
    <label class="switch"><input type="checkbox" bind:checked={colour} /><span>Colour voices</span></label>
    {#if phase === 'ready' && editor}
      <button class={['btn', editing ? 'primary' : 'ghost', 'edit-toggle']} aria-pressed={editing} onclick={toggleEditing}
        title={editing ? 'Stop correcting the score' : 'Correct wrong notes, keys, times and part names'}
        >{editing ? 'Done' : 'Edit score'}</button
      >
    {/if}
  </div>
  {#if editing}
    <ScoreEditBar
      {info}
      bar={barInfo}
      {parts}
      count={history.count}
      canUndo={history.undo}
      canRedo={history.redo}
      {saving}
      {redrawing}
      {message}
      bind:add
      {act}
      {undo}
      {redo}
      {save}
      {discard}
    />
  {:else if message}
    <p class="edit-msg" role="status">{message}</p>
  {/if}
  <div class={['score', { mono: !colour, checked: marks.size > 0, editing }]} data-off={silent.join(' ')} bind:this={scroller}>
    <div class="score-inner" bind:this={inner}>
      <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
      <div bind:this={host} onclick={seek}
        title={editing ? 'Click a note to correct it, or a bar to change its key or time' : 'Click a measure to play from there'}
      ></div>
      {#if phase === 'loading'}
        <div class="loading"><span class="bar indeterminate" style="width:200px"><i></i></span>Engraving the score…</div>
      {:else if phase === 'failed'}
        <p class="error" style="margin:16px">
          The score could not be drawn in this browser, but playback and downloads still work.
        </p>
      {/if}
      <div class="sel-bands" aria-hidden="true">
        {#each selectedBand as b}
          <div class="sel-band" style="left:{b.x - 3}px; top:{b.y - 4}px; width:{b.w + 6}px; height:{b.h + 8}px"></div>
        {/each}
      </div>
      <div class="loop-bands" aria-hidden="true">
        {#each loopBands as b}
          <div class="loop-band" style="left:{b.x - 3}px; top:{b.y - 4}px; width:{b.w + 6}px; height:{b.h + 8}px"></div>
        {/each}
      </div>
      {#key focus?.n}
        <div class="flags" aria-hidden="true">
          {#each flags as f}
            <div class={['flag', { pulse: !!focus }]}
             
             
              style="left:{f.x - 3}px; top:{f.y - 4}px; width:{f.w + 6}px; height:{f.h + 8}px"
            ></div>
          {/each}
        </div>
      {/key}
      <div class={['cursor', { on: !!cursor && (playing || position > 0) }]}
       
       
        aria-hidden="true"
        style={cursor ? `transform: translate(${cursor.x}px, ${cursor.y}px); height: ${cursor.h}px` : ''}
      >
        <span class={['count', { show: count > 0 }]}>{count}</span>
      </div>
    </div>
  </div>
</section>
