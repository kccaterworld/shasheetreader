<script lang="ts">
  import { ApiError, share, takeDown } from '../lib/api';

  // A link to this score for the choir. The server keeps the score; this browser keeps the
  // token that takes the link down again, so only whoever made it can stop sharing.
  let {
    jobId,
    link = null,
    title = '',
    open = $bindable(false),
  }: { jobId: string; link?: string | null; title?: string; open?: boolean } = $props();

  const KEY = 'shared-links';
  const tokens = (): Record<string, string> => {
    try {
      return JSON.parse(localStorage.getItem(KEY) ?? '{}') ?? {};
    } catch {
      return {};
    }
  };
  function keep(id: string, token: string | null) {
    const all = tokens();
    if (token) all[id] = token;
    else delete all[id];
    try {
      localStorage.setItem(KEY, JSON.stringify(all));
    } catch {
      /* private browsing: the link still works, it just cannot be taken down from here */
    }
  }

  let dialog: HTMLDialogElement;
  // svelte-ignore state_referenced_locally (the link the page knew of when it opened)
  let id = $state<string | null>(link);
  let days = $state<number | null>(null);
  let busy = $state(false);
  let error = $state('');
  let copied = $state(false);
  let stopping = $state(false);
  let stopped = $state(false);

  const url = $derived(id ? `${location.origin}${location.pathname}#/s/${id}` : '');
  const token = $derived(id ? (tokens()[id] ?? null) : null);
  const canShare = typeof navigator !== 'undefined' && 'share' in navigator;

  $effect(() => {
    if (link !== null && id !== link) id = link;
    if (open && !dialog.open) {
      error = '';
      copied = stopping = stopped = false;
      dialog.showModal();
    } else if (!open && dialog.open) dialog.close();
  });

  async function make() {
    busy = true;
    error = '';
    try {
      const made = await share(jobId);
      if (made.token) keep(made.id, made.token);
      id = made.id;
      days = made.days;
    } catch (e) {
      error = e instanceof ApiError ? e.message : 'The link could not be made.';
    } finally {
      busy = false;
    }
  }

  async function copy(input: HTMLInputElement) {
    try {
      await navigator.clipboard.writeText(url);
    } catch {
      input.select(); // no clipboard (an older browser, or not https): leave it selected
      return;
    }
    copied = true;
    setTimeout(() => (copied = false), 2000);
  }

  async function send() {
    try {
      await navigator.share({ title: title || 'Rehearsal tracks', url });
    } catch {
      /* the user closed the share sheet */
    }
  }

  async function stop() {
    if (!id || !token) return;
    busy = true;
    error = '';
    try {
      await takeDown(id, token);
      keep(id, null);
      id = null;
      stopped = true;
    } catch (e) {
      error = e instanceof ApiError ? e.message : 'The link could not be taken down.';
    } finally {
      busy = false;
      stopping = false;
    }
  }

  const months = (d: number) => (d >= 60 ? `${Math.round(d / 30)} months` : `${Math.round(d)} days`);
  let input = $state<HTMLInputElement>();
</script>

<dialog class="report share" bind:this={dialog} onclose={() => (open = false)}>
  <div class="report-form">
    <h2>Share this score</h2>
    {#if id}
      <p class="lead">
        Anyone with this link can open the score, hear every voice and practise with it, without uploading anything.
      </p>
      <div class="share-link">
        <input bind:this={input} readonly value={url} aria-label="Link to this score" onfocus={(e) => e.currentTarget.select()} />
        <button type="button" class="btn primary" onclick={() => input && copy(input)}>{copied ? 'Copied' : 'Copy link'}</button>
      </div>
      <p class="small">
        Only the score is kept, not the file it was made from{days ? `, until nobody has opened it for ${months(days)}` : ''}.
      </p>
      <div class="buttons">
        {#if token}
          {#if stopping}
            <span class="small confirm">People with the link will no longer be able to open it.</span>
            <button type="button" class="btn ghost" onclick={() => (stopping = false)}>Keep it</button>
            <button type="button" class="btn danger" disabled={busy} onclick={stop}>Stop sharing</button>
          {:else}
            <button type="button" class="btn ghost" onclick={() => (stopping = true)}>Stop sharing…</button>
          {/if}
        {/if}
        {#if !stopping}
          {#if canShare}<button type="button" class="btn ghost" onclick={send}>Send…</button>{/if}
          <button type="button" class="btn ghost" onclick={() => (open = false)}>Done</button>
        {/if}
      </div>
    {:else}
      {#if stopped}
        <p class="sent" role="status">The link no longer works. You can make a new one.</p>
      {/if}
      <p class="lead">
        Make a link for your choir. Anyone with it can open this score, hear every voice and practise with it, without
        uploading anything or waiting for it to be read.
      </p>
      <p class="small">
        Only the score is kept, not the file it was made from. Please share only music you may share: public domain,
        your own arrangement, or with the publisher's permission.
      </p>
      <div class="buttons">
        <button type="button" class="btn ghost" onclick={() => (open = false)}>Cancel</button>
        <button type="button" class="btn primary" disabled={busy} onclick={make}>{busy ? 'Making…' : 'Make a link'}</button>
      </div>
    {/if}
    {#if error}<p class="error" role="alert">{error}</p>{/if}
  </div>
</dialog>
