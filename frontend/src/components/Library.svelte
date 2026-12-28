<script lang="ts">
  import { onMount } from 'svelte';
  import { ApiError, openFromLibrary, openPending } from '../lib/api';
  import { type Change, type Entry, KIND_NAMES, library, LibraryError, type PendingTag, type TagRequest } from '../lib/library';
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
  type Direction = 'asc' | 'desc';

  let view = $state<'loading' | 'locked' | 'ready' | 'failed'>('loading');
  let entries = $state<Entry[]>([]);
  let requests = $state<TagRequest[]>([]);
  let pendingTags = $state<Record<string, PendingTag[]>>({});
  let changes = $state<Change[]>([]);
  let owner = $state(false);
  let find = $state('');
  let sort = $state<Sort>('changed');
  let direction = $state<Direction>('desc');
  let only = $state<string[]>([]); // tags the list is narrowed to; entries must have all of them
  let excluded = $state<string[]>([]); // tags the list must not contain
  let selected = $state<string[]>([]);
  let bulk = $state<'tags' | 'remove' | null>(null);
  let bulkTag = $state('');
  let bulkReason = $state('');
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
  const tagSuggestions = $derived(
    tags.filter(([tag]) => !newTag.trim() || fold(tag).includes(fold(newTag.trim()))).slice(0, 8),
  );
  const bulkTagSuggestions = $derived(
    tags.filter(([tag]) => !bulkTag.trim() || fold(tag).includes(fold(bulkTag.trim()))).slice(0, 8),
  );
  const shown = $derived.by(() => {
    const words = fold(find.trim()).split(/\s+/).filter(Boolean);
    const found = entries.filter(
      (e) =>
        only.every((tag) => e.tags.includes(tag)) &&
        !excluded.some((tag) => e.tags.includes(tag)) &&
        words.every((w) => fold(`${e.title} ${e.filename} ${e.tags.join(' ')}`).includes(w)),
    );
    const by: Record<Sort, (a: Entry, b: Entry) => number> = {
      changed: (a, b) => a.updated_at.localeCompare(b.updated_at),
      added: (a, b) => a.added_at.localeCompare(b.added_at),
      title: (a, b) => a.title.localeCompare(b.title, undefined, { numeric: true, sensitivity: 'base' }),
    };
    const ordered = found.sort(by[sort]);
    return direction === 'asc' ? ordered : ordered.reverse();
  });
  const titleOf = (id: string) => entries.find((e) => e.id === id)?.title ?? 'a score no longer here';
  const pendingFor = (id: string) => pendingTags[id] ?? [];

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
      pendingTags = listing.pending_tags.reduce<Record<string, PendingTag[]>>((all, tag) => {
        (all[tag.score_id] ??= []).push(tag);
        return all;
      }, {});
      owner = listing.owner;
      only = only.filter((tag) => entries.some((e) => e.tags.includes(tag)));
      excluded = excluded.filter((tag) => entries.some((e) => e.tags.includes(tag)));
      selected = selected.filter((id) => entries.some((e) => e.id === id));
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
    selected = selected.filter((x) => x !== id);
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

  /** Anyone but the owner asks for a tag, with a reason for the owner to review. */
  function addTag(e: SubmitEvent, entry: Entry) {
    e.preventDefault();
    const t = newTag.trim();
    const why = reason.trim();
    if (!t || !why) return;
    void act(entry, 'tags', async () => {
      const r = await library.askTag(entry.id, t, why);
      note(entry, r.already ? `Someone already asked the owner to add “${t}”.` : `Asked the owner to add “${t}”.`);
      if (!r.already) markPending(entry.id, 'add', t);
      newTag = '';
      reason = '';
      editing = null;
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
      if (!r.already) markPending(entry.id, 'remove', t);
      editing = null;
    });
  }

  function toggleSelected(id: string) {
    selected = selected.includes(id) ? selected.filter((x) => x !== id) : [...selected, id];
  }

  function selectShown() {
    selected = selected.length === shown.length ? [] : shown.map((entry) => entry.id);
  }

  function chooseTag(tag: string) {
    newTag = tag;
  }

  function markPending(id: string, kind: PendingTag['kind'], tag: string) {
    const current = pendingFor(id);
    if (!current.some((item) => item.kind === kind && fold(item.tag) === fold(tag))) {
      pendingTags = { ...pendingTags, [id]: [...current, { score_id: id, kind, tag }] };
    }
  }

  function clearPending(id: string, kind: PendingTag['kind'], tag: string) {
    const left = pendingFor(id).filter((item) => item.kind !== kind || fold(item.tag) !== fold(tag));
    pendingTags = { ...pendingTags, [id]: left };
  }

  async function bulkAddTag(e: SubmitEvent) {
    e.preventDefault();
    const tag = bulkTag.trim();
    if (!tag || !selected.length || (!owner && !bulkReason.trim())) return;
    const ids = [...selected];
    busy = { id: 'bulk', doing: 'tags' };
    problem = '';
    try {
      for (const id of ids) {
        const entry = entries.find((x) => x.id === id);
        if (!entry) continue;
        if (owner) replace(await library.setTags(id, [...entry.tags, tag]));
        else {
          const result = await library.askTag(id, tag, bulkReason.trim());
          note(entry, result.already ? `Someone already asked the owner to add “${tag}”.` : `Asked the owner to add “${tag}”.`);
          if (!result.already) markPending(id, 'add', tag);
        }
      }
      selected = [];
      bulkTag = '';
      bulkReason = '';
      bulk = null;
    } catch (e) {
      problem = say(e);
    } finally {
      busy = null;
    }
  }

  async function bulkRemove(e: SubmitEvent) {
    e.preventDefault();
    if (!selected.length || (!owner && !bulkReason.trim())) return;
    if (owner && !confirm(`Remove ${selected.length} selected scores from the chorus library?`)) return;
    const ids = [...selected];
    busy = { id: 'bulk', doing: 'remove' };
    problem = '';
    try {
      for (const id of ids) {
        const entry = entries.find((x) => x.id === id);
        if (!entry) continue;
        const result = await library.remove(id, owner ? undefined : bulkReason.trim());
        if (result.pending) note(entry, 'Asked the owner to remove this score.');
        else drop(id);
      }
      selected = [];
      bulkReason = '';
      bulk = null;
    } catch (e) {
      problem = say(e);
    } finally {
      busy = null;
    }
  }

  async function approve(r: TagRequest) {
    const entry = entries.find((e) => e.id === r.score_id);
    if (!entry) return;
    await act(entry, 'tags', async () => {
      replace(await library.approve(r.id));
      clearPending(r.score_id, r.kind, r.tag);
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
        clearPending(r.score_id, r.kind, r.tag);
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
                    <strong>{r.kind === 'add' ? 'Add' : 'Remove'} the tag “{r.tag}” {r.kind === 'add' ? 'to' : 'from'} {titleOf(r.score_id)}</strong>
                    <small>— {r.reason}</small>
                  </p>
                  <div class="tools">
                    <button class="btn primary" onclick={() => approve(r)} disabled={busy !== null}>{r.kind === 'add' ? 'Add it' : 'Remove it'}</button>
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
              <option value="title">Title</option>
              <option value="added">Recently added</option>
            </select>
            <select bind:value={direction} aria-label="Sort direction">
              <option value="desc">Descending</option>
              <option value="asc">Ascending</option>
            </select>
          </div>
          {#if tags.length}
            <div class="tag-filters" role="group" aria-label="Filter by tags">
              {#each tags as [t, n] (t)}
                <span class="tag-filter-item">
                  <button class={['chip', 'tag-filter', { on: only.includes(t), excluded: excluded.includes(t) }]} aria-pressed={only.includes(t)}
                    onclick={() => {
                      excluded = excluded.filter((x) => x !== t);
                      only = only.includes(t) ? only.filter((x) => x !== t) : [...only, t];
                    }}
                    >{t} <span>{n}</span></button
                  >
                  <button class={['exclude-tag', { on: excluded.includes(t) }]} aria-pressed={excluded.includes(t)}
                    aria-label="Exclude {t}" title="Exclude {t}"
                    onclick={() => {
                      only = only.filter((x) => x !== t);
                      excluded = excluded.includes(t) ? excluded.filter((x) => x !== t) : [...excluded, t];
                    }}>−</button>
                </span>
              {/each}
              {#if only.length || excluded.length}<button class="clear-tags" onclick={() => { only = []; excluded = []; }}>Clear filters</button>{/if}
            </div>
          {/if}
        {/if}
        {#if shown.length}
          <div class="selection-bar">
            <label class="select-all">
              <input type="checkbox" checked={selected.length === shown.length && shown.length > 0} onchange={selectShown} />
              Select all visible
            </label>
            {#if selected.length}<span>{selected.length} selected</span>{/if}
            {#if selected.length}
              <button class="btn ghost" onclick={() => (bulk = 'tags')}>Add tag to selected</button>
              <button class="btn ghost" onclick={() => (bulk = 'remove')}>Remove selected</button>
              <button class="clear-tags" onclick={() => (selected = [])}>Clear selection</button>
            {/if}
          </div>
        {/if}
        {#if bulk === 'tags'}
          <form class="bulk-form" onsubmit={bulkAddTag}>
            <strong>Add a tag to {selected.length} scores</strong>
            <div class="tag-input-row">
              <input placeholder="Choose or type a tag" aria-label="Tag to add to selected scores" maxlength="40" bind:value={bulkTag} required />
              <button class="btn primary" disabled={busy !== null}>Add tag</button>
              <button type="button" class="btn ghost" onclick={() => (bulk = null)}>Cancel</button>
            </div>
            {#if !owner}<input placeholder="Why should this tag be added?" aria-label="Reason for adding this tag to selected scores" maxlength="300" bind:value={bulkReason} required />{/if}
            {#if tags.length}
              <div class="tag-suggestions" aria-label="Existing tags">
                {#each bulkTagSuggestions as [tag, count] (tag)}
                  <button type="button" onclick={() => (bulkTag = tag)}>{tag} <small>{count}</small></button>
                {/each}
              </div>
            {/if}
          </form>
        {:else if bulk === 'remove'}
          <form class="bulk-form" onsubmit={bulkRemove}>
            <strong>Remove {selected.length} selected scores</strong>
            {#if !owner}<input placeholder="Why should these scores go?" aria-label="Reason for removing selected scores" maxlength="300" bind:value={bulkReason} required />{/if}
            <div class="row-buttons">
              <button class="btn primary" disabled={busy !== null}>Remove selected</button>
              <button type="button" class="btn ghost" onclick={() => (bulk = null)}>Cancel</button>
            </div>
          </form>
        {/if}
        {#if problem}<p class="error" role="alert">{problem}</p>{/if}
        {#if !entries.length}
          <p class="quiet">Nothing here yet. Every score read on this page is kept here, to open again later.</p>
        {:else if !shown.length}
          <p class="quiet">No score here matches{find.trim() ? ` “${find.trim()}”` : ''}{only.length ? ` with the tags “${only.join('”, “')}”` : ''}{excluded.length ? ` without the tags “${excluded.join('”, “')}”` : ''}.</p>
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
                      <input placeholder="Choose or type a tag" aria-label="Add a tag" maxlength="40" bind:value={newTag}
                        onkeydown={(e) => e.key === 'Enter' && newTag.trim() && addToDraft(e)} />
                      <button type="button" class="btn ghost" onclick={() => addToDraft()}>Add</button>
                    </div>
                    {#if tags.length}
                      <div class="tag-suggestions" aria-label="Existing tags">
                        {#each tagSuggestions as [tag, count] (tag)}
                          <button type="button" onclick={() => chooseTag(tag)}>{tag} <small>{count}</small></button>
                        {/each}
                      </div>
                    {/if}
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
                      <input placeholder="Choose or type a tag" aria-label="Add a tag" maxlength="40"
                        bind:value={newTag} required />
                      <button class="btn primary" disabled={busy !== null}>{doing(entry, 'tags') ? 'Adding…' : 'Add'}</button>
                    </form>
                    {#if tags.length}
                      <div class="tag-suggestions" aria-label="Existing tags">
                        {#each tagSuggestions as [tag, count] (tag)}
                          <button type="button" onclick={() => chooseTag(tag)}>{tag} <small>{count}</small></button>
                        {/each}
                      </div>
                    {/if}
                    <input placeholder="Why should this tag be added?" aria-label="Reason for adding this tag" maxlength="300" bind:value={reason} required />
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
                  <label class="select-entry">
                    <input type="checkbox" checked={selected.includes(entry.id)} onchange={() => toggleSelected(entry.id)} aria-label="Select {entry.title}" />
                  </label>
                  <span class="score-thumb" aria-hidden="true"><i></i><i></i><i></i></span>
                  <button class="open" onclick={() => open(entry)} disabled={busy !== null}>
                    <span class="entry-heading">
                      <strong>{entry.title}</strong>
                      <small class="entry-meta">{doing(entry, 'open') ? 'Opening…' : doing(entry, 'remove') ? 'Removing…' : details(entry)}</small>
                    </span>
                    <span class="tags">
                      {#if entry.tags.length || pendingFor(entry.id).length}
                        {#each entry.tags as t (t)}<span class="chip small">{t}</span>{/each}
                        {#each pendingFor(entry.id) as pending (pending.kind + pending.tag)}
                          <span class={['chip', 'small', 'pending-tag', pending.kind]} title="Pending tag: {pending.kind === 'add' ? 'add' : 'remove'} {pending.tag}">
                            {pending.tag} <small>pending</small>
                          </span>
                        {/each}
                      {:else}
                        <span class="untagged">No tags yet</span>
                      {/if}
                    </span>
                    {#if asked[entry.id]}<small class="asked">{asked[entry.id]}</small>{/if}
                  </button>
                  <details class="entry-menu">
                    <summary aria-label="Actions for {entry.title}">⋮</summary>
                    <div class="menu-items">
                      <button onclick={() => edit(entry, 'tags')} disabled={busy !== null}>Add tags</button>
                      <button onclick={() => edit(entry, 'rename')} disabled={busy !== null}>Rename</button>
                      <button onclick={() => remove(entry)} disabled={busy !== null}>Remove</button>
                    </div>
                  </details>
                {/if}
              </li>
            {/each}
          </ul>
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
    grid-template-columns: minmax(0, 1fr) auto auto;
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
  .tag-filters {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 7px;
    margin-top: 10px;
    padding: 8px;
    border: 1px solid var(--line);
    border-radius: var(--radius-in, 10px);
    background: var(--field, var(--surface-2));
  }
  .tag-filter-item { display: inline-flex; align-items: stretch; }
  .tag-filter-item .tag-filter { border-radius: 99px 0 0 99px; }
  .exclude-tag {
    width: 25px;
    border: 1px solid transparent;
    border-left: 0;
    border-radius: 0 99px 99px 0;
    background: var(--surface);
    color: var(--muted);
    font-size: 16px;
  }
  .exclude-tag:hover,
  .exclude-tag.on { border-color: #d14343; background: #d14343; color: #fff; }
  .selection-bar,
  .bulk-form {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    margin-top: 12px;
    padding: 10px 12px;
    border: 1px solid var(--line);
    border-radius: var(--radius-in, 10px);
    background: var(--field, var(--surface-2));
  }
  .selection-bar { color: var(--muted); font-size: 13px; }
  .selection-bar > .btn:first-of-type { margin-left: auto; }
  .select-all,
  .select-entry { display: inline-flex; align-items: center; gap: 7px; cursor: pointer; }
  .select-entry { justify-self: center; }
  .select-all input,
  .select-entry input { width: 16px; height: 16px; margin: 0; accent-color: var(--accent); }
  .bulk-form { display: grid; align-items: stretch; }
  .bulk-form strong { color: var(--text); }
  .tag-input-row { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; gap: 8px; }
  .tag-suggestions {
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
    padding: 5px 0 0;
  }
  .tag-suggestions button {
    border: 1px solid var(--line);
    border-radius: 99px;
    padding: 4px 9px;
    background: var(--surface);
    color: var(--text);
    font-size: 12px;
  }
  .tag-suggestions button:hover { border-color: var(--accent); color: var(--accent); }
  .tag-suggestions small { color: var(--muted); }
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
  .tag-filter {
    border-color: transparent;
    background: var(--surface);
    box-shadow: 0 1px 2px color-mix(in srgb, var(--text) 10%, transparent);
  }
  .tag-filter:hover,
  .tag-filter.on { border-color: var(--accent); }
  .tag-filter.on {
    background: var(--accent);
    color: var(--accent-ink, #fff);
    box-shadow: 0 3px 8px color-mix(in srgb, var(--accent) 25%, transparent);
  }
  .tag-filter.on span { color: inherit; opacity: .75; }
  .tag-filter.excluded { border-color: #d14343; color: #d14343; text-decoration: line-through; }
  .clear-tags {
    border: 0;
    background: transparent;
    color: var(--muted);
    font-size: 12px;
    text-decoration: underline;
    text-underline-offset: 3px;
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
    margin: 0;
    padding: 0;
    list-style: none;
  }
  .shelf li {
    display: grid;
    grid-template-columns: 30px 58px minmax(0, 1fr) auto;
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
  .entry-menu { position: relative; justify-self: end; }
  .entry-menu summary {
    display: grid;
    width: 32px;
    height: 32px;
    place-items: center;
    border: 1px solid transparent;
    border-radius: 50%;
    color: var(--muted);
    cursor: pointer;
    font-size: 20px;
    line-height: 1;
    list-style: none;
  }
  .entry-menu summary::-webkit-details-marker { display: none; }
  .entry-menu[open] summary,
  .entry-menu summary:hover { border-color: var(--line); background: var(--surface); color: var(--text); }
  .menu-items {
    position: absolute;
    z-index: 2;
    top: calc(100% + 4px);
    right: 0;
    display: grid;
    min-width: 130px;
    padding: 4px;
    border: 1px solid var(--line);
    border-radius: var(--radius-in, 8px);
    background: var(--surface);
    box-shadow: 0 12px 28px color-mix(in srgb, var(--text) 18%, transparent);
  }
  .menu-items button {
    padding: 8px 10px;
    border: 0;
    border-radius: var(--radius-in, 5px);
    background: none;
    color: var(--text);
    text-align: left;
    white-space: nowrap;
  }
  .menu-items button:hover { background: var(--field, var(--surface-2)); color: var(--accent); }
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
  .pending-tag {
    border-style: dashed;
    border-color: var(--accent);
    background: color-mix(in srgb, var(--accent) 10%, var(--surface));
    color: var(--accent);
  }
  .pending-tag.remove {
    border-color: #d14343;
    background: color-mix(in srgb, #d14343 10%, var(--surface));
    color: #d14343;
    text-decoration: line-through;
  }
  .pending-tag small { color: inherit; font-size: 10px; text-transform: uppercase; letter-spacing: .04em; }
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
    .controls { grid-template-columns: 1fr 1fr; }
    .controls .find { grid-column: 1 / -1; }
    .requests li,
    .removal-row {
      grid-template-columns: 1fr;
    }
    .shelf li { grid-template-columns: 30px 58px minmax(0, 1fr); }
    .shelf li .select-entry { grid-column: 1; grid-row: 1; }
    .shelf li .score-thumb { grid-column: 2; grid-row: 1; }
    .shelf li .open { grid-column: 3; grid-row: 1; }
    .shelf li .entry-menu { grid-column: 3; grid-row: 2; justify-self: end; }
    .tag-input-row { grid-template-columns: 1fr auto; }
    .tag-input-row .btn:last-child { grid-column: 2; }
    .tools {
      flex-wrap: wrap;
    }
  }
</style>
