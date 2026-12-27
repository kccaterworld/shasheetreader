<script lang="ts">
  import { onMount } from 'svelte';

  // No computer that reads scores is on. Ask again now and then, and at a press.
  let { retry, shared = false }: { retry: () => Promise<boolean>; shared?: boolean } = $props();

  let checking = $state(false);

  async function check() {
    if (checking) return;
    checking = true;
    try {
      await retry();
    } finally {
      checking = false;
    }
  }

  onMount(() => {
    const timer = window.setInterval(check, 30_000);
    return () => window.clearInterval(timer);
  });
</script>

<div class="panel offline">
  <div class="panel-head"><h2>Offline</h2></div>
  <div class="panel-body">
    <div class="lede">
      <h1>The score reader is <span>off right now.</span></h1>
      <p>
        Scores are read on a computer that isn't switched on at the moment.
        {shared ? 'This shared score opens' : 'Uploads work again'} as soon as it is back; this page checks by itself
        every 30 seconds.
      </p>
    </div>
    <div class="row-buttons">
      <button class="btn primary" onclick={check} disabled={checking}>{checking ? 'Checking…' : 'Try again'}</button>
    </div>
  </div>
</div>
