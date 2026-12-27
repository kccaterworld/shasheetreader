<script lang="ts">
  import { ApiError, isLocal, report } from '../lib/api';
  import { NOTICE as SCORE_NOTICE } from '../lib/reports';

  // The notice is fixed by spec §9.2 and shown before the user sends anything. A score opened in
  // this browser (lib/local.ts) has no PDF: its report carries the score.
  const PDF_NOTICE = 'Including your PDF in the error report — it will be sent to the developer.';

  let {
    jobId,
    voices = [],
    measures = 0,
    open = $bindable(false),
  }: { jobId: string; voices?: string[]; measures?: number; open?: boolean } = $props();

  const here = $derived(isLocal(jobId));
  const NOTICE = $derived(here ? SCORE_NOTICE : PDF_NOTICE);

  let dialog: HTMLDialogElement;
  let note = $state('');
  let measure = $state<number | null>(null);
  let voice = $state('');
  let sending = $state(false);
  let result = $state<{ ok: boolean; text: string } | null>(null);

  $effect(() => {
    if (open && !dialog.open) {
      result = null;
      dialog.showModal();
    } else if (!open && dialog.open) dialog.close();
  });

  async function send(e: SubmitEvent) {
    e.preventDefault();
    sending = true;
    try {
      const r = await report(jobId, note.trim(), measure, voice);
      result = r.sent
        ? { ok: true, text: `Sent. Thank you — the developer gets ${here ? 'this score and your note' : 'your PDF and this score’s data'}.` }
        : { ok: false, text: 'The report could not be sent right now. Please try again later.' };
      if (r.sent) {
        note = '';
        setTimeout(() => (open = false), 2200);
      }
    } catch (err) {
      result = { ok: false, text: err instanceof ApiError ? err.message : 'The report could not be sent.' };
    } finally {
      sending = false;
    }
  }
</script>

<dialog class="report" bind:this={dialog} onclose={() => (open = false)}>
  <form class="report-form" onsubmit={send}>
    <h2>Report a problem</h2>
    <p class="lead">Tell us what sounds wrong. Every report helps fix the next score.</p>
    <label
      >What's wrong? <span class="opt">(optional)</span>
      <textarea rows="3" maxlength="2000" bind:value={note} placeholder="e.g. the tenor is an octave too high from measure 6"
      ></textarea>
    </label>
    {#if voices.length || measures}
      <div class="row">
        <label
          >Measure <input type="number" min="0" max={measures || undefined} placeholder="any" bind:value={measure} /></label
        >
        <label
          >Voice
          <select bind:value={voice}>
            <option value="">Any</option>
            {#each voices as name}<option>{name}</option>{/each}
          </select>
        </label>
      </div>
    {/if}
    <p class="notice" role="note">{NOTICE}</p>
    <div class="buttons">
      <button type="button" class="btn ghost" onclick={() => (open = false)}>Cancel</button>
      <button type="submit" class="btn primary" disabled={sending}>{sending ? 'Sending…' : 'Send report'}</button>
    </div>
    {#if result}<p class={result.ok ? 'sent' : 'error'} role="status">{result.text}</p>{/if}
  </form>
</dialog>
