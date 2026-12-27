<script lang="ts">
  import { ApiError, upload } from '../lib/api';
  import { warm } from '../lib/local';
  import { canReport } from '../lib/reports';
  import SwitchOn from './SwitchOn.svelte';
  import type { JobStatus, Source } from '../lib/types';

  type Kind = Exclude<Source, 'shared'>; // what can be uploaded

  // `offline`: no computer that reads scores is on. MusicXML and MIDI files then open here in
  // the browser (lib/local.ts); scans wait for a computer, which `onretry` looks for again.
  // `kept`: the score read from a file goes into the chorus library (lib/library.ts).
  let {
    onstarted,
    message = '',
    offline = false,
    onretry,
    kept = false,
  }: {
    onstarted: (status: JobStatus) => void;
    message?: string;
    offline?: boolean;
    onretry?: () => Promise<boolean>;
    kept?: boolean;
  } = $props();

  // What the user brings. A file of another kind dropped here is still read, as what it is.
  // The suffixes match the server's (web/app.py MUSICXML_SUFFIXES and MIDI_SUFFIXES, video/frames.py
  // VIDEO_SUFFIXES). Scans first, then files that already hold the notes.
  const KINDS: { id: Kind; name: string; what: string; drop: string; accept: string; pattern: RegExp }[] = [
    {
      id: 'pdf',
      name: 'Scan a PDF',
      what: 'Printed or scanned sheet music',
      drop: 'Drop a PDF here',
      accept: 'application/pdf,.pdf',
      pattern: /\.pdf$/i,
    },
    {
      id: 'video',
      name: 'Scan a video',
      what: 'A video that shows the score page by page',
      drop: 'Drop a score video here',
      accept: 'video/*,.mp4,.m4v,.mov,.webm,.mkv,.avi',
      pattern: /\.(mp4|m4v|mov|webm|mkv|avi)$/i,
    },
    {
      id: 'musicxml',
      name: 'Open MusicXML',
      what: 'Notes already written out, from notation software',
      drop: 'Drop a MusicXML file here',
      accept: '.musicxml,.xml,.mxl,application/vnd.recordare.musicxml+xml,application/vnd.recordare.musicxml',
      pattern: /\.(musicxml|xml|mxl)$/i,
    },
    {
      id: 'midi',
      name: 'Open MIDI',
      what: 'A MIDI file of the parts, to practise from',
      drop: 'Drop a MIDI file here',
      accept: '.mid,.midi,audio/midi,audio/x-midi',
      pattern: /\.(mid|midi)$/i,
    },
  ];

  const FACTS: Record<Kind, string[]> = {
    pdf: [
      'Typeset PDFs (Sibelius, MuseScore, Dorico, publishers) read best.',
      'Use 400 dpi or more for scans.',
      'Piano accompaniment is left out automatically; voices sharing a staff are separated.',
      'Reading takes about 20 seconds a page, one score at a time.',
      "If it's going slow, be patient. The engine is fast, but the music is complex and the server will still take time.",
      'You can switch to other tabs while it reads; keep this one open, or the reading stops after a few minutes.',
    ],
    musicxml: [
      'Export it from your preferred notation software as .musicxml, .xml or compressed .mxl.',
      'There is nothing to recognise, so there are no reading mistakes: tracks will be ready in seconds.',
      'Piano accompaniment is left out and voices sharing a staff are separated, as with a PDF.',
      'Practicing is still enabled.',
    ],
    midi: [
      'Each track becomes a part: name tracks Soprano, Alto, Tenor and Bass to get voices with those names.',
      'Bars, key and clefs come from the file (or are worked out when it has none); notes are rounded to the nearest 32nd or triplet.',
      'There is nothing to recognise, so the player is ready in seconds — then loop bars and check your pitch.',
    ],
    video: [
      "A video that shows the score page by page works, like a publisher's preview; pages shown twice are read once.",
      'The music in a video is small, so expect more mistakes than from a PDF. The highest resolution you can get reads best.',
      'Watching the video takes a while, then each page is read like a PDF page.',
      'The slowest of any option here, so be patient.',
    ],
  };

  const SCANS: Kind[] = ['pdf', 'video']; // read by Audiveris, on a computer
  const needsComputer = (k: Kind) => offline && SCANS.includes(k);
  const OFF =
    "PDFs and videos are read on the score reader's computer, which is off right now. MusicXML and MIDI files open here, in your browser.";

  // svelte-ignore state_referenced_locally (offline as the page opens; a scan kind stays chosen after)
  let kind = $state<Kind>(offline ? 'musicxml' : 'pdf');
  const chosen = $derived(KINDS.find((k) => k.id === kind)!);
  let over = $state(false);
  let sending = $state(false);
  let sent = $state(0);
  let error = $state('');
  let notice = $state(''); // a report about the failure carried the file
  let checking = $state(false);
  let warmed = false;

  // With no computer on, start the browser's score reader as soon as a file is on its way.
  function prepare() {
    if (offline && !warmed) {
      warmed = true;
      warm();
    }
  }

  async function check() {
    if (!onretry || checking) return;
    checking = true;
    try {
      await onretry();
    } finally {
      checking = false;
    }
  }

  function kindOf(file: File): Kind | null {
    if (file.type === 'application/pdf') return 'pdf';
    if (file.type === 'audio/midi' || file.type === 'audio/x-midi') return 'midi';
    return KINDS.find((k) => k.pattern.test(file.name))?.id ?? null;
  }

  async function send(file: File | undefined) {
    if (!file || sending) return;
    error = '';
    notice = '';
    const found = kindOf(file);
    if (!found) {
      error = 'Please choose a PDF, a video of the score, or a MusicXML or MIDI file.';
      return;
    }
    kind = found;
    if (needsComputer(found)) {
      error = OFF;
      return;
    }
    sending = true;
    sent = 0;
    try {
      onstarted(await upload(file, (f) => (sent = f)));
    } catch (e) {
      error = e instanceof ApiError ? e.message : 'The upload failed. Please try again.';
      notice = (e instanceof ApiError && e.notice) || '';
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
      <h1>Upload a choir score.<br /></h1>
      <p>
        Choral sheet music becomes a practice track for each part — soprano, alto, tenor, bass, divisi — with the
        score to follow along, a pitch check of your own singing, and MIDI files to download.
      </p>
    </div>

    {#if offline}
      <p class="notice" role="status">
        The score reader is off right now, so PDFs and videos can't be read. MusicXML and MIDI files still open, here in
        your browser. Once the server has been switched on, it may take a few minutes for the page to update.
        <br /><br />
        <button class="btn ghost" style="margin-left:6px" onclick={check} disabled={checking}
          >{checking ? 'Checking…' : 'Check again'}</button
        ><SwitchOn wanted="upload" />
      </p>
    {/if}
    {#if message}<p class="error" role="status">{message}</p>{/if}

    <fieldset class="kinds">
      <legend class="sr-only">What do you have?</legend>
      {#each KINDS as k (k.id)}
        <label class="kind">
          <input type="radio" name="kind" value={k.id} bind:group={kind} disabled={sending || needsComputer(k.id)} />
          <span class="kind-body">
            {#if k.id === 'pdf'}
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"
                stroke-linejoin="round" aria-hidden="true"
                ><path d="M6 2.8h8.2L19 7.6v13.6H6z" /><path d="M14 2.8v5h5" /><path d="M8.6 12h7.8M8.6 15h7.8M8.6 18h5" /></svg
              >
            {:else if k.id === 'musicxml'}
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"
                stroke-linejoin="round" aria-hidden="true"
                ><path d="M7.5 7 3 12l4.5 5M16.5 7 21 12l-4.5 5" /><path d="M13.2 6.5v8.2" /><ellipse
                  cx="11.4"
                  cy="15.2"
                  rx="2"
                  ry="1.5"
                  transform="rotate(-20 11.4 15.2)"
                /><path d="M13.2 6.5c1 .9 2.2 1.2 2.8 2.4" /></svg
              >
            {:else if k.id === 'midi'}
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"
                stroke-linejoin="round" aria-hidden="true"
                ><rect x="3" y="5" width="18" height="14" rx="2" /><path d="M7.5 12.5V19M12 12.5V19M16.5 5v14" /><path
                  d="M6.4 5.5h2.2v7H6.4zM10.9 5.5h2.2v7h-2.2z"
                  fill="currentColor"
                /></svg
              >
            {:else}
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"
                stroke-linejoin="round" aria-hidden="true"
                ><rect x="2.8" y="5" width="18.4" height="14" rx="2.4" /><path d="m10.2 9.2 4.8 2.8-4.8 2.8z" /></svg
              >
            {/if}
            <strong>{k.name}</strong>
            <small>{needsComputer(k.id) ? "Needs the score reader, which is off" : k.what}</small>
          </span>
        </label>
      {/each}
    </fieldset>

    <label class={['drop', { over: over, busy: sending }]}
      ondragover={(e) => {
        e.preventDefault();
        over = true;
        prepare();
      }}
      ondragleave={() => (over = false)}
      ondrop={drop}
      onpointerdown={prepare}
    >
      <span class="lines" aria-hidden="true">
        <i style="--vc: var(--v1)"></i><i style="--vc: var(--v2)"></i><i style="--vc: var(--v3)"></i><i
          style="--vc: var(--v4)"
        ></i>
      </span>
      {#if sending && offline}
        <strong>Opening it here, in your browser…</strong>
        <span class="bar indeterminate" style="width: min(320px, 80%)"><i></i></span>
      {:else if sending}
        <strong>Uploading…</strong>
        <span class="bar" style="width: min(320px, 80%)"><i style="width: {Math.round(sent * 100)}%"></i></span>
      {:else}
        <strong>{chosen.drop}</strong>
        <small>or click to choose a file</small>
      {/if}
      <input type="file" accept={chosen.accept} disabled={sending}
        onchange={(e) => send((e.currentTarget as HTMLInputElement).files?.[0])}
      />
    </label>

    {#if error}<p class="error" role="alert">{error}</p>{/if}
    {#if notice}<p class="notice" role="note">{notice}</p>{/if}

    <ul class="facts">
      {#if offline && !needsComputer(kind)}
        <li>
          With the score reader off, this file is read here, in your browser. The first one takes a few seconds longer while
          the reader loads.
        </li>
      {/if}
      {#each FACTS[kind] as fact}<li>{fact}</li>{/each}
      {#if kept}
        <li>
          The score read from your file is kept in the chorus library below, for everyone using this page to open again. The library's owner is told its title and file name.
          {offline && !needsComputer(kind) ? 'The file itself stays in this browser.' : 'The file itself is deleted when you leave.'}
          If reading goes wrong, it may be sent to the developer in an error report — you'll be told when that happens.
        </li>
      {:else if offline && !needsComputer(kind) && !canReport}
        <li>Your file stays in this browser: nothing is uploaded, and no error report is sent.</li>
      {:else if offline && !needsComputer(kind)}
        <li>
          Your file stays in this browser. If reading it goes wrong, it may be sent to the developer in an error report —
          you'll be told when that happens.
        </li>
      {:else}
        <li>
          Your file is deleted when you leave. If reading goes wrong, it may be sent to the developer in an error report —
          you'll be told when that happens.
        </li>
      {/if}
    </ul>
  </div>
</div>
