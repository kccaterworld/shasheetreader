<script lang="ts">
  // "Ask for it to be switched on", beside the notices that the score reader is off: tells the
  // owner over Discord (lib/switchon.ts). Only on a page built with somewhere to ask. Inline, so it
  // sits in a notice's text or a row of buttons.
  import { ask, canAsk, type Asked, type Wanted } from '../lib/switchon';

  let { wanted }: { wanted: Wanted } = $props();

  let asking = $state(false);
  let failed = $state(false);
  let asked = $state<Asked | null>(null);

  async function press() {
    if (asking) return;
    asking = true;
    failed = false;
    try {
      asked = await ask(wanted);
    } catch {
      failed = true;
    } finally {
      asking = false;
    }
  }

  const time = (at: Date) => at.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
</script>

{#if canAsk}
  <span class="switch-on" role="status">
    {#if asked?.sent}
      Asked{asked.at ? ` at ${time(asked.at)}` : ''}: the owner has been sent a message.
    {:else if asked}
      Someone asked{asked.at ? ` at ${time(asked.at)}` : ' a moment ago'}, so the owner already has a message.
    {:else}
      <button class="btn ghost" onclick={press} disabled={asking}
        >{asking ? 'Asking…' : 'Ask for it to be switched on'}</button
      >
      {#if failed}That didn't go through. Try again in a moment.{/if}
    {/if}
  </span>
{/if}

<style>
  .switch-on {
    margin-left: 6px;
    align-self: center; /* level with the buttons beside it, in a row of buttons */
  }
</style>
