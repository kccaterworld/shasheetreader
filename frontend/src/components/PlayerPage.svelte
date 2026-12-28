<script lang="ts">
  import { onMount } from 'svelte';
  import * as api from '../lib/api';
  import { Engine } from '../lib/audio';
  import {
    audible,
    buildTimeline,
    clock,
    countIn,
    defaultMix,
    translate,
    type Timeline,
  } from '../lib/timeline';
  import type { Channel, JobStatus, Loop, Order, PitchMark, Player, TakeMode } from '../lib/types';
  import Brand from './Brand.svelte';
  import ThemePicker from './ThemePicker.svelte';
  import ReportDialog from './ReportDialog.svelte';
  import { canReport } from '../lib/reports';
  import { type Entry, library } from '../lib/library';
  import ShareDialog from './ShareDialog.svelte';
  import Practice from './Practice.svelte';
  import ScorePanel from './ScorePanel.svelte';

  let { jobId, status, onleave }: { jobId: string; status: JobStatus; onleave: () => void } = $props();

  // The player as last read or saved; while corrections are unsaved, playback plays them.
  let saved = $state.raw<Player | null>(null);
  let retuned = $state.raw<Map<number, number | null>>(new Map());
  let unsaved = $state(0);
  let saves = $state(0);
  // svelte-ignore state_referenced_locally (a saved correction clears it: the old link keeps the old score)
  let link = $state(status.link);
  let xml = $state('');
  let error = $state('');
  let downloadError = $state('');
  // Opened in this browser while no computer was on (lib/local.ts): its files are made here,
  // sharing waits for a computer, and problem reports go through Supabase if the page has one.
  // svelte-ignore state_referenced_locally (each score gets a player of its own: App keys it by id)
  const here = api.isLocal(jobId);
  const get = (what: api.Download) => (e: MouseEvent) =>
    api.downloadClick(e, jobId, what, query, (m) => (downloadError = m));

  let order = $state<Order>('performed');
  let bpm = $state(100);
  let channels = $state<Channel[]>([]);
  let featured = $state(0);
  let playing = $state(false);
  let position = $state(0);
  let metronome = $state(false);
  let countInOn = $state(true);
  let colour = $state(true);
  let levels = $state<number[]>([]);
  let count = $state(0);
  let reportOpen = $state(false);
  let shareOpen = $state(false);
  type SavePolicy = 'publish' | 'private';
  let saveDialog = $state<HTMLDialogElement>();
  let choosingSave: ((policy: SavePolicy | null) => void) | null = null;
  // The chorus library (lib/library.ts): a score just read goes in, and saved corrections follow
  // it. When the library has this score corrected already, this reading isn't kept: it offers
  // the corrected one instead.
  let correctedCopy = $state.raw<Entry | null>(null);
  let libraryNote = $state('');
  let focus = $state<{ measure: number; n: number } | null>(null);
  let goto = $state<{ measure: number; n: number } | null>(null);
  let loop = $state<Loop>({ first: 0, last: 0, on: false });
  let marks = $state.raw<Map<number, PitchMark>>(new Map());
  let taking = $state<TakeMode | null>(null);

  let engine = $state.raw<Engine | null>(null); // reactive, so effects wait for it
  let shown: Timeline | null = null;

  const player = $derived(saved && retuned.size ? retune(saved, retuned) : saved);
  const timeline = $derived(player ? buildTimeline(player, order) : null);
  const total = $derived(timeline ? timeline.total : 0);
  const counting = $derived(player ? countIn(player) : { beats: 4, beat: 1 });
  const silent = $derived(channels.map((_, i) => i).filter((i) => !audible(channels, i)));
  const flagged = $derived(player ? player.warnings.flatMap((w) => w.measures) : []);
  const query = $derived(api.downloadQuery(order, bpm, featured, channels));
  const first = $derived(player?.measures.find((m) => !m.pickup) ?? player?.measures[0]);
  const warnCount = $derived(player ? player.warnings.filter((w) => w.severity === 'warn').length : 0);
  const beatIndex = $derived(Math.floor(position / counting.beat));

  onMount(() => {
    let alive = true;
    let frame = 0;
    let tick = 0;
    (async () => {
      try {
        const [p, text] = await Promise.all([api.player(jobId), api.musicxml(jobId)]);
        if (!alive) return;
        bpm = Math.round(p.tempo.bpm);
        featured = p.featured ?? 0;
        channels = defaultMix(p.voices.length, featured);
        engine = new Engine(p.voices.length);
        engine.onEnd = () => (playing = false);
        xml = text;
        loop = { first: 0, last: Math.max(0, p.measures.length - 1), on: false };
        saved = p;
        const title = p.title || status.filename.replace(/\.[a-z0-9]+$/i, '');
        const looking = library.lookingAt(jobId);
        if (looking !== null) {
          libraryNote = `These are corrections to “${looking}” waiting for you, not yet in the chorus library. Accept or reject them there.`;
        }
        void library.keep(jobId, status.source, status.filename, title, text, p.quality).then((r) => {
          if (!alive) return;
          if (r.kept === 'corrected') correctedCopy = r.entry;
          else if (r.kept === 'failed') libraryNote = `This score couldn't be kept in the chorus library: ${r.message}`;
        });
      } catch (e) {
        error = e instanceof api.ApiError ? e.message : 'The player could not be loaded.';
      }
    })();
    const animate = () => {
      if (engine) {
        playing = engine.playing;
        if (playing) {
          position = engine.position();
          count = engine.countNumber(counting.beat, counting.beats);
        } else count = 0;
        if (++tick % 3 === 0) levels = engine.levels();
      }
      frame = requestAnimationFrame(animate);
    };
    frame = requestAnimationFrame(animate);
    const keys = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (e.code !== 'Space' || t.closest('input, textarea, select, button, dialog, a')) return;
      e.preventDefault();
      toggle();
    };
    document.addEventListener('keydown', keys);
    return () => {
      alive = false;
      cancelAnimationFrame(frame);
      document.removeEventListener('keydown', keys);
      engine?.close();
    };
  });

  // The engine follows the order (keeping the musical spot), tempo, metronome and mixer.
  // Each effect reads its values before checking the engine, so it subscribes to them.
  $effect(() => {
    const t = timeline;
    if (!engine || !t) return;
    const at = shown ? translate(shown, t, engine.position()) : 0;
    shown = t;
    engine.setTimeline(t, at);
    if (!engine.playing) position = at;
  });
  $effect(() => {
    const tempo = bpm;
    engine?.setTempo(tempo);
  });
  $effect(() => {
    const on = metronome;
    if (engine) engine.metronome = on;
  });
  $effect(() => {
    // A take sung against the others leaves the singer's own part out.
    const own = taking === 'others' ? featured : -1;
    const levels = channels.map((c, i) => ({ gain: audible(channels, i) && i !== own ? c.volume ** 2 : 0, pan: c.pan }));
    levels.forEach((level, i) => engine?.setVoice(i, level));
  });

  function toggle() {
    if (!engine) return;
    if (engine.playing) engine.pause();
    else engine.play(countInOn && engine.position() <= 0, counting.beats, counting.beat);
    playing = engine.playing;
    position = Math.max(0, engine.position());
  }

  function seek(q: number) {
    engine?.seek(q);
    if (!engine?.playing) position = q;
  }

  let scrubbing = false;
  function scrub(e: PointerEvent) {
    const bar = e.currentTarget as HTMLElement;
    const r = bar.getBoundingClientRect();
    seek(Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)) * total);
  }

  function feature(i: number) {
    featured = i;
    const fresh = defaultMix(channels.length, i);
    channels = channels.map((c, k) => ({ ...fresh[k], mute: c.mute, solo: c.solo }));
  }

  function retune(p: Player, pitches: Map<number, number | null>): Player {
    const notes = p.notes.map((n, i) => {
      const pitch = pitches.get(i);
      if (pitch === undefined) return n;
      return pitch === null ? { ...n, sound: 0 } : { ...n, pitch };
    });
    return { ...p, notes };
  }

  function edited(pitches: Map<number, number | null>, preview: number | null, count: number) {
    retuned = pitches;
    unsaved = count;
    if (preview !== null && engine && !engine.playing) engine.preview(preview, 0.6);
  }

  function chooseSavePolicy(): Promise<SavePolicy | null> {
    return new Promise((resolve) => {
      choosingSave = resolve;
      requestAnimationFrame(() => saveDialog?.showModal());
    });
  }

  function finishSaveChoice(policy: SavePolicy | null) {
    const resolve = choosingSave;
    choosingSave = null;
    if (saveDialog?.open) saveDialog.close();
    resolve?.(policy);
  }

  async function saveScore(text: string): Promise<Player> {
    const held = library.heldBy(jobId);
    let policy: SavePolicy | null = null;
    if (held) {
      policy = await chooseSavePolicy();
      if (!policy) throw new Error('Save cancelled.');
    }
    // A score with no library entry is private by definition; the user can still share it.
    policy ??= 'private';

    const p = await api.saveScore(jobId, text);
    const before = saved;
    saved = p;
    retuned = new Map();
    unsaved = 0;
    link = null; // a new link carries the corrected score
    saves++;
    if (held && policy === 'publish') {
      void library.saved(jobId, text, true).then((r) => {
        libraryNote =
          r.saved === 'failed'
            ? `Your corrections are saved here, but not in the chorus library: ${r.message}`
            : r.saved === 'pending'
              ? "Your corrections are saved here, and sent to the chorus library's owner. Everyone gets them once the owner accepts them."
              : '';
      });
    } else if (policy === 'private') {
      if (status.sharing && !here) {
        try {
          const made = await api.share(jobId);
          link = made.id;
          shareOpen = true;
          libraryNote = 'This private edit has a share link. The library was not changed.';
        } catch (e) {
          libraryNote = e instanceof api.ApiError ? e.message : 'The private edit was saved, but its link could not be made.';
        }
      } else {
        libraryNote = 'This edit is private to this session. A persistent link needs a server.';
      }
    }
    marks = new Map(); // they were for the notes as they were
    const last = Math.max(0, p.measures.length - 1);
    loop = { ...loop, first: Math.min(loop.first, last), last: Math.min(loop.last, last) };
    if (!before || p.voices.length !== before.voices.length) {
      // Other voices: a mixer and an engine of their own.
      engine?.close();
      playing = false;
      featured = Math.min(featured, p.voices.length - 1);
      channels = defaultMix(p.voices.length, featured);
      shown = null;
      const fresh = new Engine(p.voices.length);
      fresh.onEnd = () => (playing = false);
      engine = fresh;
    }
    return p;
  }

  function leave() {
    if (unsaved && !confirm('Leave this score without saving your corrections?')) return;
    onleave();
  }

  async function openCorrected() {
    if (!correctedCopy || (unsaved && !confirm('Leave this score without saving your corrections?'))) return;
    try {
      const opened = await api.openFromLibrary(correctedCopy.id);
      void api.deleteJob(jobId).catch(() => {});
      location.hash = `#/score/${opened.id}`;
    } catch (e) {
      libraryNote = e instanceof Error ? e.message : String(e);
    }
  }

  const voiceColour = (i: number) => `var(--v${(i % 8) + 1})`;
  const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;
</script>

{#if error}
  <div class="page">
    <header class="topbar"><Brand /><ThemePicker /></header>
    <div class="stage-wrap">
      <div class="panel">
        <div class="panel-body">
          <p class="error" role="alert">{error}</p>
          <div class="row-buttons"><button class="btn primary" onclick={onleave}>Upload a score</button></div>
        </div>
      </div>
    </div>
  </div>
{:else if !player || !timeline}
  <div class="loading" style="min-height:100vh">
    <span class="bar indeterminate" style="width:220px"><i></i></span>Opening the player…
  </div>
{:else}
  <div class={['app', { playing: playing }]}>
    <header class="topbar">
      <Brand />
      <div class="piece">
        <p class="eyebrow">{status.source === 'shared' ? 'Shared rehearsal tracks' : 'Rehearsal tracks'}</p>
        <h1>{player.title || player.filename}</h1>
        {#if player.composer}<p class="byline">{player.composer}</p>{/if}
      </div>
      <ul class="meta" aria-label="Score facts">
        <li>{plural(player.voices.length, 'voice')}</li>
        <li>{plural(player.measures.length, 'measure')}</li>
        {#if first}<li>{first.beats}/{first.beat_type}</li>{/if}
        {#if player.pages}<li>{plural(player.pages, 'page')}</li>{/if}
      </ul>
      <div class="actions">
        <ThemePicker />
        {#if status.sharing}<button class="btn ghost" onclick={() => (shareOpen = true)}>Share</button>{/if}
        {#if !here || canReport}<button class="btn ghost" onclick={() => (reportOpen = true)}>Report a problem</button
          >{/if}
        <button class="btn ghost" onclick={leave}>New score</button>
        <a class="btn primary" href={api.zipUrl(jobId, query)} download={player.downloads.zip} onclick={get({ kind: 'zip' })}
          >Download all</a
        >
      </div>
    </header>

    <ScorePanel
      player={saved!}
      {xml}
      {timeline}
      {position}
      {playing}
      {silent}
      {flagged}
      {focus}
      {count}
      {marks}
      {goto}
      loopBars={loop.on ? loop : null}
      bind:order
      bind:colour
      onseek={seek}
      onedit={edited}
      onsave={saveScore}
    />

    <aside class="mixer" aria-label="Voices">
      <div class="panel-head">
        <h2>Voices</h2>
        <p class="hint">The featured voice leads the practice mix.</p>
      </div>
      <div
        class="voices"
        style="--cols: {Math.min(4, player.voices.length)}; --fader: {player.voices.length > 4 ? 140 : 190}px"
      >
        {#each player.voices as voice, i (voice.id)}
          <div class={['voice', { featured: featured === i, silent: silent.includes(i) }]}
           
           
           
            style="--vc: {voiceColour(i)}; --lvl: {levels[i] ?? 0}"
          >
            <div class="voice-id">
              <span class="swatch"></span>
              <div class="voice-name">
                <strong title={voice.name}>{voice.name}</strong><small>{voice.notes} notes</small>
              </div>
              <div class="meter" aria-hidden="true"><i></i></div>
            </div>
            <div class="voice-buttons">
              <button class={['tog mute', { on: channels[i].mute }]} aria-pressed={channels[i].mute} title="Mute {voice.name}"
                onclick={() => (channels[i].mute = !channels[i].mute)}>M</button
              >
              <button class={['tog solo', { on: channels[i].solo }]} aria-pressed={channels[i].solo} title="Solo {voice.name}"
                onclick={() => (channels[i].solo = !channels[i].solo)}>S</button
              >
              <label class="feature" title="Feature {voice.name} in the practice mix">
                <input type="radio" name="feature" checked={featured === i} onchange={() => feature(i)} /><span
                  >Feature</span
                >
              </label>
            </div>
            <label class="ctl vol"
              ><span>Volume</span><input type="range" min="0" max="1.25" step="0.01" bind:value={channels[i].volume} /></label
            >
            <label class="ctl pan"
              ><span>Pan</span><input type="range" min="-1" max="1" step="0.05" bind:value={channels[i].pan} /></label
            >
          </div>
        {/each}
      </div>
    </aside>

    <div class="side">
      <Practice
        {player}
        {timeline}
        {engine}
        {featured}
        {bpm}
        {counting}
        {playing}
        {position}
        bind:loop
        bind:marks
        bind:taking
        onshow={(measure) => (goto = { measure, n: (goto?.n ?? 0) + 1 })}
      />
      <section class="warnings" aria-label="Warnings">
        <div class="panel-head">
          <h2>Worth a listen</h2>
          {#if warnCount}<span class="badge">{warnCount}</span>{/if}
        </div>
        {#if status.report?.notice}<p class="notice notice-banner" role="note">{status.report.notice}</p>{/if}
        {#if correctedCopy}
          <p class="notice notice-banner" role="note">
            The chorus library has this score with corrections, saved
            {new Date(correctedCopy.updated_at).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })}, so
            this reading isn't kept there.
            <button class="link" onclick={openCorrected}>Open the corrected one</button>
          </p>
        {/if}
        {#if libraryNote}<p class="notice notice-banner" role="note">{libraryNote}</p>{/if}
        {#if here}
          <p class="notice notice-banner" role="note">
            Opened here in your browser, as the score reader is off. {canReport ? 'Sharing works' : 'Sharing and problem reports work'}
            again once it's on.
          </p>
        {/if}
        {#if player.warnings.length}
          <ul>
            {#each player.warnings as w}
              <li class={['warn', { info: w.severity === 'info' }]}>
                <span class="tag">{w.tag}</span>
                <p>{w.message}</p>
                {#if w.measures.length}
                  <button
                    class="link"
                    onclick={() => (focus = { measure: w.measures[0], n: (focus?.n ?? 0) + 1 })}>Show in score</button
                  >
                {/if}
              </li>
            {/each}
          </ul>
        {:else}
          <p class="empty">Nothing looked wrong while reading this score.</p>
        {/if}
        <p class="honesty">Recognition is automatic and can be wrong. Listen through once before you rehearse.</p>
      </section>

      <section class="downloads" aria-label="Downloads">
        <div class="panel-head"><h2>Downloads</h2></div>
        <a class="dl-all" href={api.zipUrl(jobId, query)} download={player.downloads.zip} onclick={get({ kind: 'zip' })}>
          <span>Everything</span><small>{player.downloads.files} MIDI files · zip</small>
        </a>
        <ul class="dl-list">
          {#each player.voices as voice, i (voice.id)}
            <li style="--vc: {voiceColour(i)}">
              <span class="swatch"></span><span class="dl-name">{voice.name}</span>
              <a class="dl" href={api.midiUrl(jobId, i, 'isolated', query)} download={voice.files.isolated}
                onclick={get({ kind: 'midi', voice: i, part: 'isolated' })}>Alone</a
              >
              <a class="dl" href={api.midiUrl(jobId, i, 'predominant', query)} download={voice.files.predominant}
                onclick={get({ kind: 'midi', voice: i, part: 'predominant' })}>Practice mix</a
              >
            </li>
          {/each}
        </ul>
        {#if unsaved}
          <p class="notice" role="note">Downloads and links hold the score as last saved. Save your corrections to include them.</p>
        {/if}
        {#if downloadError}<p class="error" role="alert">{downloadError}</p>{/if}
        <p class="fine">
          Files follow the player: {order === 'performed' ? 'repeats played out' : 'as written'}, {bpm} BPM, and
          practice mixes use the mixer. The score itself:
          <a href={api.scoreUrl(jobId)} download={`${(player.title || player.filename).replace(/\.[a-z0-9]+$/i, '')}.musicxml`}
            onclick={get({ kind: 'score' })}>MusicXML</a
          >.
        </p>
      </section>
    </div>

    <footer class="transport" aria-label="Playback">
      <button class="play" onclick={toggle} aria-label={playing ? 'Pause' : 'Play'}>
        <svg class="i-play" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13l11-6.5z" /></svg>
        <svg class="i-pause" viewBox="0 0 24 24" aria-hidden="true"><path d="M7 5h3.5v14H7zM13.5 5H17v14h-3.5z" /></svg>
      </button>
      <div class="timeline">
        <span class="now">{clock((Math.max(0, position) * 60) / bpm)}</span>
        <div
          class="scrub"
          role="slider"
          tabindex="0"
          aria-label="Position"
          aria-valuemin={0}
          aria-valuemax={Math.round(total)}
          aria-valuenow={Math.round(Math.max(0, position))}
          onpointerdown={(e) => {
            scrubbing = true;
            (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
            scrub(e);
          }}
          onpointermove={(e) => scrubbing && scrub(e)}
          onpointerup={() => (scrubbing = false)}
          onkeydown={(e) => {
            if (e.key === 'ArrowRight') seek(Math.min(total, position + counting.beat * counting.beats));
            if (e.key === 'ArrowLeft') seek(Math.max(0, position - counting.beat * counting.beats));
          }}
        >
          <div class="fill" style="width: {total ? (100 * Math.max(0, position)) / total : 0}%"></div>
        </div>
        <span class="total">{clock((total * 60) / bpm)}</span>
      </div>
      <div class="tempo">
        <label for="tempo">Tempo <output>{bpm}</output> <span>BPM</span></label>
        <input id="tempo" type="range" min="30" max="240" bind:value={bpm} disabled={taking !== null} />
      </div>
      <div class="toggles">
        <label class="switch"><input type="checkbox" bind:checked={metronome} /><span>Click</span></label>
        <label class="switch"><input type="checkbox" bind:checked={countInOn} /><span>Count-in</span></label>
        {#key metronome || count ? beatIndex : -1}
          <span class={['beat', { hit: playing && (metronome || count > 0) }]} aria-hidden="true"></span>
        {/key}
      </div>
    </footer>
  </div>

  {#if status.sharing}
    {#key saves}
      <ShareDialog {jobId} {link} title={player.title || player.filename} bind:open={shareOpen} />
    {/key}
  {/if}
  <dialog class="save-choice" bind:this={saveDialog} onclose={() => choosingSave && finishSaveChoice(null)}>
    <div class="save-choice-body">
      <h2>Save this correction</h2>
      <p>Choose whether this edit should replace the chorus library after approval, or stay private.</p>
      <div class="save-choice-buttons">
        <button class="btn primary" type="button" onclick={() => finishSaveChoice('publish')}>Publish for approval</button>
        <button class="btn ghost" type="button" onclick={() => finishSaveChoice('private')}>Keep private</button>
        <button class="link" type="button" onclick={() => finishSaveChoice(null)}>Cancel</button>
      </div>
    </div>
  </dialog>
  <ReportDialog
    {jobId}
    bind:open={reportOpen}
    voices={player.voices.map((v) => v.name)}
    measures={Math.max(...player.measures.map((m) => m.number))}
  />
{/if}

<style>
  .save-choice {
    width: min(440px, calc(100vw - 32px));
    padding: 0;
    border: 1px solid var(--line);
    border-radius: var(--radius, 14px);
    background: var(--surface);
    color: var(--text);
    box-shadow: 0 20px 60px color-mix(in srgb, var(--text) 28%, transparent);
  }
  .save-choice::backdrop {
    background: color-mix(in srgb, var(--text) 45%, transparent);
  }
  .save-choice-body {
    display: grid;
    gap: 14px;
    padding: 24px;
  }
  .save-choice-body h2,
  .save-choice-body p {
    margin: 0;
  }
  .save-choice-body p {
    color: var(--muted);
  }
  .save-choice-buttons {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }
</style>
