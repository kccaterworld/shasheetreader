<script lang="ts">
  import Brand from './components/Brand.svelte';
  import ThemePicker from './components/ThemePicker.svelte';
  import JobView from './components/JobView.svelte';
  import Library from './components/Library.svelte';
  import Offline from './components/Offline.svelte';
  import Upload from './components/Upload.svelte';
  import { ApiError, openFromLibrary, openShared, openSharedHere } from './lib/api';
  import { library, LibraryError } from './lib/library';
  import { connect, currentServer, servers } from './lib/server';
  import type { JobStatus } from './lib/types';

  // The job lives in the address (#/score/<id>), so a reload finds it again while it lasts. A
  // shared link (#/s/<id>) opens as a job of its own, whose address then takes its place.
  const read = () => /^#\/score\/([\w-]+)$/.exec(location.hash)?.[1] ?? null;
  const readLink = () => /^#\/s\/([\w-]+)$/.exec(location.hash)?.[1] ?? null;
  const readLibrary = () => /^#\/library\/([\w-]+)$/.exec(location.hash)?.[1] ?? null;
  type HomeTab = 'upload' | 'library';
  const readTab = (): HomeTab => (/^#\/library(?:\/[\w-]+)?$/.test(location.hash) ? 'library' : 'upload');
  let jobId = $state<string | null>(read());
  let link = $state<string | null>(readLink());
  let libraryId = $state<string | null>(readLibrary());
  let activeTab = $state<HomeTab>(readTab());
  let initial = $state<JobStatus | null>(null);
  let message = $state('');
  // Whether scores read now go into the chorus library (components/Library.svelte).
  let kept = $state(library.available);
  // A shared link with no computer on opens here in the browser, through the library function,
  // if the page has one; when that fails for a reason other than the link being gone, it waits.
  let here = $state<'trying' | 'failed' | null>(null);

  // Built for GitHub Pages, the page first finds the computer that is on (lib/server.ts). With
  // none on, MusicXML and MIDI files open in the browser (lib/local.ts), and the page keeps
  // looking, now and then and at a press, for scans and shared links.
  let reach = $state<'finding' | 'online' | 'offline'>(servers.length ? 'finding' : 'online');
  let server = $state<string | null>(servers.length ? null : 'This server');
  async function find(): Promise<boolean> {
    const on = await connect();
    reach = on ? 'online' : 'offline';
    server = on ? currentServer() : null;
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
      libraryId = readLibrary();
      activeTab = readTab();
    };
    window.addEventListener('hashchange', sync);
    return () => window.removeEventListener('hashchange', sync);
  });

  $effect(() => {
    if (!libraryId || jobId || link || reach === 'finding' || !library.available) return;
    const opening = libraryId;
    openFromLibrary(opening).then(
      (status) => {
        if (libraryId !== opening) return;
        initial = status;
        location.replace(`${location.pathname}${location.search}#/score/${status.id}`);
      },
      (e) => {
        if (libraryId !== opening) return;
        if (e instanceof LibraryError && e.needsCode) {
          libraryId = null;
          activeTab = 'library';
          location.hash = '#/library';
          return;
        }
        libraryId = null;
        leave(e instanceof ApiError || e instanceof LibraryError ? e.message : 'This score could not be opened.');
      },
    );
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

  $effect(() => {
    if (!link || reach !== 'offline' || !library.available) return;
    const opening = link;
    here = 'trying';
    openSharedHere(opening).then(
      (status) => {
        if (link !== opening) return;
        here = null;
        initial = status;
        location.replace(`${location.pathname}${location.search}#/score/${status.id}`);
      },
      (e) => {
        if (link !== opening) return;
        if (e instanceof LibraryError && e.status === 404) {
          here = null;
          link = null;
          leave(e.message);
        } else here = 'failed';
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
    activeTab = 'upload';
  }

  function selectTab(tab: HomeTab) {
    location.hash = `#/${tab}`;
  }
</script>

{#snippet credits()}
  <div class="foot">
    <table aria-label="Credits and acknowledgements">
      <thead>
        <tr>
          <th class="credits">Credits</th>
          <th class="acknowledgements">Acknowledgements</th>
          <th class="info">Info</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td class="credits">Thank you to Troye Kim for <a href="https://github.com/crawerty/crawerty.github.io" target="_blank" rel="noopener">OnSight Music</a>, the practice suite</td>
          <td class="acknowledgements">Scores are read with <a href="https://github.com/Audiveris/audiveris" rel="noopener">Audiveris</a> and drawn with <a href="https://github.com/rism-digital/verovio" rel="noopener">Verovio</a></td>
          <td class="info">Free and automatic · no accounts · no tracking</td>
        </tr>
        <tr>
          <td class="credits">Thank you to <a href="https://www.instagram.com/ruvaydov18/" target="_blank" rel="noopener">Rachel Uvaydov</a>, <a href="https://github.com/itsanimepotato" target="_blank" rel="noopener">Ethan Cheung</a>, and David Yan for contributing to the library.</td>
          <td class="acknowledgements">Hosted via <a href="https://github.com/kccaterworld/shasheetreader" target="_blank" rel="noopener">GitHub Pages</a> and a <a href="https://tailscale.com" target="_blank" rel="noopener">Tailscale</a> Funnel</td>
          <td class="info">Controlled via a Discord bot by Kemal Cater</td>
        </tr>
        <tr>
          <td class="credits">Created by <a href="https://github.com/kccaterworld" target="_blank" rel="noopener">Kemal Cater</a> for the Stuyvesant High School Choirs</td>
          <td class="acknowledgements">Database hosted on <a href="https://www.supabase.com" target="_blank" rel="noopener">Supabase</a></td>
          <td class="info">For questions, feedback, or bug reports, please <a href="mailto:kemalcater09@gmail.com">email me</a>.</td>
        </tr>
      </tbody>
    </table>
  </div>
{/snippet}

{#if reach === 'finding'}
  <div class="loading" style="min-height:100vh">
    <span class="bar indeterminate" style="width:220px"><i></i></span>Finding the score reader…
  </div>
{:else if link && !jobId && reach === 'offline' && (!library.available || here === 'failed')}
  <div class="page">
    <header class="topbar">
      <Brand />
      <div class="tabs" role="tablist" aria-label="Home">
        <button id="tab-upload" class={activeTab === 'upload' ? 'active' : ''} role="tab" aria-selected={activeTab === 'upload'}
          tabindex={activeTab === 'upload' ? 0 : -1} onclick={() => selectTab('upload')}>New score</button>
        <button id="tab-library" class={activeTab === 'library' ? 'active' : ''} role="tab" aria-selected={activeTab === 'library'}
          tabindex={activeTab === 'library' ? 0 : -1} onclick={() => selectTab('library')}>Library</button>
      </div>
      <div class="topbar-right">
        <span class={['server-status', reach]} aria-live="polite">Offline</span>
        <ThemePicker />
      </div>
    </header>
    <div class="stage-wrap"><Offline retry={find} /></div>
    {@render credits()}
  </div>
{:else if link && !jobId}
  <div class="page">
    <header class="topbar">
      <Brand />
      <div class="topbar-right">
        <span class={['server-status', reach]} aria-live="polite">
          {reach === 'online' ? `Online · ${server ?? 'server'}` : 'Offline'}
        </span>
        <ThemePicker />
      </div>
    </header>
    <div class="stage-wrap">
      <div class="loading"><span class="bar indeterminate" style="width:200px"><i></i></span>Opening the shared score…</div>
    </div>
  </div>
{:else if libraryId}
  <div class="page">
    <header class="topbar">
      <Brand />
      <div class="topbar-right">
        <span class={['server-status', reach]} aria-live="polite">
          {reach === 'online' ? `Online · ${server ?? 'server'}` : 'Offline'}
        </span>
        <ThemePicker />
      </div>
    </header>
    <div class="stage-wrap">
      <div class="loading" role="status">
        <span class="bar indeterminate" style="width:220px"><i></i></span>Opening the library score…
      </div>
    </div>
  </div>
{:else if jobId}
  {#key jobId}
    <JobView {jobId} initial={initial?.id === jobId ? initial : null} onleave={leave} />
  {/key}
{:else}
  <div class={['page', { 'library-page': activeTab === 'library' }]}>
    <header class="topbar">
      <Brand />
      <div class="tabs" role="tablist" aria-label="Home">
        <button id="tab-upload" class={activeTab === 'upload' ? 'active' : ''} role="tab" aria-selected={activeTab === 'upload'}
          tabindex={activeTab === 'upload' ? 0 : -1} onclick={() => selectTab('upload')}>New score</button>
        <button id="tab-library" class={activeTab === 'library' ? 'active' : ''} role="tab" aria-selected={activeTab === 'library'}
          tabindex={activeTab === 'library' ? 0 : -1} onclick={() => selectTab('library')}>Library</button>
      </div>
      <div class="topbar-right">
        <span class={['server-status', reach]} aria-live="polite">
          {reach === 'online' ? `Online · ${server ?? 'server'}` : 'Offline'}
        </span>
        <ThemePicker />
      </div>
    </header>
    <div class="stage-wrap">
      <div class="stack">
        <div class="tab-panel" role="tabpanel" aria-labelledby="tab-upload" hidden={activeTab !== 'upload'}>
          <Upload onstarted={started} {message} offline={reach === 'offline'} onretry={find} {kept} />
        </div>
        <div class="tab-panel" role="tabpanel" aria-labelledby="tab-library" hidden={activeTab !== 'library'}>
          <Library onstarted={started} bind:kept />
        </div>
      </div>
    </div>
    {@render credits()}
  </div>
{/if}
