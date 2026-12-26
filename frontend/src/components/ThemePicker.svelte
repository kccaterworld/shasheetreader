<script lang="ts">
  import { THEMES, setTheme, theme } from '../lib/theme.svelte';
</script>

<fieldset class="themes">
  <legend class="sr-only">Look</legend>
  {#each THEMES as t (t.id)}
    <label title={t.name} style="--sw-bg: {t.paper}; --sw-accent: {t.accent}">
      <input type="radio" name="theme" value={t.id} checked={theme.id === t.id} onchange={() => setTheme(t.id)} />
      <span class="sw" aria-hidden="true"></span>
      <span class="sr-only">{t.name}</span>
    </label>
  {/each}
</fieldset>
