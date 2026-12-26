<script lang="ts">
  let { onclick }: { onclick?: (e: MouseEvent) => void } = $props();
</script>

<a class="brand" href="#/" aria-label="shasheetreader home" {onclick}>
  <svg class="mark" viewBox="0 0 32 32" aria-hidden="true">
    <rect x="3" y="5" width="26" height="3.2" rx="1.6" fill="var(--v1)" />
    <rect x="3" y="11.3" width="26" height="3.2" rx="1.6" fill="var(--v2)" />
    <rect x="3" y="17.6" width="26" height="3.2" rx="1.6" fill="var(--v3)" />
    <rect x="3" y="23.9" width="26" height="3.2" rx="1.6" fill="var(--v4)" />
    <ellipse cx="12" cy="19" rx="5.6" ry="4.2" transform="rotate(-20 12 19)" fill="var(--mark-ink)" />
    <rect x="16.4" y="3" width="2.2" height="16" rx="1" fill="var(--mark-ink)" />
  </svg>
  <span class="wordmark">ShaSheetReader</span>
  <span class="tagline">Choir Rehearsal, Simplified</span>
</a>
