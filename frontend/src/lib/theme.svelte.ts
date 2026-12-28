// The page's look: one of the four styles in src/themes, switched in place and remembered in
// this browser. index.html applies the saved one before the first paint.

export const THEMES = [
  { id: 'studio', name: 'Studio', paper: '#0a0c0f', accent: '#2ef2b8' },
  { id: 'nocturne', name: 'Nocturne', paper: '#130a0e', accent: '#d6b06a' },
  { id: 'folio', name: 'Folio', paper: '#f0eee9', accent: '#e0412b' },
  { id: 'chorus', name: 'Chorus', paper: '#f7f3ff', accent: '#7c4dff' },
] as const;

export type ThemeId = (typeof THEMES)[number]['id'];
export type Mode = 'light' | 'dark';

const KEY = 'theme';
const MODE_KEY = 'mode';
const known = (id: string | undefined): id is ThemeId => THEMES.some((t) => t.id === id);
const knownMode = (value: string | undefined): value is Mode => value === 'light' || value === 'dark';
const start = document.documentElement.dataset.theme;
const startMode = document.documentElement.dataset.mode;

export const theme = $state<{ id: ThemeId }>({ id: known(start) ? start : 'nocturne' });
export const mode = $state<{ id: Mode }>({ id: knownMode(startMode) ? startMode : 'dark' });

function updateThemeColour() {
  const colour = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim();
  if (colour) document.querySelector('meta[name="theme-color"]')?.setAttribute('content', colour);
}

export function setTheme(id: ThemeId) {
  theme.id = id;
  document.documentElement.dataset.theme = id;
  updateThemeColour();
  try {
    localStorage.setItem(KEY, id);
  } catch {
    // Private browsing may refuse storage; the theme still changes for this visit.
  }
}

export function setMode(id: Mode) {
  mode.id = id;
  document.documentElement.dataset.mode = id;
  updateThemeColour();
  try {
    localStorage.setItem(MODE_KEY, id);
  } catch {
    // Private browsing may refuse storage; the mode still changes for this visit.
  }
}
