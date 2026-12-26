import { mount } from 'svelte';
import '@fontsource/space-grotesk/400.css';
import '@fontsource/space-grotesk/500.css';
import '@fontsource/space-grotesk/700.css';
import '@fontsource/jetbrains-mono/400.css';
import '@fontsource/jetbrains-mono/600.css';
// The other themes' fonts: declared here, fetched by the browser only once a theme uses them.
import '@fontsource/inter/400.css';
import '@fontsource/inter/500.css';
import '@fontsource/inter/600.css';
import '@fontsource/cormorant-garamond/500.css';
import '@fontsource/cormorant-garamond/500-italic.css';
import '@fontsource/cormorant-garamond/600.css';
import '@fontsource/ibm-plex-sans/400.css';
import '@fontsource/ibm-plex-sans/500.css';
import '@fontsource/ibm-plex-sans/600.css';
import '@fontsource/ibm-plex-mono/400.css';
import '@fontsource/ibm-plex-mono/500.css';
import '@fontsource/ibm-plex-mono/600.css';
import '@fontsource-variable/fraunces/opsz.css';
import '@fontsource-variable/fraunces/opsz-italic.css';
import '@fontsource/outfit/400.css';
import '@fontsource/outfit/500.css';
import '@fontsource/outfit/600.css';
import '@fontsource/outfit/700.css';
import './app.css';
import './themes/studio.css';
import './themes/nocturne.css';
import './themes/folio.css';
import './themes/chorus.css';
import './edit.css';
import App from './App.svelte';

// A new version went live while this page was open, and the files it loads only when needed
// (Verovio, when a player opens) went with the old one. Load the page again, once, to pick up
// the new version: the score lives on in the address. A second failure within a minute is a
// real one, and the page says so.
window.addEventListener('vite:preloadError', (event) => {
  try {
    const last = Number(sessionStorage.getItem('reloaded-for-update') ?? 0);
    if (Date.now() - last < 60_000) return;
    sessionStorage.setItem('reloaded-for-update', String(Date.now()));
  } catch {
    return; // no session storage: no way to tell a loop from a fix
  }
  event.preventDefault();
  location.reload();
});

export default mount(App, { target: document.getElementById('app')! });
