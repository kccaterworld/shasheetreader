<script lang="ts">
  import { ApiError, upload } from '../lib/api';
  import type { JobStatus } from '../lib/types';

  let { onstarted, message = '' }: { onstarted: (status: JobStatus) => void; message?: string } = $props();

  // The video files the server reads (src/shasheetreader/video/frames.py VIDEO_SUFFIXES).
  const VIDEO = /\.(mp4|m4v|mov|webm|mkv|avi)$/i;

  let over = $state(false);
  let sending = $state(false);
  let sent = $state(0);
  let error = $state('');

  async function send(file: File | undefined) {
    if (!file || sending) return;
    error = '';
    const pdf = /\.pdf$/i.test(file.name) || file.type === 'application/pdf';
    if (!pdf && !VIDEO.test(file.name)) {
      error = 'Please choose a PDF, or a video of the score.';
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
        A PDF of printed choral music, or a video of one, becomes a practice track for each part — soprano,
        alto, tenor, bass, divisi — with the score to follow along and MIDI files to take home.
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
        <strong>Drop a PDF or a score video here</strong>
        <small>or click to choose a file</small>
      {/if}
      <input
        type="file"
        accept="application/pdf,.pdf,video/*,.mp4,.m4v,.mov,.webm,.mkv,.avi"
        disabled={sending}
        onchange={(e) => send((e.currentTarget as HTMLInputElement).files?.[0])}
      />
    </label>

    {#if error}<p class="error" role="alert">{error}</p>{/if}

    <ul class="facts">
      <li>Typeset PDFs (Sibelius, MuseScore, Dorico, publishers) read best. Scanning? Use 400 DPI or more.</li>
      <li>
        A video that shows the score page by page works too, like a publisher's preview. The music in a video is small,
        so expect more mistakes than from a PDF; the highest resolution you can get reads best.
      </li>
      <li>Piano accompaniment is left out automatically; voices sharing a staff are separated.</li>
      <li>Reading takes about 20 seconds a page, one score at a time.</li>
      <li>
        Your file is deleted when you leave. If reading goes wrong, it may be sent to the developer in an error report —
        you'll be told when that happens.
      </li>
    </ul>
  </div>
</div>
