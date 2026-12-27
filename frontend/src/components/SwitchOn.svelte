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
      Someone annoyed Kemal {asked.at ? ` at ${time(asked.at)}` : ' a moment ago'}, so they probably already know.
    {:else}
      <button class="btn ghost" onclick={press} disabled={asking}
        >{asking ? 'Pestering…' : 'Bug Kemal to turn it on'}</button
      >
      {#if failed}<br />Something went wrong. Kemal probably got pinged. Text or email them yourself if you really need to.{/if}
    {/if}
  </span>
{/if}

<style>
  .switch-on {
    margin-left: 6px;
    align-self: center; /* level with the buttons beside it, in a row of buttons */
  }
</style>
