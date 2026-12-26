<script lang="ts">
  import { onMount } from 'svelte';
  import * as api from '../lib/api';
  import type { JobStatus } from '../lib/types';
  import Brand from './Brand.svelte';
  import ThemePicker from './ThemePicker.svelte';
  import PlayerPage from './PlayerPage.svelte';
  import Progress from './Progress.svelte';
  import ReportDialog from './ReportDialog.svelte';

  let {
    jobId,
    initial = null,
    onleave,
  }: { jobId: string; initial?: JobStatus | null; onleave: (message?: string) => void } = $props();

  // svelte-ignore state_referenced_locally (the first status only; polling takes over)
  let status = $state<JobStatus | null>(initial);
  let reportOpen = $state(false);

  onMount(() => {
    let alive = true;
    let timer = 0;
    const poll = async () => {
      try {
        const next = await api.jobStatus(jobId);
        if (!alive) return;
        status = next;
        if (next.state === 'cancelled') return onleave('Reading was stopped.');
        // Keep asking while it runs; once done, now and then, so the session stays alive and a
        // report that is still being sent can show its notice.
        const wait = next.state === 'done' || next.state === 'failed' ? 60_000 : next.state === 'queued' ? 2000 : 1000;
        timer = window.setTimeout(poll, wait);
      } catch (e) {
        if (!alive) return;
        if (e instanceof api.ApiError && e.status === 404) return onleave('That score is no longer here. Please upload it again.');
        timer = window.setTimeout(poll, 3000); // the connection blinked: try again
      }
    };
    void poll();
    const bye = () => api.closing(jobId);
    window.addEventListener('pagehide', bye);
    return () => {
      alive = false;
      window.clearTimeout(timer);
      window.removeEventListener('pagehide', bye);
    };
  });

  async function cancel() {
    try {
      await api.deleteJob(jobId);
    } catch {
      /* gone already */
    }
    onleave();
  }

  async function leave() {
    void api.deleteJob(jobId).catch(() => {});
    onleave();
  }
</script>

{#if status?.state === 'done'}
  <PlayerPage {jobId} {status} onleave={leave} />
{:else}
  <div class="page">
    <header class="topbar"><Brand /><ThemePicker /></header>
    <div class="stage-wrap">
      {#if status}
        <Progress {status} oncancel={cancel} onagain={leave} onreport={() => (reportOpen = true)} />
      {:else}
        <div class="loading"><span class="bar indeterminate" style="width:200px"><i></i></span>Finding your score…</div>
      {/if}
    </div>
  </div>
  <ReportDialog {jobId} bind:open={reportOpen} />
{/if}
