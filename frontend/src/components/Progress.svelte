<script lang="ts">
  import type { JobStatus, Stage } from '../lib/types';

  let {
    status,
    oncancel,
    onagain,
    onreport,
  }: { status: JobStatus; oncancel: () => void; onagain: () => void; onreport: () => void } = $props();

  const STAGES: { key: Stage; name: string; hint: string }[] = [
    { key: 'rendering', name: 'Opening the PDF', hint: 'pages and layout' },
    { key: 'recognizing', name: 'Reading the music', hint: 'notes, rhythms, lyrics' },
    { key: 'analyzing', name: 'Finding the voices', hint: 'singers, piano, divisi' },
    { key: 'exporting', name: 'Making the tracks', hint: 'MIDI and the player' },
  ];

  const current = $derived(status.state === 'queued' ? -1 : STAGES.findIndex((s) => s.key === status.stage));
  const total = $derived(status.pages.total ?? 0);
  const pagesLeft = $derived(Math.max(0, total - status.pages.done));
</script>

<div class="panel">
  <div class="panel-head">
    <h2>{status.state === 'failed' ? 'Could not read' : status.state === 'queued' ? 'In line' : 'Reading'}</h2>
    <span class="hint" style="margin-left:auto">{status.filename}</span>
  </div>
  <div class="panel-body">
    {#if status.state === 'failed'}
      <p class="error" role="alert">{status.error}</p>
      {#if status.report?.notice}<p class="notice" role="note">{status.report.notice}</p>{/if}
      <div class="row-buttons">
        <button class="btn primary" onclick={onagain}>Try another PDF</button>
        <button class="btn ghost" onclick={onreport}>Tell us what you expected</button>
      </div>
    {:else}
      {#if status.state === 'queued'}
        <p class="queue" role="status">
          {status.position <= 1 ? "You're next in line." : `${status.position - 1} scores ahead of yours.`}
          One score is read at a time.
        </p>
      {/if}
      <ol class="steps" aria-label="Progress">
        {#each STAGES as stage, i}
          <li class={['step', { done: i < current, now: i === current, todo: i > current }]}>
            <span class="led" aria-hidden="true"></span>
            <strong>{stage.name}</strong>
            <small>{i < current ? 'done' : i === current ? 'now' : stage.hint}</small>
            {#if i === current && stage.key === 'recognizing' && total}
              <div class="detail">
                <span class="bar"><i style="width: {(100 * status.pages.done) / total}%"></i></span>
                <small>
                  Page {Math.min(total, status.pages.done + 1)} of {total}
                  {#if pagesLeft > 1}· about {Math.max(1, Math.round((pagesLeft * 20) / 60))} min left{/if}
                </small>
              </div>
            {/if}
          </li>
        {/each}
      </ol>
      <div class="row-buttons">
        <button class="btn ghost" onclick={oncancel}>Cancel</button>
      </div>
    {/if}
  </div>
</div>
