// The page's look: one of the four styles in src/themes, switched in place and remembered in
// this browser. index.html applies the saved one before the first paint.

export const THEMES = [
  { id: 'studio', name: 'Studio', paper: '#0a0c0f', accent: '#2ef2b8' },
  { id: 'nocturne', name: 'Nocturne', paper: '#100e0c', accent: '#d6b06a' },
  { id: 'folio', name: 'Folio', paper: '#f3efe6', accent: '#e0412b' },
  { id: 'chorus', name: 'Chorus', paper: '#f7f3ff', accent: '#7c4dff' },
] as const;

export type ThemeId = (typeof THEMES)[number]['id'];

const KEY = 'theme';
const known = (id: string | undefined): id is ThemeId => THEMES.some((t) => t.id === id);
const start = document.documentElement.dataset.theme;

export const theme = $state<{ id: ThemeId }>({ id: known(start) ? start : 'nocturne' });

export function setTheme(id: ThemeId) {
  theme.id = id;
  document.documentElement.dataset.theme = id;
  const colour = THEMES.find((t) => t.id === id)?.paper;
  if (colour) document.querySelector('meta[name="theme-color"]')?.setAttribute('content', colour);
  try {
    localStorage.setItem(KEY, id);
  } catch {
    // Private browsing may refuse storage; the theme still changes for this visit.
  }
}
