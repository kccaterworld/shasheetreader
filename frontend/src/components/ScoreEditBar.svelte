<script lang="ts">
  import { keyName, NOTE_TYPES, STEPS, type EditAction, type NoteInfo, type NoteType } from '../lib/edit';

  // The score editor's tools: what is selected, the changes to make to it, and saving. The
  // editing itself happens in ScorePanel; this only shows and asks.
  let {
    info,
    bar,
    parts,
    count,
    canUndo,
    canRedo,
    saving,
    redrawing,
    message,
    add = $bindable(false),
    act,
    undo,
    redo,
    save,
    discard,
  }: {
    info: NoteInfo | null;
    bar: { index: number; label: string; fifths: number; beats: number; beatType: number } | null;
    parts: { id: string; name: string }[];
    count: number;
    canUndo: boolean;
    canRedo: boolean;
    saving: boolean;
    redrawing: boolean;
    message: string;
    add?: boolean;
    act: (action: EditAction) => boolean; // false: the change was refused
    undo: () => void;
    redo: () => void;
    save: () => void;
    discard: () => void;
  } = $props();

  const LENGTHS: Record<NoteType, { label: string; key: string }> = {
    whole: { label: 'Whole', key: '7' },
    half: { label: 'Half', key: '6' },
    quarter: { label: 'Quarter', key: '5' },
    eighth: { label: '8th', key: '4' },
    '16th': { label: '16th', key: '3' },
  };
  const KEYS = Array.from({ length: 15 }, (_, i) => i - 7);
  const BEAT_TYPES = [1, 2, 4, 8, 16, 32];

  const note = $derived(info && !info.rest ? info : null);
  const length = $derived(
    info ? `${info.dots ? 'dotted ' : ''}${LENGTHS[info.type as NoteType]?.label.toLowerCase() ?? info.type}` : '',
  );

  /** A length in quarter notes, as a singer would say it. */
  function amount(q: number): string {
    const names: [number, string][] = [
      [4, 'a whole note'],
      [3, 'a dotted half'],
      [2, 'a half note'],
      [1.5, 'a dotted quarter'],
      [1, 'a quarter note'],
      [0.75, 'a dotted eighth'],
      [0.5, 'an eighth note'],
      [0.25, 'a 16th note'],
    ];
    const hit = names.find(([v]) => Math.abs(v - q) < 1e-3);
    return hit ? hit[1] : `${+q.toFixed(2)} quarter notes`;
  }

  /** A field's change: if the editor refuses it, the field shows what is still there. */
  function change(field: HTMLInputElement | HTMLSelectElement, action: EditAction, was: string | number) {
    if (!act(action)) field.value = String(was);
  }

  const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;
</script>

<div class="editbar" role="toolbar" aria-label="Correct the score">
  <div class="edit-row">
    <p class="edit-what" aria-live="polite">
      {#if info}
        <strong>{info.partName || 'This part'}</strong> · bar {info.bar} ·
        {#if info.rest}{info.type ? `${length} rest` : 'whole-bar rest'}{:else}{info.name}
          {length}{info.grace ? ' grace note' : ''}{info.chord ? ' · in a chord' : ''}{/if}
      {:else if bar}
        <strong>Bar {bar.label}</strong> · change its key or time, or click a note in it
      {:else}
        Click a note to correct it, or a bar to change its key or time.
      {/if}
      {#if redrawing}<span class="edit-busy">Redrawing…</span>{/if}
    </p>
    <div class="edit-save">
      <div class="seg" role="group" aria-label="History">
        <button disabled={!canUndo || saving} title="Undo (Ctrl+Z)" onclick={undo}>Undo</button>
        <button disabled={!canRedo || saving} title="Redo (Ctrl+Shift+Z)" onclick={redo}>Redo</button>
      </div>
      <span class="edit-count">{count ? `${plural(count, 'change')} not saved` : 'No changes yet'}</span>
      <button class="btn ghost" disabled={!count || saving} onclick={discard}>Discard</button>
      <button class="btn primary" disabled={!count || saving} onclick={save}>{saving ? 'Saving…' : 'Save changes'}</button>
    </div>
  </div>
  {#if info && info.fill !== 0}
    <p class="edit-fill" role="note">
      The notes on this line of bar {info.bar} add up to {amount(Math.abs(info.fill))}
      {info.fill > 0 ? 'more than' : 'less than'} the time signature allows.
    </p>
  {/if}
  {#if message}<p class="edit-msg" role="status">{message}</p>{/if}

  <div class="edit-row">
    <div class="seg" role="group" aria-label="Pitch">
      <button disabled={!note} title="Up a step (↑; Ctrl+↑ an octave)" aria-label="Up a step" onclick={() => act({ kind: 'step', by: 1 })}
        >▲</button
      >
      <button disabled={!note} title="Down a step (↓; Ctrl+↓ an octave)" aria-label="Down a step"
        onclick={() => act({ kind: 'step', by: -1 })}>▼</button
      >
      <button disabled={!note} class={["acc", { on: note?.accidental === 'sharp' }]} title="Sharp (+)" aria-label="Sharp"
        onclick={() => act({ kind: 'accidental', sign: 'sharp' })}>♯</button
      >
      <button disabled={!note} class={["acc", { on: note?.accidental === 'flat' }]} title="Flat (-)" aria-label="Flat"
        onclick={() => act({ kind: 'accidental', sign: 'flat' })}>♭</button
      >
      <button disabled={!note} class={["acc", { on: note?.accidental === 'natural' }]} title="Natural (=)" aria-label="Natural"
        onclick={() => act({ kind: 'accidental', sign: 'natural' })}>♮</button
      >
    </div>
    <div class="seg" role="group" aria-label="Note name">
      {#each STEPS as step}
        <button disabled={!info || info.grace}
          title={info?.rest ? `Make this rest a ${step} (${step.toLowerCase()})` : add ? `Add a ${step} to the chord` : `Make it a ${step} (${step.toLowerCase()}; Shift adds it to the chord)`}
          onclick={() => act({ kind: 'letter', step, add })}>{step}</button
        >
      {/each}
    </div>
    <label class="switch" title="Letters add a note to the chord instead of changing this one"
      ><input type="checkbox" bind:checked={add} /><span>Add to chord</span></label
    >
    <div class="seg" role="group" aria-label="Length">
      {#each NOTE_TYPES as type}
        <button disabled={!info || info.grace} class={{ on: info?.type === type }} title="{LENGTHS[type].label} ({LENGTHS[type].key})"
          onclick={() => act({ kind: 'length', type, dots: 0 })}>{LENGTHS[type].label}</button
        >
      {/each}
      <button disabled={!info || info.grace || !(info.type in LENGTHS)} class={{ on: !!info?.dots }} title="Dotted (.)"
        onclick={() => info && act({ kind: 'length', type: info.type as NoteType, dots: info.dots ? 0 : 1 })}>Dot</button
      >
    </div>
    <button class="btn ghost" disabled={!note} title="Delete the note (Delete)" onclick={() => act({ kind: 'delete' })}
      >Delete note</button
    >
  </div>

  <div class="edit-row">
    <label class="edit-field"
      >Key from bar {bar?.label ?? '…'}
      <select disabled={!bar} value={bar?.fifths ?? 0}
        onchange={(e) => change(e.currentTarget, { kind: 'key', fifths: Number(e.currentTarget.value) }, bar?.fifths ?? 0)}
      >
        {#each KEYS as fifths}<option value={fifths}>{keyName(fifths)}</option>{/each}
      </select>
    </label>
    <span class="edit-field">
      <label for="edit-beats">Time</label>
      <input id="edit-beats" type="number" min="1" max="32" disabled={!bar} value={bar?.beats ?? 4} aria-label="Beats in a bar"
        onchange={(e) =>
          bar && change(e.currentTarget, { kind: 'time', beats: Number(e.currentTarget.value), beatType: bar.beatType }, bar.beats)}
      />
      <span aria-hidden="true">/</span>
      <select disabled={!bar} value={bar?.beatType ?? 4} aria-label="Beat"
        onchange={(e) =>
          bar && change(e.currentTarget, { kind: 'time', beats: bar.beats, beatType: Number(e.currentTarget.value) }, bar.beatType)}
      >
        {#each BEAT_TYPES as t}<option value={t}>{t}</option>{/each}
      </select>
    </span>
    <details class="edit-more">
      <summary>Part names</summary>
      <div class="edit-parts">
        {#each parts as part (part.id)}
          <input type="text" value={part.name} maxlength="60" aria-label="Name of part {part.id}"
            onchange={(e) => change(e.currentTarget, { kind: 'rename', part: part.id, name: e.currentTarget.value }, part.name)}
          />
        {/each}
      </div>
      <p class="hint">
        The names decide who sings: "Soprano", "Alto", "Tenor", "Bass", or two in one part, like "Tenor Bass".
      </p>
    </details>
    <details class="edit-more">
      <summary>Keyboard shortcuts</summary>
      <p class="hint">
        ↑ ↓ a step, Ctrl+↑ ↓ an octave · ← → the next note · A–G the note's letter, Shift+A–G adds it to the
        chord · + − = sharp, flat, natural · 7 6 5 4 3 whole to 16th, . dotted · Delete · Ctrl+Z undo · Esc
        lets go
      </p>
    </details>
  </div>
</div>
