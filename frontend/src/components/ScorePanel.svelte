<script lang="ts">
  import { onMount } from 'svelte';
  import { loadVerovio, ScoreView, type MeasureBox } from '../lib/score';
  import { locate, startOfMeasure, type Timeline } from '../lib/timeline';
  import type { Order, PitchMark, Player } from '../lib/types';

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
  } = $props();

  let scroller: HTMLDivElement;
  let inner: HTMLDivElement;
  let host: HTMLDivElement;
  let view: ScoreView | null = null;
  let boxes = $state<MeasureBox[]>([]);
  let phase = $state<'loading' | 'ready' | 'failed'>('loading');
  let lastWidth = 0;

  function draw() {
    if (!view || !host) return;
    const width = host.clientWidth;
    if (Math.abs(width - lastWidth) >= 8 || !host.firstChild) {
      lastWidth = width;
      host.innerHTML = view.render(width);
      view.paint(host);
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
        if (!view.load(xml)) throw new Error('Verovio could not read the recognized score');
        draw();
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
    return () => {
      alive = false;
      observer?.disconnect();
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
    const measure = (e.target as Element).closest('g.measure');
    if (!measure) return;
    const index = [...host.querySelectorAll('g.measure')].indexOf(measure);
    const q = startOfMeasure(timeline, index, position);
    if (q !== null) onseek(q);
  }
</script>

<section class="score-panel" aria-label="Score">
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
  </div>
  <div class={['score', { mono: !colour, checked: marks.size > 0 }]} data-off={silent.join(' ')} bind:this={scroller}>
    <div class="score-inner" bind:this={inner}>
      <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
      <div bind:this={host} onclick={seek} title="Click a measure to play from there"></div>
      {#if phase === 'loading'}
        <div class="loading"><span class="bar indeterminate" style="width:200px"><i></i></span>Engraving the score…</div>
      {:else if phase === 'failed'}
        <p class="error" style="margin:16px">
          The score could not be drawn in this browser, but playback and downloads still work.
        </p>
      {/if}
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
