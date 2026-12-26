<script lang="ts">
  // Practising one voice: loop a few bars, hear the first note, sing a take and see how each
  // note sat. The take is recorded and checked in this browser; nothing is uploaded.
  import { onDestroy } from 'svelte';
  import type { Engine } from '../lib/audio';
  import { check, noteName, type Verdict } from '../lib/pitch';
  import { Recorder, RecorderError, wav } from '../lib/record';
  import { beatName, locate, span, whereIs, type Timeline } from '../lib/timeline';
  import type { Loop, PitchMark, Player, TakeMode } from '../lib/types';

  let {
    player,
    timeline,
    engine,
    featured,
    bpm,
    counting,
    playing,
    position,
    loop = $bindable(),
    marks = $bindable(),
    taking = $bindable(),
    onshow,
  }: {
    player: Player;
    timeline: Timeline;
    engine: Engine | null;
    featured: number;
    bpm: number;
    counting: { beats: number; beat: number };
    playing: boolean;
    position: number;
    loop: Loop;
    marks: Map<number, PitchMark>;
    taking: TakeMode | null;
    onshow: (measure: number) => void;
  } = $props();

  const TIPS_KEY = 'practice-tips-seen';
  const MODES: { id: TakeMode; label: string; title: string }[] = [
    { id: 'all', label: 'Everyone', title: 'Sing with every voice, yours included (use headphones)' },
    { id: 'others', label: 'Others', title: 'Sing your part against the other voices' },
    { id: 'click', label: 'Click', title: 'Sing to the click alone' },
  ];

  type Phase = 'idle' | 'starting' | 'recording' | 'checking';
  interface Take {
    from: number;
    to: number;
    t0: number; // audio clock time of `from`
    spq: number; // seconds per quarter note
    voice: number;
    bpm: number;
    timeline: Timeline;
  }
  interface Result {
    verdicts: Verdict[];
    offset: number;
    voice: number;
    url: string;
  }

  let mode = $state<TakeMode>('all');
  let phase = $state<Phase>('idle');
  let take = $state.raw<Take | null>(null);
  let result = $state.raw<Result | null>(null);
  let error = $state('');
  let tips: HTMLDialogElement;
  let recorder: Recorder | null = null;
  let seen = false; // the take's playback has started (so stopping means the take is over)
  let spoiled = false;
  let wasClicking = false;

  const voiceName = $derived(player.voices[featured]?.name ?? 'your part');
  const busy = $derived(phase !== 'idle');
  const bars = $derived(player.measures.map((m) => m.number));
  const looped = $derived(loop.on ? span(timeline, loop.first, loop.last) : null);

  /** Where a take or starting note begins: the loop, else the bar the playhead is in. */
  function stretch(): { from: number; to: number } {
    if (looped) return looped;
    const at = position > 0 && position < timeline.total - 1e-6 ? locate(timeline, position) : null;
    return { from: at ? at.segment.start : 0, to: timeline.total };
  }

  const firstNote = $derived.by(() => {
    const from = looped ? looped.from : 0;
    return timeline.notes.find((n) => n.voice === featured && n.start >= from - 1e-6) ?? null;
  });

  // The engine keeps to the loop, except during a take, which keeps to its own stretch.
  $effect(() => {
    const range = looped;
    if (!engine || take) return;
    engine.setRange(range ? { ...range, loop: true } : null);
  });

  // A take ends when its playback stops: at the end of its stretch, or by Stop or the space bar.
  $effect(() => {
    const p = playing;
    if (phase !== 'recording') return;
    if (p) seen = true;
    else if (seen) void finish();
  });

  // Tempo or order changing mid-take would misplace every note: stop and say so.
  $effect(() => {
    const b = bpm;
    const t = timeline;
    if (phase === 'recording' && take && (b !== take.bpm || t !== take.timeline)) {
      spoiled = true;
      engine?.pause();
    }
  });

  function setBar(which: 'first' | 'last', value: number) {
    const i = player.measures.findIndex((m) => m.number === value);
    if (i < 0) return;
    if (which === 'first') loop = { first: i, last: Math.max(i, loop.last), on: true };
    else loop = { first: Math.min(i, loop.first), last: i, on: true };
  }

  function hearFirst() {
    if (engine && firstNote) engine.preview(firstNote.pitch);
  }

  function record() {
    if (busy) return;
    let known = false;
    try {
      known = localStorage.getItem(TIPS_KEY) === '1';
    } catch {
      /* private mode: show the tips each time */
    }
    if (known) void begin();
    else tips.showModal();
  }

  function tipsDone(go: boolean) {
    tips.close();
    try {
      localStorage.setItem(TIPS_KEY, '1');
    } catch {
      /* not kept */
    }
    if (go) void begin();
  }

  async function begin() {
    if (!engine || busy) return;
    error = '';
    phase = 'starting';
    const { from, to } = stretch();
    try {
      recorder = await Recorder.open(engine.context());
    } catch (e) {
      error = e instanceof RecorderError ? e.message : 'Recording could not start in this browser.';
      phase = 'idle';
      return;
    }
    engine.pause();
    engine.setRange({ from, to, loop: false });
    engine.seek(from);
    wasClicking = engine.metronome;
    if (mode === 'click') engine.metronome = true;
    engine.setTrackLevel(mode === 'click' ? 0 : 1);
    taking = mode;
    seen = false;
    spoiled = false;
    recorder.start();
    engine.play(true, counting.beats, counting.beat);
    take = { from, to, t0: engine.timeOf(from), spq: 60 / bpm, voice: featured, bpm, timeline };
    phase = 'recording';
  }

  function stopTake() {
    engine?.pause();
  }

  async function finish() {
    const t = take;
    const rec = recorder;
    if (!t || !rec || !engine) return;
    phase = 'checking';
    recorder = null;
    await new Promise((r) => setTimeout(r, 500)); // a singer ends a little after the track
    const captured = await rec.stop();
    rec.close();
    engine.setTrackLevel(1);
    engine.metronome = wasClicking;
    taking = null;
    take = null; // the loop's range comes back
    if (spoiled) {
      error = 'The take stopped because the tempo or the order changed. Record it again.';
      phase = 'idle';
      return;
    }
    const expected = t.timeline.notes
      .filter((n) => n.voice === t.voice && n.start >= t.from - 1e-6 && n.start < t.to - 1e-6)
      .map((n) => {
        const start = t.t0 + (n.start - t.from) * t.spq - captured.start;
        return { index: n.index, pitch: n.pitch, start, end: start + Math.min(n.length, t.to - n.start) * t.spq };
      });
    await new Promise((r) => setTimeout(r, 40)); // let "Checking" show before the work
    const { verdicts, offset } = check(captured.samples, captured.rate, expected);
    if (result) URL.revokeObjectURL(result.url);
    result = { verdicts, offset, voice: t.voice, url: URL.createObjectURL(wav(captured)) };
    marks = new Map(verdicts.map((v) => [v.index, v.status]));
    phase = 'idle';
  }

  function clear() {
    if (result) URL.revokeObjectURL(result.url);
    result = null;
    marks = new Map();
  }

  onDestroy(() => {
    recorder?.close();
    if (result) URL.revokeObjectURL(result.url);
  });

  const tally = $derived.by(() => {
    const n = { good: 0, sharp: 0, flat: 0, missed: 0 };
    for (const v of result?.verdicts ?? []) n[v.status]++;
    return n;
  });

  // An octave off the written part is fine (a voice singing another's line): say it was allowed for.
  const octave = $derived.by(() => {
    const heard = (result?.verdicts ?? []).filter((v) => v.status !== 'missed');
    if (!heard.length) return 0;
    const up = heard.filter((v) => v.octave > 0).length;
    const down = heard.filter((v) => v.octave < 0).length;
    return up > heard.length / 2 ? 1 : down > heard.length / 2 ? -1 : 0;
  });

  const issues = $derived(
    (result?.verdicts ?? [])
      .filter((v) => v.status !== 'good')
      .map((v) => {
        const note = player.notes[v.index];
        const where = whereIs(player, note);
        const written = noteName(v.pitch);
        let text: string;
        if (v.status === 'missed') text = `${written} not heard`;
        else if (Math.abs(v.cents ?? 0) >= 75) text = `${noteName(v.pitch + (v.cents ?? 0) / 100)} sung for ${written}`;
        else text = `${written} ${Math.abs(v.cents ?? 0)} cents ${v.status}`;
        return { ...v, measure: note.measure, where: `Bar ${where.bar}, beat ${beatName(where.beat)}`, text };
      }),
  );

  const status = $derived.by(() => {
    if (phase === 'starting') return 'Waiting for the microphone…';
    if (phase === 'checking') return 'Checking your pitch…';
    const range = looped ? `bars ${bars[loop.first]}–${bars[loop.last]}` : 'from the playhead to the end';
    if (phase === 'recording') return `Recording ${voiceName}, ${range}. Stop any time.`;
    return `A count-in, then sing ${voiceName}, ${range}. The take stays in this browser.`;
  });
</script>

<section class="practice" aria-label="Practice">
  <div class="panel-head">
    <h2>Practice</h2>
    <p class="hint">Loop a few bars, then record {voiceName} and see how each note sat.</p>
  </div>
  <div class="practice-body">
    <div class="loop-row">
      <label class="switch"><input type="checkbox" bind:checked={loop.on} disabled={busy} /><span>Loop bars</span></label>
      <label class="bar-no"
        ><span class="sr-only">First bar</span><input
          type="number"
          min={bars[0]}
          max={bars.at(-1)}
          value={bars[loop.first]}
          disabled={busy}
          onchange={(e) => setBar('first', e.currentTarget.valueAsNumber)}
        /></label
      >
      <span aria-hidden="true">to</span>
      <label class="bar-no"
        ><span class="sr-only">Last bar</span><input
          type="number"
          min={bars[0]}
          max={bars.at(-1)}
          value={bars[loop.last]}
          disabled={busy}
          onchange={(e) => setBar('last', e.currentTarget.valueAsNumber)}
        /></label
      >
    </div>

    <div class="take-row">
      <span class="take-label" id="take-hear">While you sing, hear</span>
      <div class="seg" role="group" aria-labelledby="take-hear">
        {#each MODES as m}
          <button class={{ on: mode === m.id }} aria-pressed={mode === m.id} title={m.title} disabled={busy}
            onclick={() => (mode = m.id)}>{m.label}</button
          >
        {/each}
      </div>
    </div>

    <div class="take-buttons">
      <button class="btn ghost" onclick={hearFirst} disabled={!firstNote || phase === 'recording'}>
        Starting note{#if firstNote}&nbsp;<span class="note-name">{noteName(firstNote.pitch)}</span>{/if}
      </button>
      {#if phase === 'recording'}
        <button class="btn primary rec on" onclick={stopTake}>Stop</button>
      {:else}
        <button class="btn primary rec" onclick={record} disabled={busy || !engine}>Record yourself</button>
      {/if}
    </div>
    <p class="fine take-status" role="status">{status}</p>
    {#if error}<p class="error" role="alert">{error}</p>{/if}

    {#if result}
      <div class="take-result">
        <ul class="tally" aria-label="How the notes sat">
          <li style="--mark: var(--pitch-good)"><strong>{tally.good}</strong> in tune</li>
          {#if tally.sharp}<li style="--mark: var(--pitch-sharp)"><strong>{tally.sharp}</strong> sharp</li>{/if}
          {#if tally.flat}<li style="--mark: var(--pitch-flat)"><strong>{tally.flat}</strong> flat</li>{/if}
          {#if tally.missed}<li style="--mark: var(--pitch-missed)"><strong>{tally.missed}</strong> not heard</li>{/if}
        </ul>
        {#if !result.verdicts.length}
          <p class="fine">The take ended before {player.voices[result.voice]?.name ?? 'the part'} sang.</p>
        {/if}
        {#if octave}
          <p class="fine">
            You sang an octave {octave > 0 ? 'above' : 'below'} the written notes, so they were checked there.
          </p>
        {/if}
        {#if result.offset >= 0.25}
          <p class="fine">
            Your singing came {result.offset.toFixed(1)} s after the track (headphones can add this); the check
            allowed for it.
          </p>
        {/if}
        {#if issues.length}
          <ol class="issues">
            {#each issues.slice(0, 60) as issue}
              <li style="--mark: var(--pitch-{issue.status})">
                <button class="link" onclick={() => onshow(issue.measure)}>{issue.where}</button>
                <span>{issue.text}</span>
              </li>
            {/each}
          </ol>
          {#if issues.length > 60}<p class="fine">And {issues.length - 60} more, marked on the score.</p>{/if}
        {:else if result.verdicts.length}
          <p class="fine">Every note was in tune.</p>
        {/if}
        <audio controls src={result.url}></audio>
        <button class="link" onclick={clear}>Clear the marks</button>
      </div>
    {/if}
  </div>

  <dialog class="report tips" bind:this={tips} aria-labelledby="tips-title">
    <div class="panel-head"><h2 id="tips-title">Before you record</h2></div>
    <div class="panel-body">
      <ol class="tips-list">
        <li>
          <strong>Use headphones</strong> to sing with <em>Everyone</em>: through speakers the microphone hears the
          track's own notes and takes them for yours. Wired is best; Bluetooth adds a lag, which the check allows for.
        </li>
        <li>With <em>Others</em> or <em>Click</em>, speakers are fine.</li>
        <li>A quiet room, the microphone an arm's length away, and one voice at a time.</li>
        <li>The take starts with a count-in. Sing from the first beat; stop any time.</li>
        <li>Your recording is checked in this browser and never uploaded.</li>
      </ol>
      <div class="row-buttons">
        <button class="btn primary" onclick={() => tipsDone(true)}>Start recording</button>
        <button class="btn ghost" onclick={() => tipsDone(false)}>Not now</button>
      </div>
    </div>
  </dialog>
</section>
