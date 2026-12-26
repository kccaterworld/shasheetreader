<script lang="ts">
  import Brand from './components/Brand.svelte';
  import ThemePicker from './components/ThemePicker.svelte';
  import JobView from './components/JobView.svelte';
  import Upload from './components/Upload.svelte';
  import type { JobStatus } from './lib/types';

  // The job lives in the address (#/score/<id>), so a reload finds it again while it lasts.
  const read = () => /^#\/score\/([\w-]+)$/.exec(location.hash)?.[1] ?? null;
  let jobId = $state<string | null>(read());
  let initial = $state<JobStatus | null>(null);
  let message = $state('');

  $effect(() => {
    const sync = () => (jobId = read());
    window.addEventListener('hashchange', sync);
    return () => window.removeEventListener('hashchange', sync);
  });

  function started(status: JobStatus) {
    initial = status;
    message = '';
    location.hash = `#/score/${status.id}`;
  }

  function leave(why = '') {
    message = why;
    initial = null;
    history.replaceState(null, '', location.pathname + location.search);
    jobId = null;
  }
</script>

{#if jobId}
  {#key jobId}
    <JobView {jobId} initial={initial?.id === jobId ? initial : null} onleave={leave} />
  {/key}
{:else}
  <div class="page">
    <header class="topbar"><Brand /><ThemePicker /></header>
    <div class="stage-wrap"><Upload onstarted={started} {message} /></div>
    <p class="foot">
      Free and automatic · no accounts · nothing kept after you leave<br />
      Scores are read with <a href="https://audiveris.github.io/audiveris/" rel="noopener">Audiveris</a> and drawn with
      <a href="https://www.verovio.org" rel="noopener">Verovio</a>
    </p>
  </div>
{/if}
