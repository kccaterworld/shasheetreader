<script lang="ts">
  import { ApiError, upload } from '../lib/api';
  import type { JobStatus } from '../lib/types';

  let { onstarted, message = '' }: { onstarted: (status: JobStatus) => void; message?: string } = $props();

  let over = $state(false);
  let sending = $state(false);
  let sent = $state(0);
  let error = $state('');

  async function send(file: File | undefined) {
    if (!file || sending) return;
    error = '';
    if (!/\.pdf$/i.test(file.name) && file.type !== 'application/pdf') {
      error = 'Please choose a PDF file.';
      return;
    }
    sending = true;
    sent = 0;
    try {
      onstarted(await upload(file, (f) => (sent = f)));
    } catch (e) {
      error = e instanceof ApiError ? e.message : 'The upload failed. Please try again.';
    } finally {
      sending = false;
    }
  }

  function drop(e: DragEvent) {
    e.preventDefault();
    over = false;
    void send(e.dataTransfer?.files[0]);
  }
</script>

<div class="panel">
  <div class="panel-head"><h2>New score</h2></div>
  <div class="panel-body">
    <div class="lede">
      <h1>Upload a choir score.<br /><span>Hear every voice.</span></h1>
      <p>
        A PDF of printed choral music becomes a practice track for each part — soprano, alto, tenor, bass,
        divisi — with the score to follow along and MIDI files to take home.
      </p>
    </div>

    {#if message}<p class="error" role="status">{message}</p>{/if}

    <label class={['drop', { over: over, busy: sending }]}
     
     
     
      ondragover={(e) => {
        e.preventDefault();
        over = true;
      }}
      ondragleave={() => (over = false)}
      ondrop={drop}
    >
      <span class="lines" aria-hidden="true">
        <i style="--vc: var(--v1)"></i><i style="--vc: var(--v2)"></i><i style="--vc: var(--v3)"></i><i
          style="--vc: var(--v4)"
        ></i>
      </span>
      {#if sending}
        <strong>Uploading…</strong>
        <span class="bar" style="width: min(320px, 80%)"><i style="width: {Math.round(sent * 100)}%"></i></span>
      {:else}
        <strong>Drop a PDF here</strong>
        <small>or click to choose a file</small>
      {/if}
      <input
        type="file"
        accept="application/pdf,.pdf"
        disabled={sending}
        onchange={(e) => send((e.currentTarget as HTMLInputElement).files?.[0])}
      />
    </label>

    {#if error}<p class="error" role="alert">{error}</p>{/if}

    <ul class="facts">
      <li>Typeset PDFs (Sibelius, MuseScore, Dorico, publishers) read best. Scanning? Use 400 DPI or more.</li>
      <li>Piano accompaniment is left out automatically; voices sharing a staff are separated.</li>
      <li>Reading takes about 20 seconds a page, one score at a time.</li>
      <li>
        Your PDF is deleted when you leave. If reading goes wrong, it may be sent to the developer in an error report —
        you'll be told when that happens.
      </li>
    </ul>
  </div>
</div>
