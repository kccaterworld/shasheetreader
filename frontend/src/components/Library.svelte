<script lang="ts">
  import { onMount } from 'svelte';
  import { ApiError, openPending } from '../lib/api';
  import { type Change, type Entry, GRADE_NAMES, GRADES, KIND_NAMES, library, LibraryError, type PendingTag, tagChoices, tagsFrom, type TagRequest } from '../lib/library';
  import type { JobStatus } from '../lib/types';

  // The chorus library (lib/library.ts): every score read on this page, to open again. Opening
  // one reads it again as MusicXML, on the score reader's computer, or here in the browser while
  // it is off, so it opens either way. `kept`: whether scores read on this page now go into the
  // library, for the upload panel to say so; not when it is locked to those with the code.
  //
  // Changes to a score by anyone but the owner, corrections from the editor, a new title, or
  // removing it (saying why), wait for the owner. Tags sort it: anyone else asks for a tag to be
  // added or removed, saying why. The owner, signed in with their code on their own devices,
  // changes scores and tags straight away, and sees and answers what waits.
  //
  // It is a table: title, composer, arranger, when it last changed, its voicing (the tags that
  // name one, such as SATB) and its other tags, sorted by any column. The Tags menu narrows it
  // to scores with a tag (+) or without one (−).
  let { onstarted, kept = $bindable(library.available) }: { onstarted: (status: JobStatus) => void; kept?: boolean } =
    $props();

  type Doing = 'details' | 'remove' | 'tags' | 'removal' | 'change';
  type Sort = 'title' | 'composer' | 'arranger' | 'changed' | 'voicing' | 'reading';
  type Direction = 'asc' | 'desc';
  const COLUMNS: { key: Sort; label: string }[] = [
    { key: 'title', label: 'Title' },
    { key: 'composer', label: 'Composer' },
    { key: 'arranger', label: 'Arranger' },
    { key: 'changed', label: 'Date modified' },
    { key: 'voicing', label: 'Voicing' },
    { key: 'reading', label: 'Reading' },
  ];
  // Tags that say who sings it: SATB, SSA, TTBB, SATB divisi, Solo, Unison, 3-part...
  const VOICING = /^(?:[SATB]{2,8}(?: divisi)?|solo|unison|(?:two|three|four|[2-8])[- ]part)$/i;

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
  let editing = $state<{ id: string; doing: 'details' | 'tags' | 'remove' } | null>(null);
  let title = $state('');
  let composer = $state('');
  let arranger = $state('');
  let tagsOpen = $state(false); // the Tags menu
  let picker = $state<HTMLElement>();
  let tagMenu = $state<HTMLElement>();
  let draft = $state<string[]>([]); // the owner's tags for the score being edited
  let newTag = $state('');
  let asking = $state<string[]>([]); // the tags someone is about to ask for
  let tagCode = $state(''); // the owner's code, typed where tags are asked for: added straight away
  let unwanted = $state(''); // the tag someone asks to have removed
  let reason = $state('');
  let removalReason = $state(''); // apart from `reason`: both tag forms show at once
  let asked = $state<Record<string, string>>({}); // score id -> what became of something asked of the owner
  let hasCode = $state(library.code !== '');
  let signingIn = $state(false);
  let ownerCode = $state('');
  let ownerRefusal = $state('');

  const fold = (s: string) => s.toLocaleLowerCase();
  /** Every tag in use, with how many scores have it, most used first. */
  const tags = $derived(tagChoices(entries));
  const bulkTagSuggestions = $derived(tagChoices(entries, bulkTag));
  const isVoicing = (tag: string) => VOICING.test(tag.trim());
  const voicingOf = (e: Entry) => e.tags.filter(isVoicing).join(', ');
  const otherTags = (e: Entry) => e.tags.filter((t) => !isVoicing(t));
  const shown = $derived.by(() => {
    const words = fold(find.trim()).split(/\s+/).filter(Boolean);
    const found = entries.filter(
      (e) =>
        only.every((tag) => e.tags.includes(tag)) &&
        !excluded.some((tag) => e.tags.includes(tag)) &&
        words.every((w) => fold(`${e.title} ${e.composer ?? ''} ${e.arranger ?? ''} ${e.filename} ${e.tags.join(' ')}`).includes(w)),
    );
    const text = (a: string, b: string) => a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' });
    const key: Record<Sort, (e: Entry) => string> = {
      title: (e) => e.title,
      composer: (e) => e.composer ?? '',
      arranger: (e) => e.arranger ?? '',
      changed: (e) => e.updated_at,
      voicing: voicingOf,
      // Best first: digital, good, fair, poor; unrated last.
      reading: (e) => (e.quality ? String(GRADES.indexOf(e.quality)) : ''),
    };
    // Blanks go last either way, so a column sorted shows what it has first; ties by title.
    const ordered = found.sort((a, b) => {
      const [x, y] = [key[sort](a), key[sort](b)];
      if (!x !== !y) return x ? -1 : 1;
      const by = sort === 'changed' ? x.localeCompare(y) : text(x, y);
      return (direction === 'asc' ? by : -by) || text(a.title, b.title);
    });
    return ordered;
  });

  /** Sort by a column; the same column again turns it round. Dates start newest first. */
  function sortBy(column: Sort) {
    if (sort === column) direction = direction === 'asc' ? 'desc' : 'asc';
    else [sort, direction] = [column, column === 'changed' ? 'desc' : 'asc'];
  }

  function include(t: string) {
    excluded = excluded.filter((x) => x !== t);
    only = only.includes(t) ? only.filter((x) => x !== t) : [...only, t];
  }

  /** Clicking a score's tag toggles the include filter for it. */
  function filterByTag(t: string) {
    include(t);
  }

  function exclude(t: string) {
    only = only.filter((x) => x !== t);
    excluded = excluded.includes(t) ? excluded.filter((x) => x !== t) : [...excluded, t];
  }

  /** "Just now", "Today at 8:30", "Yesterday at 15:20", or the date and time. */
  function when(iso: string): string {
    const at = new Date(iso);
    const ago = Date.now() - at.getTime();
    if (ago < 60_000) return 'Just now';
    const time = at.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
    const day = (d: Date) => d.toDateString();
    const yesterday = new Date(Date.now() - 86_400_000);
    if (day(at) === day(new Date())) return `Today at ${time}`;
    if (day(at) === day(yesterday)) return `Yesterday at ${time}`;
    return at.toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' });
  }
  const titleOf = (id: string) => entries.find((e) => e.id === id)?.title ?? 'a score no longer here';
  const pendingFor = (id: string) => pendingTags[id] ?? [];

  const say = (e: unknown) =>
    e instanceof ApiError ? [e.message, e.notice].filter(Boolean).join(' ') : e instanceof Error ? e.message : String(e);
  const date = (iso: string) => new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
  const about = (e: Entry) =>
    [KIND_NAMES[e.source] ?? e.source, e.corrected ? 'corrected' : '', `added ${date(e.added_at)}`].filter(Boolean).join(' · ');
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
        // The owner's code changed since this tab kept it: carry on without it.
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
    // A score's menu is placed on the window, so the table's scrolling can't cut it off; it
    // follows its row as the page or the table scrolls.
    const follow = () => {
      document.querySelectorAll<HTMLDetailsElement>('details.entry-menu[open]').forEach(placeMenu);
      placeTags();
    };
    addEventListener('scroll', follow, true);
    addEventListener('resize', follow);
    return () => {
      removeEventListener('scroll', follow, true);
      removeEventListener('resize', follow);
    };
  });

  function closeMenus(except?: Element) {
    for (const menu of document.querySelectorAll<HTMLDetailsElement>('details.entry-menu[open]')) {
      if (menu !== except) menu.open = false;
    }
  }

  // Some looks clip what spills out of a panel, so the Tags menu is placed on the window too.
  $effect(() => {
    if (tagsOpen && tagMenu) placeTags();
  });

  function placeTags() {
    const toggle = picker?.querySelector('.tag-toggle')?.getBoundingClientRect();
    if (!tagMenu || !toggle) return;
    const width = Math.max(toggle.width, 240);
    tagMenu.style.top = `${toggle.bottom + 4}px`;
    tagMenu.style.left = `${Math.max(8, Math.min(toggle.right - width, innerWidth - width - 8))}px`;
    tagMenu.style.width = `${width}px`;
    tagMenu.style.maxHeight = `${Math.max(160, Math.min(360, innerHeight - toggle.bottom - 16))}px`;
  }

  /** Put a score's menu under its button, or over it near the bottom of the window. */
  function placeMenu(menu: HTMLDetailsElement) {
    const items = menu.querySelector<HTMLElement>('.menu-items');
    const button = menu.querySelector('summary')?.getBoundingClientRect();
    if (!items || !button) return;
    // Hidden until placed: the toggle event comes a moment after the menu opens.
    if (!menu.open) return void (items.style.visibility = '');
    const below = innerHeight - button.bottom - 8;
    items.style.top = `${below < items.offsetHeight ? button.top - items.offsetHeight - 4 : button.bottom + 4}px`;
    items.style.left = `${Math.max(8, button.right - items.offsetWidth)}px`;
    items.style.visibility = 'visible';
  }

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

  function edit(entry: Entry, what: 'details' | 'tags' | 'remove') {
    editing = { id: entry.id, doing: what };
    title = entry.title;
    composer = entry.composer ?? '';
    arranger = entry.arranger ?? '';
    draft = [...entry.tags];
    newTag = '';
    asking = [];
    tagCode = '';
    unwanted = entry.tags[0] ?? '';
    reason = '';
    removalReason = '';
    problem = '';
  }

  function saveDetails(e: SubmitEvent, entry: Entry) {
    e.preventDefault();
    const clean = (s: string) => s.trim().replace(/\s+/g, ' ');
    const wanted = { title: clean(title), composer: clean(composer), arranger: clean(arranger) };
    if (!wanted.title) return;
    if (wanted.title === entry.title && wanted.composer === (entry.composer ?? '') && wanted.arranger === (entry.arranger ?? '')) {
      return void (editing = null);
    }
    void act(entry, 'details', async () => {
      const r = await library.details(entry.id, wanted);
      if (r.pending) note(entry, 'Sent the new details to the owner, who changes them if they fit.');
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

  /** The tags typed (several between commas), added to a list without those it has already. */
  const joined = (list: string[], text: string) => [
    ...list,
    ...tagsFrom(text).filter((t) => !list.some((x) => fold(x) === fold(t))),
  ];

  function addToDraft(e?: Event) {
    e?.preventDefault();
    draft = joined(draft, newTag);
    newTag = '';
  }

  function addToAsking(e: Event | undefined, entry: Entry) {
    e?.preventDefault();
    asking = joined(asking, newTag).filter((t) => !entry.tags.some((x) => fold(x) === fold(t)));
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

  /** Anyone but the owner asks for tags, with a reason for the owner to review. With the owner's
   * code, they go on at once, and the tab is signed in as the owner from then on. */
  function addTags(e: SubmitEvent, entry: Entry) {
    e.preventDefault();
    addToAsking(undefined, entry); // tags typed and not yet added count
    const tags = asking;
    const code = tagCode.trim();
    const why = reason.trim();
    if (!tags.length || (!code && !why)) return;
    void act(entry, 'tags', async () => {
      if (code) {
        library.ownerCode = code;
        try {
          for (const t of tags) replace((await library.addTag(entry.id, t)).entry);
        } catch (e) {
          if (e instanceof LibraryError && e.needsOwner) library.ownerCode = ''; // not the code
          throw e;
        }
        tagCode = '';
        asking = [];
        note(entry, `Added ${tags.map((t) => `“${t}”`).join(', ')}.`);
        editing = null;
        await load(); // as the owner now
        return;
      }
      const asked: string[] = [];
      const already: string[] = [];
      try {
        for (const t of tags) {
          const r = await library.askTag(entry.id, t, why);
          (r.already ? already : asked).push(t);
          if (!r.already) markPending(entry.id, 'add', t);
        }
      } finally {
        const quoted = (list: string[]) => list.map((t) => `“${t}”`).join(', ');
        const said = [
          asked.length ? `Asked the owner to add ${quoted(asked)}.` : '',
          already.length ? `Someone already asked for ${quoted(already)}.` : '',
        ].filter(Boolean);
        if (said.length) note(entry, said.join(' '));
        asking = asking.filter((t) => !asked.includes(t) && !already.includes(t));
      }
      reason = '';
      editing = null;
    });
  }

  function askRemoval(e: SubmitEvent, entry: Entry) {
    e.preventDefault();
    const t = unwanted;
    const why = removalReason.trim();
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

  /** A suggested tag, clicked: onto the list being made. */
  function chooseTag(tag: string, into: 'draft' | 'asking', entry?: Entry) {
    newTag = tag;
    if (into === 'draft') addToDraft();
    else if (entry) addToAsking(undefined, entry);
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
    if (c.kind === 'remove') return `Remove ${title}`;
    const [composer, arranger] = [c.composer ?? null, c.arranger ?? null];
    if (composer === null && arranger === null) return `Rename ${title} to “${c.title}”`;
    const said = (name: string, value: string | null) => (value === null ? '' : value ? `${name} “${value}”` : `no ${name}`);
    return `New details for ${title}: ${[said('title', c.title), said('composer', composer), said('arranger', arranger)].filter(Boolean).join(', ')}`;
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

<svelte:window
  onclick={(e) => {
    if (tagsOpen && picker && !picker.contains(e.target as Node)) tagsOpen = false;
    // A click closes every score's menu, a choice in one included, but the one whose button it was.
    closeMenus((e.target as Element).closest?.('.entry-menu summary')?.parentElement ?? undefined);
  }}
  onkeydown={(e) => {
    if (e.key === 'Escape') {
      tagsOpen = false;
      closeMenus();
    }
  }}
/>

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
      <h2 id="library-title">Score library</h2>
      {#if view === 'ready'}<span class="badge">{entries.length}</span>{/if}
      <p>Some scores, especially hand scanned ones, have serious errors. If you see one, please correct it or report it.</p>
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
          <div class="find-row">
            <input class="find" type="search" placeholder="Search by keyword, title, composer or arranger"
              aria-label="Search the library" bind:value={find} />
            {#if tags.length}
              <div class="tag-picker" bind:this={picker}>
                <button class={['tag-toggle', { on: only.length || excluded.length }]} aria-haspopup="true" aria-expanded={tagsOpen}
                  onclick={() => (tagsOpen = !tagsOpen)}>
                  <span>Tags{only.length + excluded.length ? ` · ${only.length + excluded.length}` : ''}</span><span class="caret" aria-hidden="true">▼</span>
                </button>
                {#if tagsOpen}
                  <div class="tag-menu" role="group" aria-label="Filter by tags" bind:this={tagMenu}>
                    {#each tags as [t, n] (t)}
                      <div class={['tag-option', { on: only.includes(t), off: excluded.includes(t) }]}>
                        <span class="tag-name">{t} <small>{n}</small></span>
                        <button class="plus" aria-pressed={only.includes(t)} aria-label="Only scores tagged {t}" title="Only scores tagged {t}"
                          onclick={() => include(t)}>+</button>
                        <button class="minus" aria-pressed={excluded.includes(t)} aria-label="Hide scores tagged {t}" title="Hide scores tagged {t}"
                          onclick={() => exclude(t)}>−</button>
                      </div>
                    {/each}
                  </div>
                {/if}
              </div>
            {/if}
          </div>
          {#if only.length || excluded.length}
            <div class="filters" aria-label="Tag filters">
              {#each only as t (t)}
                <span class="filter-group">
                  <button class="chip small filter" onclick={() => include(t)} aria-label="Stop showing only {t}">+ {t} <span aria-hidden="true">×</span></button>
                  <button class="filter-opposite off" onclick={() => exclude(t)} aria-label="Hide scores tagged {t}" title="Hide scores tagged {t}">−</button>
                </span>
              {/each}
              {#each excluded as t (t)}
                <span class="filter-group off">
                  <button class="chip small filter off" onclick={() => exclude(t)} aria-label="Stop hiding {t}">− {t} <span aria-hidden="true">×</span></button>
                  <button class="filter-opposite on" onclick={() => include(t)} aria-label="Only show scores tagged {t}" title="Only show scores tagged {t}">+</button>
                </span>
              {/each}
              <button class="clear-tags" onclick={() => { only = []; excluded = []; }}>Clear filters</button>
            </div>
          {/if}
        {/if}
        {#if selected.length}
          <div class="selection-bar">
            <span>{selected.length} selected</span>
            <button class="btn ghost" onclick={() => (bulk = 'tags')}>{owner ? 'Add a tag' : 'Ask for a tag'}</button>
            <button class="btn ghost" onclick={() => (bulk = 'remove')}>Remove</button>
            <button class="clear-tags" onclick={() => { selected = []; bulk = null; }}>Clear selection</button>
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
          <div class="table-wrap">
            <table class="shelf">
              <thead>
                <tr>
                  <th class="pick">
                    <input type="checkbox" aria-label="Select every score shown" checked={selected.length === shown.length}
                      indeterminate={selected.length > 0 && selected.length < shown.length} onchange={selectShown} />
                  </th>
                  {#each COLUMNS as column (column.key)}
                    <th class="col-{column.key}" aria-sort={sort === column.key ? (direction === 'asc' ? 'ascending' : 'descending') : 'none'}>
                      <button class={['sort', { on: sort === column.key }]} onclick={() => sortBy(column.key)}>
                        {column.label}<span class="arrow" aria-hidden="true">{sort === column.key && direction === 'asc' ? '▲' : '▼'}</span>
                      </button>
                    </th>
                  {/each}
                  <th class="col-tags">Tags</th>
                  <th class="col-menu"><span class="hidden-label">Actions</span></th>
                </tr>
              </thead>
              <tbody>
                {#each shown as entry (entry.id)}
                  <tr class={{ picked: selected.includes(entry.id) }}>
                    <td class="pick">
                      <input type="checkbox" checked={selected.includes(entry.id)} onchange={() => toggleSelected(entry.id)} aria-label="Select {entry.title}" />
                    </td>
                    <td class="col-title">
                      <a class="open" href={`#/library/${entry.id}`} title="Open: {entry.title}, ({about(entry)})">{entry.title}</a>
                      {#if doing(entry, 'remove')}
                        <small class="state">Removing…</small>
                      {/if}
                      {#if asked[entry.id]}<small class="asked">{asked[entry.id]}</small>{/if}
                    </td>
                    <td class="col-composer">{entry.composer}</td>
                    <td class="col-arranger">{entry.arranger}</td>
                    <td class="col-changed" title={new Date(entry.updated_at).toLocaleString()}>{when(entry.updated_at)}</td>
                    <td class="col-voicing">{voicingOf(entry)}</td>
                    <td class="col-reading">
                      {#if entry.quality}
                        <span class="grade {entry.quality}" title={entry.quality_note}>{GRADE_NAMES[entry.quality]}</span>
                        <span class="hidden-label">: {entry.quality_note}</span>
                      {/if}
                    </td>
                    <td class="col-tags">
                      <span class="tags">
                        {#each otherTags(entry) as t (t)}
                          <button type="button" class={['chip', 'small', 'tag-chip', { on: only.includes(t) }]}
                            onclick={() => filterByTag(t)} aria-label="Click to filter scores tagged {t}" title="Click to filter scores tagged {t}">{t}</button>
                        {/each}
                        {#each pendingFor(entry.id) as pending (pending.kind + pending.tag)}
                          <span class={['chip', 'small', 'pending-tag', pending.kind]} title="Waiting for the owner: {pending.kind === 'add' ? 'add' : 'remove'} {pending.tag}">
                            {pending.tag} <small>pending</small>
                          </span>
                        {/each}
                      </span>
                    </td>
                    <td class="col-menu">
                      <details class="entry-menu" ontoggle={(e) => placeMenu(e.currentTarget)}>
                        <summary aria-label="Actions for {entry.title}">⋮</summary>
                        <div class="menu-items">
                          <button onclick={() => edit(entry, 'tags')} disabled={busy !== null}>{owner ? 'Edit tags' : 'Ask for tags'}</button>
                          <button onclick={() => edit(entry, 'details')} disabled={busy !== null}>Edit details</button>
                          <button onclick={() => remove(entry)} disabled={busy !== null}>Remove</button>
                        </div>
                      </details>
                    </td>
                  </tr>
                  {#if editing?.id === entry.id}
                    <tr class="editing">
                      <td colspan="10">
                        {#if editing.doing === 'details'}
                          <form class="details-form" onsubmit={(e) => saveDetails(e, entry)}>
                            <label>Title <input bind:value={title} maxlength="300" required /></label>
                            <label>Composer <input bind:value={composer} maxlength="200" placeholder="Not known" /></label>
                            <label>Arranger <input bind:value={arranger} maxlength="200" placeholder="None, or not known" /></label>
                            <div class="row-buttons">
                              <button class="btn primary" disabled={busy !== null}>{doing(entry, 'details') ? 'Saving…' : owner ? 'Save' : 'Send to the owner'}</button>
                              <button type="button" class="btn ghost" onclick={() => (editing = null)}>Cancel</button>
                            </div>
                          </form>
                        {:else if editing.doing === 'remove'}
                          <form class="tagger" onsubmit={(e) => askToRemove(e, entry)}>
                            <p>Ask the owner to remove <strong>{entry.title}</strong> from the library, and say why.</p>
                            <input placeholder="Why it should go" aria-label="Why the score should go" maxlength="300" bind:value={reason} required />
                            <div class="row-buttons">
                              <button class="btn primary" disabled={busy !== null}>{doing(entry, 'remove') ? 'Asking…' : 'Ask to remove'}</button>
                              <button type="button" class="btn ghost" onclick={() => (editing = null)}>Cancel</button>
                            </div>
                          </form>
                        {:else if owner}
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
                              <input placeholder="Choose or type tags, between commas" aria-label="Add tags" maxlength="300" bind:value={newTag}
                                onkeydown={(e) => e.key === 'Enter' && newTag.trim() && addToDraft(e)} />
                              <button type="button" class="btn ghost" onclick={() => addToDraft()}>Add</button>
                            </div>
                            {#if tagChoices(entries, newTag, draft).length}
                              <div class="tag-suggestions" aria-label="Existing tags">
                                {#each tagChoices(entries, newTag, draft) as [tag, count] (tag)}
                                  <button type="button" onclick={() => chooseTag(tag, 'draft')}>{tag} <small>{count}</small></button>
                                {/each}
                              </div>
                            {/if}
                            <div class="row-buttons">
                              <button class="btn primary" disabled={busy !== null}>{doing(entry, 'tags') ? 'Saving…' : 'Save tags'}</button>
                              <button type="button" class="btn ghost" onclick={() => (editing = null)}>Cancel</button>
                            </div>
                          </form>
                        {:else}
                          <div class="tagger">
                            <p><strong>{entry.title}</strong></p>
                            <div class="chips">
                              {#each entry.tags as t (t)}<span class="chip small">{t}</span>{/each}
                              {#if !entry.tags.length}<small class="quiet">No tags yet.</small>{/if}
                            </div>
                            <form class="tagger" onsubmit={(e) => addTags(e, entry)}>
                              <p class="quiet">Tags it should have? Ask the owner to add them, and say why.</p>
                              {#if asking.length}
                                <div class="chips">
                                  {#each asking as t (t)}
                                    <span class="chip on"
                                      >{t}<button type="button" aria-label="Don't ask for {t}" onclick={() => (asking = asking.filter((x) => x !== t))}
                                        >×</button
                                      ></span
                                    >
                                  {/each}
                                </div>
                              {/if}
                              <div class="pair">
                                <input placeholder="Choose or type tags, between commas" aria-label="Tags to ask for" maxlength="300" bind:value={newTag}
                                  required={!asking.length} onkeydown={(e) => e.key === 'Enter' && newTag.trim() && addToAsking(e, entry)} />
                                <button type="button" class="btn ghost" onclick={() => addToAsking(undefined, entry)}>Add</button>
                              </div>
                              {#if tagChoices(entries, newTag, [...entry.tags, ...asking]).length}
                                <div class="tag-suggestions" aria-label="Existing tags">
                                  {#each tagChoices(entries, newTag, [...entry.tags, ...asking]) as [tag, count] (tag)}
                                    <button type="button" onclick={() => chooseTag(tag, 'asking', entry)}>{tag} <small>{count}</small></button>
                                  {/each}
                                </div>
                              {/if}
                              <input placeholder="Why should they be added?" aria-label="Reason for adding these tags" maxlength="300" bind:value={reason}
                                required={!tagCode.trim()} />
                              <input type="password" autocomplete="off" placeholder="The owner's code, to add them now (optional)"
                                aria-label="The owner's code, to add the tags without asking" bind:value={tagCode} />
                              <div class="row-buttons">
                                <button class="btn primary" disabled={busy !== null}
                                  >{doing(entry, 'tags') ? (tagCode.trim() ? 'Adding…' : 'Asking…') : tagCode.trim() ? 'Add tags' : 'Ask to add'}</button
                                >
                              </div>
                            </form>
                            {#if entry.tags.length}
                              <form class="removal" onsubmit={(e) => askRemoval(e, entry)}>
                                <p class="quiet">A tag that doesn't fit? Ask the owner to remove it, and say why.</p>
                                <div class="removal-row">
                                  <select aria-label="Tag to remove" bind:value={unwanted}>
                                    {#each entry.tags as t (t)}<option value={t}>{t}</option>{/each}
                                  </select>
                                  <input placeholder="Why it should go" aria-label="Why the tag should go" maxlength="300" bind:value={removalReason} required />
                                  <button class="btn ghost" disabled={busy !== null}>{doing(entry, 'removal') ? 'Asking…' : 'Ask to remove'}</button>
                                </div>
                              </form>
                            {/if}
                            <div class="row-buttons">
                              <button type="button" class="btn ghost" onclick={() => (editing = null)}>Done</button>
                            </div>
                          </div>
                        {/if}
                      </td>
                    </tr>
                  {/if}
                {/each}
              </tbody>
            </table>
          </div>
        {/if}
        <p class="quiet">
          Reading says how well a score was likely read: Digital came from notation software, so
          nothing was misread; Good is a typeset PDF, whose notes are usually right but whose words
          need checking; Fair is a scan; Poor is a low-resolution scan or a video, with many
          mistakes likely. Hover over a grade to see why.
        </p>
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
  input[type='checkbox'] {
    width: 16px;
    height: 16px;
    margin: 0;
    padding: 0;
    accent-color: var(--accent);
    cursor: pointer;
  }

  /* Search, and the Tags menu beside it. */
  .find-row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 10px;
    align-items: stretch;
  }
  .tag-picker {
    position: relative;
  }
  .tag-toggle {
    display: flex;
    height: 100%;
    min-width: 170px;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 0 0 0 12px;
    border: 1px solid var(--line);
    border-radius: var(--radius-in, 10px);
    background: var(--field, var(--surface-2));
    color: var(--muted);
    cursor: pointer;
  }
  .tag-toggle.on {
    border-color: var(--accent);
    color: var(--text);
  }
  .tag-toggle .caret {
    display: grid;
    align-self: stretch;
    width: 36px;
    place-items: center;
    border-left: 1px solid var(--line);
    font-size: 12px;
    color: var(--text);
  }
  .tag-toggle[aria-expanded='true'] .caret {
    background: var(--surface);
  }
  .tag-menu {
    position: fixed; /* placed by placeTags */
    z-index: 20;
    overflow-y: auto;
    padding: 4px;
    border: 1px solid var(--line);
    border-radius: var(--radius-in, 10px);
    background: var(--surface);
    box-shadow: 0 14px 32px color-mix(in srgb, var(--text) 20%, transparent);
  }
  .tag-option {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 30px 30px;
    gap: 3px;
    align-items: center;
    padding: 2px 2px 2px 9px;
    border-radius: var(--radius-in, 6px);
  }
  .tag-option:hover {
    background: var(--field, var(--surface-2));
  }
  .tag-name {
    overflow: hidden;
    font-size: 14px;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .tag-name small {
    margin-left: 4px;
    color: var(--muted);
    font-size: 12px;
  }
  .tag-option.on .tag-name {
    color: var(--accent);
    font-weight: 600;
  }
  .tag-option.off .tag-name {
    color: var(--muted);
    text-decoration: line-through;
  }
  .tag-option button {
    height: 28px;
    border: 1px solid var(--line);
    border-radius: var(--radius-in, 6px);
    background: var(--surface);
    color: var(--text);
    font-size: 16px;
    line-height: 1;
    cursor: pointer;
  }
  .tag-option .plus:hover,
  .tag-option .plus[aria-pressed='true'] {
    border-color: var(--accent);
    background: var(--accent);
    color: var(--accent-ink, #fff);
  }
  .tag-option .minus:hover,
  .tag-option .minus[aria-pressed='true'] {
    border-color: #d14343;
    background: #d14343;
    color: #fff;
  }
  .filters {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    margin-top: 8px;
  }
  .filter-group {
    display: inline-flex;
    align-items: center;
    overflow: hidden;
    border: 1px solid var(--accent);
    border-radius: 99px;
    background: var(--field, var(--surface-2));
  }
  .chip.filter {
    border: 0;
    border-radius: 0;
    background: transparent;
    color: var(--accent);
    cursor: pointer;
  }
  .chip.filter.off {
    border-color: transparent;
    color: #d14343;
  }
  .filter-group.off {
    border-color: #d14343;
  }
  .chip.filter span {
    color: inherit;
  }
  .filter-opposite {
    width: 27px;
    height: 26px;
    padding: 0;
    border: 0;
    border-left: 1px solid color-mix(in srgb, var(--accent) 45%, transparent);
    border-radius: 0;
    background: transparent;
    color: var(--muted);
    font-size: 15px;
    line-height: 1;
    cursor: pointer;
  }
  .filter-opposite:hover,
  .filter-opposite:focus-visible {
    border-color: var(--accent);
    color: var(--accent);
  }
  .filter-opposite.off:hover,
  .filter-opposite.off:focus-visible {
    border-color: #d14343;
    color: #d14343;
  }
  .filter-group.off .filter-opposite {
    border-left-color: color-mix(in srgb, #d14343 45%, transparent);
  }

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
  .selection-bar {
    color: var(--muted);
    font-size: 13px;
  }
  .bulk-form {
    display: grid;
    align-items: stretch;
  }
  .bulk-form strong {
    color: var(--text);
  }
  .tag-input-row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto auto;
    gap: 8px;
  }

  /* The table. */
  .table-wrap {
    margin-top: 12px;
    overflow-x: auto;
  }
  .shelf {
    width: 100%;
    min-width: 760px;
    border-collapse: collapse;
    font-size: 14px;
  }
  .shelf th,
  .shelf td {
    padding: 7px 8px;
    border-bottom: 1px solid var(--line);
    text-align: left;
    vertical-align: top;
  }
  .shelf td + td,
  .shelf th + th {
    border-left: 1px solid var(--line);
  }
  .shelf thead th {
    position: sticky;
    top: 0;
    z-index: 1;
    background: var(--surface);
    font-size: 13px;
    font-weight: 600;
    white-space: nowrap;
  }
  .shelf .pick {
    width: 32px;
    text-align: center;
    vertical-align: middle;
  }
  .shelf td.pick {
    vertical-align: top;
    padding-top: 9px;
  }
  .col-title {
    width: 27%;
  }
  .col-composer,
  .col-arranger {
    width: 13%;
  }
  .col-tags {
    width: 19%;
  }
  /* As narrow as their headings, whatever the rows shown: a long date or voicing wraps rather
     than widen the column, so Tags keeps the same room with or without a filter. */
  .col-changed,
  .col-voicing {
    width: 1%;
  }
  .col-reading {
    width: 1%;
    white-space: nowrap;
  }
  /* How well a score was likely read: a dot coloured by grade, and its name. */
  .grade {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    cursor: help;
  }
  .grade::before {
    content: '';
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--grade);
  }
  .grade.digital {
    --grade: #3b82c4;
  }
  .grade.good {
    --grade: #2e9d5b;
  }
  .grade.fair {
    --grade: #d39b21;
  }
  .grade.poor {
    --grade: var(--danger, #d14343);
  }
  .col-menu {
    width: 40px;
  }
  .shelf tbody tr:hover > td,
  .shelf tr.picked > td {
    background: color-mix(in srgb, var(--accent) 6%, transparent);
  }
  .sort {
    display: flex;
    width: 100%;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 0;
    border: 0;
    background: none;
    color: inherit;
    font: inherit;
    cursor: pointer;
  }
  .sort .arrow {
    color: var(--muted);
    font-size: 10px;
    opacity: 0.45;
  }
  .sort:hover .arrow,
  .sort.on .arrow {
    color: var(--accent);
    opacity: 1;
  }
  .sort.on {
    color: var(--accent);
  }
  .hidden-label {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
  .open {
    display: block;
    padding: 0;
    border: 0;
    background: none;
    color: var(--text);
    font: 600 14px/1.35 var(--ui-font);
    text-align: left;
    overflow-wrap: anywhere;
    cursor: pointer;
  }
  .open:hover:not(:disabled) {
    color: var(--accent);
    text-decoration: underline;
    text-underline-offset: 3px;
  }
  .open:disabled {
    cursor: default;
  }
  .col-title small {
    display: block;
    margin-top: 2px;
    font-size: 12px;
    color: var(--muted);
  }
  .col-title .asked {
    color: var(--accent);
  }
  .chips,
  .tags {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
  }
  .shelf tr.editing > td {
    padding: 12px 14px 14px 48px;
    background: var(--field, var(--surface-2));
  }
  .details-form {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 10px;
    align-items: end;
  }
  .details-form label {
    display: grid;
    gap: 4px;
    color: var(--muted);
    font-size: 12px;
  }
  .details-form .row-buttons {
    grid-column: 1 / -1;
  }

  .tag-suggestions {
    display: flex;
    flex-wrap: wrap;
    gap: 5px;
    padding: 5px 0 0;
    max-height: 7.5em; /* every tag is offered: past a few rows, they scroll */
    overflow-y: auto;
  }
  .tag-suggestions button {
    border: 1px solid var(--line);
    border-radius: 99px;
    padding: 4px 9px;
    background: var(--surface);
    color: var(--text);
    font-size: 12px;
  }
  .tag-suggestions button:hover {
    border-color: var(--accent);
    color: var(--accent);
  }
  .tag-suggestions small {
    color: var(--muted);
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
  }
  .tag-chip {
    color: var(--text);
    cursor: pointer;
  }
  .tag-chip:hover,
  .tag-chip:focus-visible {
    border-color: var(--accent);
    color: var(--accent);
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
  .clear-tags {
    border: 0;
    background: transparent;
    color: var(--muted);
    font-size: 12px;
    text-decoration: underline;
    text-underline-offset: 3px;
    cursor: pointer;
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
  .pending-tag small {
    color: inherit;
    font-size: 10px;
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }

  .entry-menu summary {
    display: grid;
    width: 28px;
    height: 28px;
    place-items: center;
    border: 1px solid transparent;
    border-radius: 50%;
    color: var(--muted);
    cursor: pointer;
    font-size: 18px;
    line-height: 1;
    list-style: none;
  }
  .entry-menu summary::-webkit-details-marker {
    display: none;
  }
  .entry-menu[open] summary,
  .entry-menu summary:hover {
    border-color: var(--line);
    background: var(--surface);
    color: var(--text);
  }
  .menu-items {
    position: fixed; /* placed by placeMenu */
    z-index: 20;
    visibility: hidden;
    display: grid;
    min-width: 140px;
    padding: 4px;
    border: 1px solid var(--line);
    border-radius: var(--radius-in, 8px);
    background: var(--surface);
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
  .menu-items button:hover {
    background: var(--field, var(--surface-2));
    color: var(--accent);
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
  .quiet {
    font-size: 13px;
    line-height: 1.5;
    color: var(--muted);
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
    .find-row {
      grid-template-columns: 1fr;
    }
    .tag-toggle {
      height: 40px;
    }
    .details-form,
    .requests li,
    .removal-row {
      grid-template-columns: 1fr;
    }
    .shelf tr.editing > td {
      padding-left: 14px;
    }
    .tag-input-row {
      grid-template-columns: 1fr auto;
    }
    .tag-input-row .btn:last-child {
      grid-column: 2;
    }
    .tools {
      flex-wrap: wrap;
    }
  }
</style>
