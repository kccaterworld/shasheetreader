// The API's shapes, as src/shasheetreader/web/app.py and summary.py send them.

export type JobState = 'queued' | 'running' | 'done' | 'failed' | 'cancelled';
export type Stage = 'finding_pages' | 'rendering' | 'recognizing' | 'analyzing' | 'exporting';
export type Order = 'performed' | 'written';
export type Source = 'pdf' | 'video' | 'musicxml' | 'midi' | 'shared'; // what was uploaded, or a link

/** How well a score was likely read (src/shasheetreader/omr/quality.py), and why. */
export type Grade = 'digital' | 'good' | 'fair' | 'poor';
export interface Quality {
  grade: Grade;
  note: string;
}

export interface JobStatus {
  id: string;
  filename: string;
  state: JobState;
  stage: Stage | null;
  position: number; // 1 = next to run; 0 = not waiting
  source: Source;
  pages: { done: number; total: number | null };
  // Only for a video upload: seconds of it watched, then its pages sharpened for reading.
  video: { watched: number; total: number | null; sharpened: { done: number; total: number } | null } | null;
  seconds_per_page: number | null; // this score's pace so far, once a page is read
  error: string | null;
  report: { state: 'sending' | 'sent' | 'not_sent'; notice: string | null } | null;
  sharing: boolean; // the server can make shared links
  link: string | null; // this score's shared link: the one it came from, or one made of it
}

export interface ShareMade {
  id: string;
  token: string | null; // takes the link down; null when it was made before
  days: number; // kept until nobody has opened it for this long
}

export interface Voice {
  index: number;
  id: string;
  name: string;
  part: string;
  staves: number[];
  divisi_of: string | null;
  method: string;
  confidence: number | null;
  notes: number;
  files: { isolated: string; predominant: string };
  mix: { volume: number; pan: number };
}

export interface Measure {
  index: number;
  number: number;
  start: number; // quarter notes, written order
  length: number;
  beats: number;
  beat_type: number;
  pickup: boolean;
}

export interface Note {
  voice: number;
  onset: number; // quarter notes, written order
  duration: number;
  sound: number; // how long it rings from this attack; 0 for a tie continuation or grace note
  pitch: number; // MIDI
  staff: number;
  measure: number;
  lyric?: string;
  tied?: boolean;
}

export interface Warning {
  kind: string;
  tag: string;
  severity: 'warn' | 'info';
  message: string;
  measures: number[];
  voice: number | null;
}

export interface Player {
  title: string;
  composer: string;
  filename: string;
  tempo: { bpm: number; source: string };
  parts: { id: string; name: string; kind: string; staves: number[] }[];
  staves: { id: string; part: string }[];
  measures: Measure[];
  performed: { measure: number; start: number; pass: number }[];
  voices: Voice[];
  featured: number | null;
  notes: Note[];
  warnings: Warning[];
  downloads: { zip: string; files: number };
  pages: number | null;
  quality?: Quality; // how well it was likely read, for the chorus library (older servers: none)
}

export interface ReportResult {
  sent: boolean;
  notice: string | null;
  report_id: string | null;
}

export interface Channel {
  volume: number; // 1 = the featured level
  pan: number; // -1 left .. 1 right
  mute: boolean;
  solo: boolean;
}

// Practice, in the player (components/Practice.svelte).

/** Bars to loop, by index into Player.measures. */
export interface Loop {
  first: number;
  last: number;
  on: boolean;
}

/** What a singer hears during a take: everyone, the other voices, or the click alone. */
export type TakeMode = 'all' | 'others' | 'click';

/** A pitch-check mark on a note of the score. */
export type PitchMark = 'good' | 'sharp' | 'flat' | 'missed';
