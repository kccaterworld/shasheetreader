<script lang="ts">
  import { onMount } from 'svelte';
  import { ApiError, openFromLibrary } from '../lib/api';
  import { type Entry, KIND_NAMES, library, LibraryError } from '../lib/library';
  import type { JobStatus } from '../lib/types';

  // The chorus library (lib/library.ts): every score read on this page, to open again. Opening
  // one reads it again as MusicXML, on the score reader's computer, or here in the browser while
  // it is off, so it opens either way. `kept`: whether scores read on this page now go into the
  // library, for the upload panel to say so; not when it is locked to those with the code.
  let { onstarted, kept = $bindable(library.available) }: { onstarted: (status: JobStatus) => void; kept?: boolean } =
    $props();

  let view = $state<'loading' | 'locked' | 'ready' | 'failed'>('loading');
  let entries = $state<Entry[]>([]);
  let find = $state('');
  let failure = $state(''); // the library could not be listed
  let problem = $state(''); // opening, renaming or removing a score failed
  let code = $state('');
  let refusal = $state(''); // a code was typed, and it was the wrong one
  let busy = $state<{ id: string; doing: 'open' | 'rename' | 'remove' } | null>(null);
  let renaming = $state<string | null>(null);
  let title = $state('');
  let hasCode = $state(library.code !== '');

  const shown = $derived.by(() => {
    const words = find.trim().toLowerCase().split(/\s+/).filter(Boolean);
    return entries.filter((e) => words.every((w) => `${e.title} ${e.filename}`.toLowerCase().includes(w)));
  });

  const say = (e: unknown) =>
    e instanceof ApiError ? [e.message, e.notice].filter(Boolean).join(' ') : e instanceof Error ? e.message : String(e);
  const date = (iso: string) => new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
  const details = (e: Entry) =>
    [KIND_NAMES[e.source] ?? e.source, `added ${date(e.added_at)}`, e.corrected ? `corrected ${date(e.updated_at)}` : '']
      .filter(Boolean)
      .join(' · ');

  async function load() {
    view = 'loading';
    failure = '';
    try {
      entries = await library.list();
      view = 'ready';
      kept = true;
    } catch (e) {
      if (e instanceof LibraryError && e.needsCode) {
        refusal = library.code ? e.message : '';
        view = 'locked';
        kept = false;
      } else {
        failure = say(e);
        view = 'failed';
        kept = true; // scores read now are still offered to it
      }
    }
  }

  onMount(() => {
    if (library.available) void load();
  });

  async function unlock(e: SubmitEvent) {
    e.preventDefault();
    library.code = code;
    hasCode = library.code !== '';
    code = '';
    await load();
  }

  function forget() {
    library.code = '';
    hasCode = false;
    void load();
  }

  /** A score gone from the library since the list was fetched: off the list too. */
  function gone(e: unknown, entry: Entry) {
    if (e instanceof LibraryError && e.status === 404) entries = entries.filter((x) => x.id !== entry.id);
  }

  async function open(entry: Entry) {
    if (busy) return;
    busy = { id: entry.id, doing: 'open' };
    problem = '';
    try {
      onstarted(await openFromLibrary(entry.id));
    } catch (e) {
      problem = say(e);
      gone(e, entry);
    } finally {
      busy = null;
    }
  }

  function startRenaming(entry: Entry) {
    renaming = entry.id;
    title = entry.title;
    problem = '';
  }

  async function rename(e: SubmitEvent, entry: Entry) {
    e.preventDefault();
    const wanted = title.trim();
    if (!wanted || wanted === entry.title) {
      renaming = null;
      return;
    }
    busy = { id: entry.id, doing: 'rename' };
    try {
      const renamed = await library.rename(entry.id, wanted);
      entries = entries.map((x) => (x.id === entry.id ? renamed : x));
      renaming = null;
    } catch (err) {
      problem = say(err);
      gone(err, entry);
    } finally {
      busy = null;
    }
  }

  async function remove(entry: Entry) {
    if (busy || !confirm(`Remove “${entry.title}” from the chorus library? It goes for everyone using this page.`)) return;
    busy = { id: entry.id, doing: 'remove' };
    problem = '';
    try {
      await library.remove(entry.id);
      entries = entries.filter((x) => x.id !== entry.id);
    } catch (e) {
      problem = say(e);
      gone(e, entry);
    } finally {
      busy = null;
    }
  }
</script>

{#if library.available}
  <section class="panel library" aria-labelledby="library-title">
    <div class="panel-head">
      <h2 id="library-title">Chorus library</h2>
      {#if view === 'ready'}<span class="badge">{entries.length}</span>{/if}
    </div>
    <div class="panel-body">
      {#if view === 'loading'}
        <div class="loading"><span class="bar indeterminate" style="width:160px"><i></i></span>Opening the library…</div>
      {:else if view === 'locked'}
        <form class="unlock" onsubmit={unlock}>
          <label for="library-code">The chorus library is for the chorus. Type the chorus code to open it.</label>
          <div class="pair">
            <input id="library-code" type="password" autocomplete="off" bind:value={code} required />
            <button class="btn primary">Open the library</button>
          </div>
          {#if refusal}<p class="error" role="alert">{refusal}</p>{/if}
        </form>
      {:else if view === 'failed'}
        <p class="error" role="alert">{failure}</p>
        <div class="row-buttons"><button class="btn ghost" onclick={load}>Try again</button></div>
      {:else}
        {#if entries.length}
          <input class="find" type="search" placeholder="Find a score" aria-label="Find a score" bind:value={find} />
        {/if}
        {#if problem}<p class="error" role="alert">{problem}</p>{/if}
        {#if !entries.length}
          <p class="quiet">Nothing here yet. Every score read on this page is kept here, to open again later.</p>
        {:else if !shown.length}
          <p class="quiet">No score here matches “{find.trim()}”.</p>
        {:else}
          <ul class="shelf">
            {#each shown as entry (entry.id)}
              <li>
                {#if renaming === entry.id}
                  <form class="pair rename" onsubmit={(e) => rename(e, entry)}>
                    <input aria-label="New title for {entry.title}" bind:value={title} maxlength="300" required />
                    <button class="btn primary" disabled={busy !== null}>{busy?.id === entry.id ? 'Saving…' : 'Save'}</button>
                    <button type="button" class="btn ghost" onclick={() => (renaming = null)}>Cancel</button>
                  </form>
                {:else}
                  <button class="open" onclick={() => open(entry)} disabled={busy !== null}>
                    <strong>{entry.title}</strong>
                    <small>
                      {busy?.id === entry.id && busy.doing === 'open'
                        ? 'Opening…'
                        : busy?.id === entry.id && busy.doing === 'remove'
                          ? 'Removing…'
                          : details(entry)}
                    </small>
                  </button>
                  <div class="tools">
                    <button class="btn ghost" onclick={() => startRenaming(entry)} disabled={busy !== null}>Rename</button>
                    <button class="btn ghost" onclick={() => remove(entry)} disabled={busy !== null}>Remove</button>
                  </div>
                {/if}
              </li>
            {/each}
          </ul>
        {/if}
        <p class="quiet">
          Opening a score makes its practice tracks afresh. Corrections saved in the editor are kept here, for
          everyone.
          {#if hasCode}<button class="link" onclick={forget}>Forget the chorus code on this device</button>{/if}
        </p>
      {/if}
    </div>
  </section>
{/if}

<style>
  .library .panel-head {
    display: flex;
    align-items: center;
    gap: 10px;
  }
  .unlock {
    display: grid;
    gap: 10px;
  }
  .unlock label {
    font-size: 14px;
  }
  .pair {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 8px;
  }
  .rename {
    grid-column: 1 / -1;
    grid-template-columns: minmax(0, 1fr) auto auto;
  }
  input {
    width: 100%;
    padding: 9px 11px;
    border: 1px solid var(--line);
    border-radius: var(--radius-in, 10px);
    background: var(--field, var(--surface-2));
  }
  .shelf {
    display: grid;
    gap: 8px;
    max-height: 440px;
    margin: 0;
    padding: 0;
    overflow-y: auto;
    list-style: none;
  }
  .shelf li {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 10px;
    align-items: center;
    padding: 10px 12px;
    border: 1px solid var(--line);
    border-radius: var(--radius-in, 10px);
    background: var(--field, var(--surface-2));
  }
  .open {
    display: grid;
    gap: 3px;
    min-width: 0;
    padding: 0;
    border: 0;
    background: none;
    text-align: left;
    cursor: pointer;
  }
  .open strong {
    font: 600 15px/1.25 var(--ui-font);
    overflow-wrap: anywhere;
  }
  .open:hover:not(:disabled) strong {
    color: var(--accent);
  }
  .open:disabled {
    cursor: default;
  }
  .open small,
  .quiet {
    font-size: 13px;
    line-height: 1.5;
    color: var(--muted);
  }
  .quiet .link {
    margin-left: 6px;
  }
  .tools {
    display: flex;
    gap: 6px;
  }
  @media (max-width: 600px) {
    .shelf li {
      grid-template-columns: 1fr;
    }
  }
</style>
