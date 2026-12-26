<script lang="ts">
  import type { JobStatus, Stage } from '../lib/types';

  let {
    status,
    oncancel,
    onagain,
    onreport,
  }: { status: JobStatus; oncancel: () => void; onagain: () => void; onreport: () => void } = $props();

  const PDF_STAGES: { key: Stage; name: string; hint: string }[] = [
    { key: 'rendering', name: 'Opening the PDF', hint: 'pages and layout' },
    { key: 'recognizing', name: 'Reading the music', hint: 'notes, rhythms, lyrics' },
    { key: 'analyzing', name: 'Finding the voices', hint: 'singers, piano, divisi' },
    { key: 'exporting', name: 'Making the tracks', hint: 'MIDI and the player' },
  ];
  const VIDEO_STAGES = [
    { key: 'finding_pages' as Stage, name: 'Finding the pages', hint: 'each page the video shows' },
    { ...PDF_STAGES[0], name: 'Opening the pages' },
    ...PDF_STAGES.slice(1),
  ];
  // MusicXML (and MIDI, written out as MusicXML, and a shared link's score) needs no reading:
  // the notes go straight to the voices.
  const XML_STAGES = PDF_STAGES.slice(2);
  const STAGES = $derived(
    status.source === 'musicxml' || status.source === 'midi' || status.source === 'shared'
      ? XML_STAGES
      : status.source === 'video' || status.video
        ? VIDEO_STAGES
        : PDF_STAGES,
  );

  const current = $derived(status.state === 'queued' ? -1 : STAGES.findIndex((s) => s.key === status.stage));
  const watched = $derived(status.video?.total ? status.video.watched / status.video.total : 0);
  const sharp = $derived(status.video?.sharpened ?? null); // pages enlarged, once all are found

  function clock(seconds: number): string {
    const whole = Math.floor(seconds);
    return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`;
  }
  const total = $derived(status.pages.total ?? 0);
  const pagesLeft = $derived(Math.max(0, total - status.pages.done));

  // Seconds a page takes: this score's own pace once a page is read, else a first guess from
  // the choir's PDFs read one at a time (about 18-47 s a page; scans are the slower).
  const FIRST_GUESS_SECONDS = 30;
  const perPage = $derived(status.seconds_per_page ?? FIRST_GUESS_SECONDS);
  const LONG_SECONDS = 600; // past this, say that leaving the page stops the reading

  function about(pages: number): string {
    const minutes = Math.max(1, Math.round((pages * perPage) / 60));
    if (minutes < 90) return `about ${minutes} min`;
    const rest = minutes % 60;
    return `about ${Math.floor(minutes / 60)} h${rest ? ` ${rest} min` : ''}`;
  }

  // A step's small print: how it went, or what it does; how long reading will take, up front.
  function note(i: number, stage: (typeof PDF_STAGES)[number]): string {
    if (i < current) return 'done';
    if (i === current) return 'now';
    if (stage.key === 'recognizing' && total) return `${about(total)} for ${total} ${total === 1 ? 'page' : 'pages'}`;
    return stage.hint;
  }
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
        <button class="btn primary" onclick={onagain}>Try another score</button>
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
            <small>{note(i, stage)}</small>
            {#if i === current && stage.key === 'finding_pages' && sharp}
              <div class="detail">
                <span class="bar"><i style="width: {(100 * sharp.done) / sharp.total}%"></i></span>
                <small>Sharpening page {sharp.done + 1} of {sharp.total}</small>
              </div>
            {:else if i === current && stage.key === 'finding_pages' && status.video?.total}
              <div class="detail">
                <span class="bar"><i style="width: {100 * watched}%"></i></span>
                <small>{clock(status.video.watched)} of {clock(status.video.total)} watched</small>
              </div>
            {/if}
            {#if i === current && stage.key === 'recognizing' && total}
              <div class="detail">
                <span class="bar"><i style="width: {(100 * status.pages.done) / total}%"></i></span>
                <small>
                  Page {Math.min(total, status.pages.done + 1)} of {total}
                  {#if pagesLeft > 1}· {about(pagesLeft)} left{/if}
                </small>
              </div>
            {/if}
          </li>
        {/each}
      </ol>
      {#if pagesLeft * perPage > LONG_SECONDS}
        <p class="hint" role="note">Keep this page open while the music is read: leaving it stops the reading.</p>
      {/if}
      <div class="row-buttons">
        <button class="btn ghost" onclick={oncancel}>Cancel</button>
      </div>
    {/if}
  </div>
</div>
