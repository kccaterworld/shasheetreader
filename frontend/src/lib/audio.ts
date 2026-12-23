// Web Audio playback: a lookahead scheduler over a Timeline (spec §9.2 player).
//
// Notes are scheduled a little ahead of the audio clock, so timing is sample-accurate even
// when the page is busy. Position is quarter notes on the timeline; it is negative during
// the count-in. Each voice has its own channel (gain, pan, level meter), like the MIDI files.

import type { Timeline } from './timeline';

const LOOKAHEAD_S = 0.15;
const TICK_MS = 25;

export interface VoiceLevel {
  gain: number; // already includes mute/solo
  pan: number;
}

interface Strip {
  gain: GainNode;
  pan: StereoPannerNode;
  meter: AnalyserNode;
  buffer: Float32Array<ArrayBuffer>;
}

export class Engine {
  private ctx: AudioContext | null = null;
  private master!: GainNode;
  private strips: Strip[] = [];
  private mix: VoiceLevel[] = []; // kept until the audio context exists (after a user gesture)
  private clickBus!: GainNode;
  private sources = new Set<AudioScheduledSourceNode>();
  private timer: number | null = null;

  private timeline: Timeline | null = null;
  private bpm = 100;
  private anchorTime = 0; // audio clock at anchorQ
  private anchorQ = 0;
  private nextNote = 0; // index into timeline.notes
  private nextClick = 0;
  private countInClicks: number[] = []; // still to schedule
  private countFrom: number | null = null; // where the count-in began, for the on-screen count
  private parkedQ = 0; // position while stopped

  playing = false;
  metronome = false;
  onEnd: (() => void) | null = null;

  private voices: number;

  constructor(voices: number) {
    this.voices = voices;
  }

  private ensure(): AudioContext {
    if (this.ctx) return this.ctx;
    const ctx = new AudioContext({ latencyHint: 'interactive' });
    this.master = ctx.createGain();
    this.master.gain.value = 0.8;
    const limiter = ctx.createDynamicsCompressor(); // eight voices at once must not clip
    limiter.threshold.value = -10;
    limiter.ratio.value = 8;
    this.master.connect(limiter).connect(ctx.destination);
    this.clickBus = ctx.createGain();
    this.clickBus.gain.value = 0.5;
    this.clickBus.connect(this.master);
    for (let i = 0; i < this.voices; i++) {
      const gain = ctx.createGain();
      const pan = ctx.createStereoPanner();
      const meter = ctx.createAnalyser();
      meter.fftSize = 512;
      gain.gain.value = this.mix[i]?.gain ?? 1;
      pan.pan.value = this.mix[i]?.pan ?? 0;
      gain.connect(pan).connect(this.master);
      gain.connect(meter);
      this.strips.push({ gain, pan, meter, buffer: new Float32Array(meter.fftSize) });
    }
    this.ctx = ctx;
    return ctx;
  }

  setTimeline(timeline: Timeline, at: number) {
    const wasPlaying = this.playing;
    if (wasPlaying) this.halt();
    this.timeline = timeline;
    this.parkedQ = Math.max(0, Math.min(at, timeline.total));
    if (wasPlaying) this.play(false);
  }

  setVoice(i: number, level: VoiceLevel) {
    this.mix[i] = level;
    const strip = this.strips[i];
    if (!strip || !this.ctx) return;
    const now = this.ctx.currentTime;
    strip.gain.gain.setTargetAtTime(level.gain, now, 0.02);
    strip.pan.pan.setTargetAtTime(level.pan, now, 0.02);
  }

  /** Change tempo without a jump: re-anchor the clock at the current position. */
  setTempo(bpm: number) {
    if (this.playing && this.ctx) {
      const q = this.position();
      this.anchorQ = q;
      this.anchorTime = this.ctx.currentTime;
    }
    this.bpm = bpm;
  }

  /** Quarter notes; negative during the count-in. */
  position(): number {
    if (!this.playing || !this.ctx) return this.parkedQ;
    return this.anchorQ + ((this.ctx.currentTime - this.anchorTime) * this.bpm) / 60;
  }

  seek(q: number) {
    const t = this.timeline;
    const target = Math.max(0, Math.min(q, t ? t.total : 0));
    if (this.playing) {
      this.halt();
      this.parkedQ = target;
      this.play(false);
    } else {
      this.parkedQ = target;
    }
  }

  /** Start from the parked position, with a count-in of `count` beats of `beat` quarters. */
  play(countIn: boolean, count = 4, beat = 1) {
    const ctx = this.ensure();
    void ctx.resume();
    const t = this.timeline;
    if (!t) return;
    if (this.parkedQ >= t.total - 1e-6) this.parkedQ = 0;
    const lead = countIn ? count * beat : 0;
    this.anchorQ = this.parkedQ - lead;
    this.anchorTime = ctx.currentTime + 0.06;
    this.countInClicks = countIn ? Array.from({ length: count }, (_, k) => this.parkedQ - lead + k * beat) : [];
    this.countFrom = countIn ? this.parkedQ - lead : null;
    this.nextNote = firstAtOrAfter(t.notes, this.parkedQ, (n) => n.start);
    this.nextClick = firstAtOrAfter(t.clicks, this.parkedQ, (c) => c.at);
    this.playing = true;
    this.schedule();
    this.timer = window.setInterval(() => this.schedule(), TICK_MS);
  }

  pause() {
    if (!this.playing) return;
    const q = this.position();
    this.halt();
    this.parkedQ = Math.max(0, q);
  }

  /** Levels for the meters, 0..1, one per voice. */
  levels(): number[] {
    return this.strips.map((s) => {
      if (!this.playing) return 0;
      s.meter.getFloatTimeDomainData(s.buffer);
      let sum = 0;
      for (const v of s.buffer) sum += v * v;
      return Math.min(1, Math.sqrt(sum / s.buffer.length) * 4);
    });
  }

  /** Beats heard so far in the count-in, for the on-screen count (0 when not counting). */
  countNumber(beat: number, count: number): number {
    const q = this.position();
    if (!this.playing || this.countFrom === null || q >= this.parkedQ) return 0;
    return Math.max(1, Math.min(count, Math.floor((q - this.countFrom) / beat) + 1));
  }

  close() {
    this.halt();
    void this.ctx?.close();
    this.ctx = null;
  }

  private halt() {
    this.playing = false;
    if (this.timer !== null) window.clearInterval(this.timer);
    this.timer = null;
    for (const s of this.sources) {
      try {
        s.stop();
      } catch {
        /* already stopped */
      }
    }
    this.sources.clear();
  }

  private timeOf(q: number): number {
    return this.anchorTime + ((q - this.anchorQ) * 60) / this.bpm;
  }

  private schedule() {
    const ctx = this.ctx;
    const t = this.timeline;
    if (!ctx || !t || !this.playing) return;
    const horizon = ctx.currentTime + LOOKAHEAD_S;
    const secondsPerQ = 60 / this.bpm;

    while (this.countInClicks.length && this.timeOf(this.countInClicks[0]) < horizon) {
      const at = this.countInClicks.shift()!;
      this.click(this.timeOf(at), at === this.anchorQ);
    }
    while (this.nextNote < t.notes.length && this.timeOf(t.notes[this.nextNote].start) < horizon) {
      const n = t.notes[this.nextNote++];
      this.voice(n.voice, n.pitch, this.timeOf(n.start), Math.max(0.05, n.length * secondsPerQ));
    }
    while (this.nextClick < t.clicks.length && this.timeOf(t.clicks[this.nextClick].at) < horizon) {
      const c = t.clicks[this.nextClick++];
      if (this.metronome) this.click(this.timeOf(c.at), c.accent);
    }
    if (this.position() >= t.total) {
      this.halt();
      this.parkedQ = t.total;
      this.onEnd?.();
    }
  }

  /** A soft, piano-like tone: a bright attack that settles, two partials through a filter. */
  private voice(channel: number, pitch: number, when: number, seconds: number) {
    const ctx = this.ctx!;
    const strip = this.strips[channel];
    if (!strip) return;
    const freq = 440 * 2 ** ((pitch - 69) / 12);
    const start = Math.max(when, ctx.currentTime);
    const end = start + seconds;
    const release = 0.09;

    // Attack, a quick decay towards a settled level, a slow fade while held, then release.
    // Worked out explicitly so a short note ends cleanly in every browser.
    const peak = 0.32;
    const settled = 0.16;
    const attack = 0.006;
    const decay = 0.35;
    const env = ctx.createGain();
    env.gain.setValueAtTime(0, start);
    env.gain.linearRampToValueAtTime(peak, start + attack);
    const decayEnd = Math.max(start + attack + 0.001, Math.min(end, start + decay));
    const through = (decayEnd - start - attack) / (decay - attack);
    env.gain.exponentialRampToValueAtTime(peak * (settled / peak) ** through, decayEnd);
    if (end > decayEnd) env.gain.setTargetAtTime(0.09, decayEnd, 1.2);
    env.gain.setTargetAtTime(0, Math.max(end, decayEnd), release / 3);

    const filter = ctx.createBiquadFilter();
    filter.type = 'lowpass';
    filter.frequency.setValueAtTime(Math.min(9000, freq * 7), start);
    filter.frequency.exponentialRampToValueAtTime(Math.min(5000, freq * 3), start + 0.4);
    filter.Q.value = 0.4;

    const body = ctx.createOscillator();
    body.type = 'triangle';
    body.frequency.value = freq;
    const shimmer = ctx.createOscillator();
    shimmer.type = 'sine';
    shimmer.frequency.value = freq * 2.003;
    const shimmerGain = ctx.createGain();
    shimmerGain.gain.value = 0.22;

    body.connect(filter);
    shimmer.connect(shimmerGain).connect(filter);
    filter.connect(env).connect(strip.gain);
    for (const osc of [body, shimmer]) {
      osc.start(start);
      osc.stop(end + release * 4);
      this.sources.add(osc);
      osc.onended = () => {
        this.sources.delete(osc);
        osc.disconnect();
      };
    }
  }

  private click(when: number, accent: boolean) {
    const ctx = this.ctx!;
    const osc = ctx.createOscillator();
    const env = ctx.createGain();
    osc.type = 'square';
    osc.frequency.value = accent ? 1760 : 1320;
    const start = Math.max(when, ctx.currentTime);
    env.gain.setValueAtTime(0, start);
    env.gain.linearRampToValueAtTime(accent ? 0.5 : 0.32, start + 0.002);
    env.gain.exponentialRampToValueAtTime(0.001, start + 0.05);
    osc.connect(env).connect(this.clickBus);
    osc.start(start);
    osc.stop(start + 0.06);
    this.sources.add(osc);
    osc.onended = () => {
      this.sources.delete(osc);
      osc.disconnect();
    };
  }
}

function firstAtOrAfter<T>(items: T[], q: number, key: (item: T) => number): number {
  let lo = 0;
  let hi = items.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (key(items[mid]) < q - 1e-9) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}
