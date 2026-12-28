<script lang="ts">
  import { onMount } from 'svelte';
  import { ApiError, openFromLibrary, openPending } from '../lib/api';
  import { type Change, type Entry, KIND_NAMES, library, LibraryError, type TagRequest } from '../lib/library';
  import type { JobStatus } from '../lib/types';

  // The chorus library (lib/library.ts): every score read on this page, to open again. Opening
  // one reads it again as MusicXML, on the score reader's computer, or here in the browser while
  // it is off, so it opens either way. `kept`: whether scores read on this page now go into the
  // library, for the upload panel to say so; not when it is locked to those with the code.
  //
  // Changes to a score by anyone but the owner, corrections from the editor, a new title, or
  // removing it (saying why), wait for the owner. Tags sort it. Anyone may add a tag, as on AO3,
  // and ask for one to be removed, saying why. The owner, signed in with their code on their own
  // devices, changes scores and removes tags straight away, and sees and answers what waits.
  let { onstarted, kept = $bindable(library.available) }: { onstarted: (status: JobStatus) => void; kept?: boolean } =
    $props();

  type Doing = 'open' | 'rename' | 'remove' | 'tags' | 'removal' | 'change';
  type Sort = 'changed' | 'title' | 'added';

  let view = $state<'loading' | 'locked' | 'ready' | 'failed'>('loading');
  let entries = $state<Entry[]>([]);
  let requests = $state<TagRequest[]>([]);
  let changes = $state<Change[]>([]);
  let owner = $state(false);
  let find = $state('');
  let sort = $state<Sort>('changed');
  let only = $state<string | null>(null); // the tag the list is narrowed to
  let failure = $state(''); // the library could not be listed
  let problem = $state(''); // something done to a score failed
  let code = $state('');
  let refusal = $state(''); // a code was typed, and it was the wrong one
  let busy = $state<{ id: string; doing: Doing } | null>(null);
  let editing = $state<{ id: string; doing: 'rename' | 'tags' | 'remove' } | null>(null);
  let title = $state('');
  let draft = $state<string[]>([]); // the owner's tags for the score being edited
  let newTag = $state('');
  let unwanted = $state(''); // the tag someone asks to have removed
  let reason = $state('');
  let asked = $state<Record<string, string>>({}); // score id -> what became of something asked of the owner
  let hasCode = $state(library.code !== '');
  let signingIn = $state(false);
  let ownerCode = $state('');
  let ownerRefusal = $state('');

  const fold = (s: string) => s.toLocaleLowerCase();
  /** Every tag in use, with how many scores have it, most used first. */
  const tags = $derived.by(() => {
    const counts = new Map<string, number>();
    for (const e of entries) for (const t of e.tags) counts.set(t, (counts.get(t) ?? 0) + 1);
    return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], undefined, { sensitivity: 'base' }));
  });
  const shown = $derived.by(() => {
    const words = fold(find.trim()).split(/\s+/).filter(Boolean);
    const found = entries.filter(
      (e) =>
        (only === null || e.tags.includes(only)) &&
        words.every((w) => fold(`${e.title} ${e.filename} ${e.tags.join(' ')}`).includes(w)),
    );
    const by: Record<Sort, (a: Entry, b: Entry) => number> = {
      changed: (a, b) => b.updated_at.localeCompare(a.updated_at),
      added: (a, b) => b.added_at.localeCompare(a.added_at),
      title: (a, b) => a.title.localeCompare(b.title, undefined, { numeric: true, sensitivity: 'base' }),
    };
    return found.sort(by[sort]);
  });
  const titleOf = (id: string) => entries.find((e) => e.id === id)?.title ?? 'a score no longer here';

  const say = (e: unknown) =>
    e instanceof ApiError ? [e.message, e.notice].filter(Boolean).join(' ') : e instanceof Error ? e.message : String(e);
  const date = (iso: string) => new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
  const details = (e: Entry) =>
    [KIND_NAMES[e.source] ?? e.source, `modified ${date(e.updated_at)}`, e.corrected ? 'corrected' : '']
      .filter(Boolean)
      .join(' · ');
  const doing = (e: Entry, what: Doing) => busy?.id === e.id && busy.doing === what;

  async function load() {
    view = 'loading';
    failure = '';
    try {
      const listing = await library.list();
      entries = listing.scores;
      requests = listing.requests;
      changes = listing.changes;
      owner = listing.owner;
      if (only && !entries.some((e) => e.tags.includes(only!))) only = null;
      view = 'ready';
      kept = true;
    } catch (e) {
      if (e instanceof LibraryError && e.needsOwner && library.ownerCode) {
        // The owner's code changed since this device kept it: carry on without it.
        library.ownerCode = '';
        ownerRefusal = e.message;
        signingIn = true;
        return load();
      }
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

  async function signIn(e: SubmitEvent) {
    e.preventDefault();
    library.ownerCode = ownerCode;
    ownerCode = '';
    ownerRefusal = '';
    await load();
    if (owner) signingIn = false;
  }

  function signOut() {
    library.ownerCode = '';
    owner = false;
    requests = [];
    changes = [];
    void load();
  }

  /** Run something done to one score; a score gone from the library since goes off the list. */
  async function act(entry: Entry, what: Doing, work: () => Promise<void>) {
    if (busy) return;
    busy = { id: entry.id, doing: what };
    problem = '';
    try {
      await work();
    } catch (e) {
      problem = say(e);
      if (e instanceof LibraryError && e.status === 404) entries = entries.filter((x) => x.id !== entry.id);
    } finally {
      busy = null;
    }
  }

  const replace = (updated: Entry) => (entries = entries.map((x) => (x.id === updated.id ? updated : x)));

  const open = (entry: Entry) => act(entry, 'open', async () => onstarted(await openFromLibrary(entry.id)));

  function edit(entry: Entry, what: 'rename' | 'tags' | 'remove') {
    editing = { id: entry.id, doing: what };
    title = entry.title;
    draft = [...entry.tags];
    newTag = '';
    unwanted = entry.tags[0] ?? '';
    reason = '';
    problem = '';
  }

  function rename(e: SubmitEvent, entry: Entry) {
    e.preventDefault();
    const wanted = title.trim();
    if (!wanted || wanted === entry.title) return void (editing = null);
    void act(entry, 'rename', async () => {
      const r = await library.rename(entry.id, wanted);
      if (r.pending) note(entry, `Sent “${wanted}” to the owner, who renames it if it fits.`);
      else replace(r.entry);
      editing = null;
    });
  }

  const note = (entry: Entry, said: string) => (asked = { ...asked, [entry.id]: said });
  const drop = (id: string) => {
    entries = entries.filter((x) => x.id !== id);
    requests = requests.filter((r) => r.score_id !== id);
    changes = changes.filter((c) => c.score_id !== id);
  };

  /** The owner's goes straight away; anyone else's asks the owner, saying why. */
  function remove(entry: Entry) {
    if (!owner) return edit(entry, 'remove');
    if (!confirm(`Remove “${entry.title}” from the chorus library? It goes for everyone using this page.`)) return;
    void act(entry, 'remove', async () => {
      await library.remove(entry.id);
      drop(entry.id);
    });
  }

  function askToRemove(e: SubmitEvent, entry: Entry) {
    e.preventDefault();
    const why = reason.trim();
    if (!why) return;
    void act(entry, 'remove', async () => {
      const r = await library.remove(entry.id, why);
      if (r.pending) note(entry, 'Asked the owner to remove this score.');
      else drop(entry.id);
      editing = null;
    });
  }

  function addToDraft(e?: Event) {
    e?.preventDefault();
    const t = newTag.trim().replace(/\s+/g, ' ');
    if (t && !draft.some((x) => fold(x) === fold(t))) draft = [...draft, t];
    newTag = '';
  }

  function saveTags(e: SubmitEvent, entry: Entry) {
    e.preventDefault();
    addToDraft(); // a tag typed and not yet added counts
    void act(entry, 'tags', async () => {
      replace(await library.setTags(entry.id, draft));
      requests = requests.filter((r) => r.score_id !== entry.id || draft.some((t) => fold(t) === fold(r.tag)));
      editing = null;
    });
  }

  /** Anyone's: the tag goes on straight away, and the tagger stays open for another. */
  function addTag(e: SubmitEvent, entry: Entry) {
    e.preventDefault();
    const t = newTag.trim();
    if (!t) return;
    void act(entry, 'tags', async () => {
      const r = await library.addTag(entry.id, t);
      replace(r.entry);
      newTag = '';
      if (!unwanted) unwanted = r.entry.tags[0] ?? '';
    });
  }

  function askRemoval(e: SubmitEvent, entry: Entry) {
    e.preventDefault();
    const t = unwanted;
    const why = reason.trim();
    if (!t || !why) return;
    void act(entry, 'removal', async () => {
      const r = await library.askRemoval(entry.id, t, why);
      note(entry, r.already ? `Someone asked for “${t}” to be removed already.` : `Asked the owner to remove “${t}”.`);
      editing = null;
    });
  }

  async function approve(r: TagRequest) {
    const entry = entries.find((e) => e.id === r.score_id);
    if (!entry) return;
    await act(entry, 'tags', async () => {
      replace(await library.approve(r.id));
      requests = requests.filter((x) => x.id !== r.id);
    });
  }

  /** The owner's: what a change waiting would do, in words. */
  function describe(c: Change): string {
    const title = titleOf(c.score_id);
    if (c.kind === 'correct') return `Corrections to ${title}`;
    if (c.kind === 'rename') return `Rename ${title} to “${c.title}”`;
    return `Remove ${title}`;
  }

  async function look(c: Change) {
    const entry = entries.find((e) => e.id === c.score_id);
    if (entry) await act(entry, 'change', async () => onstarted(await openPending(c.id)));
  }

  async function accept(c: Change) {
    const entry = entries.find((e) => e.id === c.score_id);
    if (!entry) return;
    await act(entry, 'change', async () => {
      try {
        const updated = await library.accept(c.id);
        if (updated) replace(updated);
        else drop(entry.id);
      } finally {
        changes = changes.filter((x) => x.id !== c.id); // gone either way: dealt with already
      }
    });
  }

  async function reject(c: Change) {
    const entry = entries.find((e) => e.id === c.score_id);
    if (!entry) return;
    await act(entry, 'change', async () => {
      try {
        await library.reject(c.id);
      } finally {
        changes = changes.filter((x) => x.id !== c.id);
      }
    });
  }

  async function dismiss(r: TagRequest) {
    const entry = entries.find((e) => e.id === r.score_id);
    if (!entry) return;
    await act(entry, 'tags', async () => {
      try {
        await library.dismiss(r.id);
      } finally {
        requests = requests.filter((x) => x.id !== r.id); // gone either way: dealt with already
      }
    });
  }
</script>

{#snippet ownerSignIn()}
  {#if signingIn}
    <form class="pair" onsubmit={signIn}>
      <input type="password" autocomplete="off" placeholder="The owner's code" aria-label="The owner's code" bind:value={ownerCode} required />
      <button class="btn ghost">Sign in</button>
    </form>
    {#if ownerRefusal}<p class="error" role="alert">{ownerRefusal}</p>{/if}
  {/if}
{/snippet}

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
        <p class="quiet">
          {#if !signingIn}<button class="link" onclick={() => (signingIn = true)}>Owner sign-in</button>{/if}
        </p>
        {@render ownerSignIn()}
      {:else if view === 'failed'}
        <p class="error" role="alert">{failure}</p>
        <div class="row-buttons"><button class="btn ghost" onclick={load}>Try again</button></div>
      {:else}
        {#if owner && (requests.length || changes.length)}
          <div class="requests" role="region" aria-label="Waiting for you">
            <h3>Waiting for you <span class="badge">{requests.length + changes.length}</span></h3>
            <ul>
              {#each changes as c (c.id)}
                <li>
                  <p>
                    <strong>{describe(c)}</strong>
                    {#if c.reason}<small>— {c.reason}</small>{/if}
                    <small class="when">#{c.id} · {date(c.requested_at)}</small>
                  </p>
                  <div class="tools">
                    {#if c.kind === 'correct'}
                      <button class="btn ghost" onclick={() => look(c)} disabled={busy !== null}>Look</button>
                    {/if}
                    <button class="btn primary" onclick={() => accept(c)} disabled={busy !== null}>Accept</button>
                    <button class="btn ghost" onclick={() => reject(c)} disabled={busy !== null}>Reject</button>
                  </div>
                </li>
              {/each}
              {#each requests as r (r.id)}
                <li>
                  <p>
                    <strong>Remove the tag “{r.tag}”</strong> from {titleOf(r.score_id)}
                    <small>— {r.reason}</small>
                  </p>
                  <div class="tools">
                    <button class="btn primary" onclick={() => approve(r)} disabled={busy !== null}>Remove it</button>
                    <button class="btn ghost" onclick={() => dismiss(r)} disabled={busy !== null}>Keep it</button>
                  </div>
                </li>
              {/each}
            </ul>
          </div>
        {/if}

        {#if entries.length}
          <div class="controls">
            <input class="find" type="search" placeholder="Find a score" aria-label="Find a score" bind:value={find} />
            <select bind:value={sort} aria-label="Sort by">
              <option value="changed">Recently changed</option>
              <option value="title">Title, A to Z</option>
              <option value="added">Recently added</option>
            </select>
          </div>
          {#if tags.length}
            <div class="chips" role="group" aria-label="Show only scores tagged">
              {#each tags as [t, n] (t)}
                <button class={['chip', { on: only === t }]} aria-pressed={only === t} onclick={() => (only = only === t ? null : t)}
                  >{t} <span>{n}</span></button
                >
              {/each}
            </div>
          {/if}
        {/if}
        {#if problem}<p class="error" role="alert">{problem}</p>{/if}
        {#if !entries.length}
          <p class="quiet">Nothing here yet. Every score read on this page is kept here, to open again later.</p>
        {:else if !shown.length}
          <p class="quiet">No score here matches{find.trim() ? ` “${find.trim()}”` : ''}{only ? ` with the tag “${only}”` : ''}.</p>
        {:else}
          <ul class="shelf">
            {#each shown as entry (entry.id)}
              <li>
                {#if editing?.id === entry.id && editing.doing === 'rename'}
                  <form class="pair rename" onsubmit={(e) => rename(e, entry)}>
                    <input aria-label="New title for {entry.title}" bind:value={title} maxlength="300" required />
                    <button class="btn primary" disabled={busy !== null}>{doing(entry, 'rename') ? 'Saving…' : 'Save'}</button>
                    <button type="button" class="btn ghost" onclick={() => (editing = null)}>Cancel</button>
                  </form>
                {:else if editing?.id === entry.id && editing.doing === 'remove'}
                  <form class="tagger" onsubmit={(e) => askToRemove(e, entry)}>
                    <p>Ask the owner to remove <strong>{entry.title}</strong> from the library, and say why.</p>
                    <input placeholder="Why it should go" aria-label="Why the score should go" maxlength="300" bind:value={reason} required />
                    <div class="row-buttons">
                      <button class="btn primary" disabled={busy !== null}>{doing(entry, 'remove') ? 'Asking…' : 'Ask to remove'}</button>
                      <button type="button" class="btn ghost" onclick={() => (editing = null)}>Cancel</button>
                    </div>
                  </form>
                {:else if editing?.id === entry.id && editing.doing === 'tags' && owner}
                  <form class="tagger" onsubmit={(e) => saveTags(e, entry)}>
                    <p><strong>{entry.title}</strong></p>
                    <div class="chips">
                      {#each draft as t (t)}
                        <span class="chip on"
                          >{t}<button type="button" aria-label="Take off {t}" onclick={() => (draft = draft.filter((x) => x !== t))}
                            >×</button
                          ></span
                        >
                      {/each}
                      {#if !draft.length}<small class="quiet">No tags.</small>{/if}
                    </div>
                    <div class="pair">
                      <input list="library-tags" placeholder="Add a tag" aria-label="Add a tag" maxlength="40" bind:value={newTag}
                        onkeydown={(e) => e.key === 'Enter' && newTag.trim() && addToDraft(e)} />
                      <button type="button" class="btn ghost" onclick={() => addToDraft()}>Add</button>
                    </div>
                    <div class="row-buttons">
                      <button class="btn primary" disabled={busy !== null}>{doing(entry, 'tags') ? 'Saving…' : 'Save tags'}</button>
                      <button type="button" class="btn ghost" onclick={() => (editing = null)}>Cancel</button>
                    </div>
                  </form>
                {:else if editing?.id === entry.id && editing.doing === 'tags'}
                  <div class="tagger">
                    <p><strong>{entry.title}</strong></p>
                    <div class="chips">
                      {#each entry.tags as t (t)}<span class="chip small">{t}</span>{/each}
                      {#if !entry.tags.length}<small class="quiet">No tags yet.</small>{/if}
                    </div>
                    <form class="pair" onsubmit={(e) => addTag(e, entry)}>
                      <input list="library-tags" placeholder="Add a tag, such as Hadestown or SATB" aria-label="Add a tag" maxlength="40"
                        bind:value={newTag} required />
                      <button class="btn primary" disabled={busy !== null}>{doing(entry, 'tags') ? 'Adding…' : 'Add'}</button>
                    </form>
                    {#if entry.tags.length}
                      <form class="removal" onsubmit={(e) => askRemoval(e, entry)}>
                        <p class="quiet">A tag that doesn't fit? Ask the owner to remove it, and say why.</p>
                        <div class="removal-row">
                          <select aria-label="Tag to remove" bind:value={unwanted}>
                            {#each entry.tags as t (t)}<option value={t}>{t}</option>{/each}
                          </select>
                          <input placeholder="Why it should go" aria-label="Why the tag should go" maxlength="300" bind:value={reason} required />
                          <button class="btn ghost" disabled={busy !== null}>{doing(entry, 'removal') ? 'Asking…' : 'Ask to remove'}</button>
                        </div>
                      </form>
                    {/if}
                    <div class="row-buttons">
                      <button type="button" class="btn ghost" onclick={() => (editing = null)}>Done</button>
                    </div>
                  </div>
                {:else}
                  <span class="score-thumb" aria-hidden="true"><i></i><i></i><i></i></span>
                  <button class="open" onclick={() => open(entry)} disabled={busy !== null}>
                    <span class="entry-heading">
                      <strong>{entry.title}</strong>
                      <small class="entry-meta">{doing(entry, 'open') ? 'Opening…' : doing(entry, 'remove') ? 'Removing…' : details(entry)}</small>
                    </span>
                    <span class="tags">
                      {#if entry.tags.length}
                        {#each entry.tags as t (t)}<span class="chip small">{t}</span>{/each}
                      {:else}
                        <span class="untagged">No tags yet</span>
                      {/if}
                    </span>
                    {#if asked[entry.id]}<small class="asked">{asked[entry.id]}</small>{/if}
                  </button>
                  <div class="tools">
                    <button class="btn ghost" onclick={() => edit(entry, 'tags')} disabled={busy !== null}>Add tags</button>
                    <button class="btn ghost" onclick={() => edit(entry, 'rename')} disabled={busy !== null}>Rename</button>
                    <button class="btn ghost" onclick={() => remove(entry)} disabled={busy !== null}>Remove</button>
                  </div>
                {/if}
              </li>
            {/each}
          </ul>
          <datalist id="library-tags">{#each tags as [t] (t)}<option value={t}></option>{/each}</datalist>
        {/if}
        <p class="quiet">
          Opening a score makes its practice tracks afresh.
          {owner
            ? 'Your corrections, new titles and removals reach everyone straight away.'
            : "Corrections saved in the editor, new titles and removals go to the library's owner, and reach everyone once the owner accepts them."}
          {#if hasCode}<button class="link" onclick={forget}>Forget the chorus code on this device</button>{/if}
          {#if owner}
            <span class="owner">Signed in as the owner.</span> <button class="link" onclick={signOut}>Sign out</button>
          {:else if !signingIn}
            <button class="link" onclick={() => (signingIn = true)}>Owner sign-in</button>
          {/if}
        </p>
        {#if !owner}{@render ownerSignIn()}{/if}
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
  .unlock,
  .tagger,
  .removal {
    display: grid;
    gap: 10px;
  }
  .removal-row {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto;
    gap: 8px;
  }
  .unlock label {
    font-size: 14px;
  }
  .pair {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 8px;
  }
  .rename,
  .tagger {
    grid-column: 1 / -1;
  }
  .rename {
    grid-template-columns: minmax(0, 1fr) auto auto;
  }
  .controls {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 8px;
  }
  input,
  select {
    width: 100%;
    padding: 9px 11px;
    border: 1px solid var(--line);
    border-radius: var(--radius-in, 10px);
    background: var(--field, var(--surface-2));
  }
  select {
    width: auto;
  }
  .chips,
  .tags {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .chip {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    border: 1px solid var(--line);
    border-radius: 99px;
    background: var(--field, var(--surface-2));
    font-size: 13px;
    line-height: 1.3;
    cursor: pointer;
  }
  .chip span {
    color: var(--muted);
    font-size: 12px;
  }
  .chip.on {
    border-color: var(--accent);
    box-shadow: inset 0 0 0 1px var(--accent);
  }
  .chip.small {
    padding: 1px 8px;
    font-size: 12px;
    cursor: inherit;
  }
  .chip button {
    padding: 0 2px;
    border: 0;
    background: none;
    color: var(--muted);
    font-size: 15px;
    line-height: 1;
    cursor: pointer;
  }
  .requests {
    display: grid;
    gap: 8px;
    padding: 12px 14px;
    border: 1px solid var(--accent);
    border-radius: var(--radius-in, 10px);
  }
  .requests h3 {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 14px;
  }
  .requests ul {
    display: grid;
    gap: 8px;
    margin: 0;
    padding: 0;
    list-style: none;
  }
  .requests li {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 10px;
    align-items: center;
    font-size: 14px;
  }
  .requests small {
    color: var(--muted);
  }
  .requests .when {
    margin-left: 6px;
    font-size: 12px;
  }
  .shelf {
    display: grid;
    gap: 8px;
    max-height: 520px;
    margin: 0;
    padding: 0;
    overflow-y: auto;
    list-style: none;
  }
  .shelf li {
    display: grid;
    grid-template-columns: 58px minmax(0, 1fr) auto;
    gap: 10px;
    align-items: center;
    padding: 10px 12px;
    border: 1px solid var(--line);
    border-radius: var(--radius-in, 10px);
    background: var(--field, var(--surface-2));
  }
  .score-thumb {
    position: relative;
    display: block;
    width: 58px;
    height: 42px;
    overflow: hidden;
    border: 1px solid var(--line);
    border-radius: var(--radius-in, 6px);
    background: var(--surface);
    flex: none;
  }
  .score-thumb::before {
    content: '';
    position: absolute;
    inset: 11px 5px 9px;
    background: repeating-linear-gradient(to bottom, var(--muted) 0 1px, transparent 1px 4px);
    opacity: .55;
  }
  .score-thumb::after {
    content: '♪';
    position: absolute;
    left: 16px;
    top: 7px;
    color: var(--accent);
    font-size: 24px;
    line-height: 1;
  }
  .score-thumb i {
    position: absolute;
    z-index: 1;
    width: 4px;
    height: 4px;
    border-radius: 50%;
    background: var(--accent);
  }
  .score-thumb i:nth-child(1) { left: 9px; top: 17px; }
  .score-thumb i:nth-child(2) { right: 10px; top: 25px; background: var(--v2); }
  .score-thumb i:nth-child(3) { right: 17px; top: 12px; background: var(--v3); }
  .open {
    display: grid;
    gap: 4px;
    justify-items: start;
    min-width: 0;
    padding: 0;
    border: 0;
    background: none;
    text-align: left;
    cursor: pointer;
  }
  .entry-heading {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 4px 10px;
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
  .entry-meta { white-space: nowrap; }
  .untagged {
    display: inline-flex;
    padding: 1px 8px;
    border: 1px dashed var(--muted);
    border-radius: 99px;
    color: var(--muted);
    font-size: 12px;
    font-style: italic;
  }
  .open .asked {
    color: var(--accent);
  }
  .quiet .link,
  .quiet .owner {
    margin-left: 6px;
  }
  .tools {
    display: flex;
    gap: 6px;
  }
  @media (max-width: 600px) {
    .requests li,
    .removal-row {
      grid-template-columns: 1fr;
    }
    .shelf li { grid-template-columns: 58px minmax(0, 1fr); }
    .shelf li .score-thumb { grid-column: 1; grid-row: 1; }
    .shelf li .open { grid-column: 2; grid-row: 1; }
    .shelf li .tools { grid-column: 2; }
    .tools {
      flex-wrap: wrap;
    }
  }
</style>
