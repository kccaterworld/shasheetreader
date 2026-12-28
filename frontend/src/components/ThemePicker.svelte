<script lang="ts">
  import { mode, setMode, THEMES, setTheme, theme } from '../lib/theme.svelte';
</script>

<div class="look-picker">
  <fieldset class="themes">
    <legend class="sr-only">Theme</legend>
  {#each THEMES as t (t.id)}
    <label title={t.name} style="--sw-bg: {t.paper}; --sw-accent: {t.accent}">
      <input type="radio" name="theme" value={t.id} checked={theme.id === t.id} onchange={() => setTheme(t.id)} />
      <span class="sw" aria-hidden="true"></span>
      <span class="sr-only">{t.name}</span>
    </label>
  {/each}
  </fieldset>
  <button class="mode-toggle" type="button" onclick={() => setMode(mode.id === 'dark' ? 'light' : 'dark')}
    aria-label={`Switch to ${mode.id === 'dark' ? 'light' : 'dark'} mode`}
    title={`Switch to ${mode.id === 'dark' ? 'light' : 'dark'} mode`}>
    <span aria-hidden="true">{mode.id === 'dark' ? '☼' : '☾'}</span>
    <span class="sr-only">{mode.id === 'dark' ? 'Light mode' : 'Dark mode'}</span>
  </button>
</div>
