<script lang="ts">
  import Brand from './components/Brand.svelte';
  import ThemePicker from './components/ThemePicker.svelte';
  import JobView from './components/JobView.svelte';
  import Offline from './components/Offline.svelte';
  import Upload from './components/Upload.svelte';
  import { ApiError, openShared } from './lib/api';
  import { connect, servers } from './lib/server';
  import type { JobStatus } from './lib/types';

  // The job lives in the address (#/score/<id>), so a reload finds it again while it lasts. A
  // shared link (#/s/<id>) opens as a job of its own, whose address then takes its place.
  const read = () => /^#\/score\/([\w-]+)$/.exec(location.hash)?.[1] ?? null;
  const readLink = () => /^#\/s\/([\w-]+)$/.exec(location.hash)?.[1] ?? null;
  let jobId = $state<string | null>(read());
  let link = $state<string | null>(readLink());
  let initial = $state<JobStatus | null>(null);
  let message = $state('');

  // Built for GitHub Pages, the page first finds the computer that is on (lib/server.ts). With
  // none on, MusicXML and MIDI files open in the browser (lib/local.ts), and the page keeps
  // looking, now and then and at a press, for scans and shared links.
  let reach = $state<'finding' | 'online' | 'offline'>(servers.length ? 'finding' : 'online');
  async function find(): Promise<boolean> {
    const on = await connect();
    reach = on ? 'online' : 'offline';
    return on;
  }
  if (servers.length) void find();
  $effect(() => {
    if (reach !== 'offline') return;
    const timer = window.setInterval(find, 30_000);
    return () => window.clearInterval(timer);
  });

  $effect(() => {
    const sync = () => {
      jobId = read();
      link = readLink();
    };
    window.addEventListener('hashchange', sync);
    return () => window.removeEventListener('hashchange', sync);
  });

  $effect(() => {
    if (!link || reach !== 'online') return;
    const opening = link;
    openShared(opening).then(
      (status) => {
        if (link !== opening) return;
        initial = status;
        location.replace(`${location.pathname}${location.search}#/score/${status.id}`);
      },
      (e) => {
        if (link !== opening) return;
        link = null;
        leave(e instanceof ApiError ? e.message : 'This link could not be opened.');
      },
    );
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

{#snippet credits()}
  <div class="foot">
    <table aria-label="Credits and acknowledgements">
      <tbody>
        <tr>
          <td colspan="2">Free and automatic · no accounts · no tracking</td>
        </tr>
        <tr>
          <td colspan="2">Hosted via <a href="https://github.com/kccaterworld/shasheetreader" target="_blank" rel="noopener">GitHub Pages</a> and <a href="https://tailscale.com" target="_blank" rel="noopener">Tailscale</a></td>
        </tr>
        <tr>
          <td class="left_col">Scores are read with <a href="https://github.com/Audiveris/audiveris" rel="noopener">Audiveris</a> and drawn with <a href="https://github.com/rism-digital/verovio" rel="noopener">Verovio</a></td>
          <td class="right_col">For questions, feedback, or bug reports, please <a href="mailto:kemalcater09@gmail.com">email me</a>.</td>
        </tr>
        <tr>
          <td class="left_col">Thank you to Troye Kim for <a href="https://github.com/crawerty/crawerty.github.io" target="_blank" rel="noopener">OnSight Music</a>, the practice suite</td>
          <td class="right_col">Created by <a href="https://github.com/kccaterworld" target="_blank" rel="noopener">Kemal Cater</a> for the Stuyvesant High School Choirs</td>
        </tr>
      </tbody>
    </table>
  </div>
{/snippet}

{#if reach === 'finding'}
  <div class="loading" style="min-height:100vh">
    <span class="bar indeterminate" style="width:220px"><i></i></span>Finding the score reader…
  </div>
{:else if link && !jobId && reach === 'offline'}
  <div class="page">
    <header class="topbar"><Brand /><ThemePicker /></header>
    <div class="stage-wrap"><Offline retry={find} /></div>
    {@render credits()}
  </div>
{:else if link && !jobId}
  <div class="page">
    <header class="topbar"><Brand /><ThemePicker /></header>
    <div class="stage-wrap">
      <div class="loading"><span class="bar indeterminate" style="width:200px"><i></i></span>Opening the shared score…</div>
    </div>
  </div>
{:else if jobId}
  {#key jobId}
    <JobView {jobId} initial={initial?.id === jobId ? initial : null} onleave={leave} />
  {/key}
{:else}
  <div class="page">
    <header class="topbar"><Brand /><ThemePicker /></header>
    <div class="stage-wrap"><Upload onstarted={started} {message} offline={reach === 'offline'} onretry={find} /></div>
    {@render credits()}
  </div>
{/if}
