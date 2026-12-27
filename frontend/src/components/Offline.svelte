<script lang="ts">
  // A shared link, opened while no computer that reads scores is on: it needs one, since the
  // shared score is kept with the computers' database. The page asks again every 30 seconds
  // (App.svelte), and at a press.
  import SwitchOn from './SwitchOn.svelte';

  let { retry }: { retry: () => Promise<boolean> } = $props();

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
</script>

<div class="panel offline">
  <div class="panel-head"><h2>Offline</h2></div>
  <div class="panel-body">
    <div class="lede">
      <h1>The score reader is <span>off right now.</span></h1>
      <p>
        Shared scores are kept with the computer that reads scores, which isn't switched on at the moment. This
        one opens as soon as it is back; this page checks by itself every 30 seconds.
      </p>
    </div>
    <div class="row-buttons">
      <button class="btn primary" onclick={check} disabled={checking}>{checking ? 'Checking…' : 'Try again'}</button>
      <SwitchOn wanted="link" />
    </div>
  </div>
</div>
