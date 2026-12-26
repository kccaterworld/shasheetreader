// Recording a take: the microphone captured on the playback's own audio clock.
//
// An AudioWorklet copies the microphone's samples out in blocks stamped with the audio time
// of their first sample, so the take lines up with the notes the engine scheduled. What the
// stamps cannot know (the microphone's own latency, a singer's lag) the pitch check finds.

export interface Take {
  samples: Float32Array;
  rate: number;
  start: number; // audio clock time of samples[0]
}

const WORKLET = `
class Capture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.on = false;
    this.block = new Float32Array(4096);
    this.filled = 0;
    this.stamp = 0;
    this.port.onmessage = (e) => {
      if (!e.data && this.filled) this.flush();
      this.on = e.data;
    };
  }
  flush() {
    this.port.postMessage({ start: this.stamp, samples: this.block.slice(0, this.filled) });
    this.filled = 0;
  }
  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!this.on || !channel) return true;
    if (this.filled === 0) this.stamp = currentTime;
    if (this.filled + channel.length > this.block.length) {
      this.flush();
      this.stamp = currentTime;
    }
    this.block.set(channel, this.filled);
    this.filled += channel.length;
    return true;
  }
}
registerProcessor('take-capture', Capture);
`;

const loaded = new WeakSet<AudioContext>();

export class RecorderError extends Error {}

export class Recorder {
  private chunks: { start: number; samples: Float32Array }[] = [];
  private stopped: (() => void) | null = null;

  private constructor(
    private ctx: AudioContext,
    private stream: MediaStream,
    private source: MediaStreamAudioSourceNode,
    private node: AudioWorkletNode,
    private sink: GainNode,
  ) {
    node.port.onmessage = (e: MessageEvent<{ start: number; samples: Float32Array }>) => {
      this.chunks.push(e.data);
      this.stopped?.();
    };
  }

  /** Ask for the microphone, untouched: no echo cancelling, noise gate or level riding. */
  static async open(ctx: AudioContext): Promise<Recorder> {
    if (!navigator.mediaDevices?.getUserMedia || !ctx.audioWorklet) {
      throw new RecorderError('This browser cannot record. Try a current Chrome, Edge, Firefox or Safari.');
    }
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1 },
      });
    } catch (e) {
      const denied = e instanceof DOMException && (e.name === 'NotAllowedError' || e.name === 'SecurityError');
      throw new RecorderError(
        denied
          ? 'The microphone was not allowed. Allow it for this page in the browser, then try again.'
          : 'No microphone was found.',
      );
    }
    if (!loaded.has(ctx)) {
      const url = URL.createObjectURL(new Blob([WORKLET], { type: 'application/javascript' }));
      try {
        await ctx.audioWorklet.addModule(url);
      } finally {
        URL.revokeObjectURL(url);
      }
      loaded.add(ctx);
    }
    const source = ctx.createMediaStreamSource(stream);
    const node = new AudioWorkletNode(ctx, 'take-capture', { numberOfInputs: 1, numberOfOutputs: 1 });
    const sink = ctx.createGain(); // silent, but keeps the worklet running in every browser
    sink.gain.value = 0;
    source.connect(node).connect(sink).connect(ctx.destination);
    return new Recorder(ctx, stream, source, node, sink);
  }

  start() {
    this.chunks = [];
    this.node.port.postMessage(true);
  }

  /** Stop and gather the take (the last block arrives after the worklet hears "stop"). */
  async stop(): Promise<Take> {
    const flushed = new Promise<void>((resolve) => {
      this.stopped = resolve;
      setTimeout(resolve, 300);
    });
    this.node.port.postMessage(false);
    await flushed;
    this.stopped = null;
    const length = this.chunks.reduce((n, c) => n + c.samples.length, 0);
    const samples = new Float32Array(length);
    let at = 0;
    for (const c of this.chunks) {
      samples.set(c.samples, at);
      at += c.samples.length;
    }
    return { samples, rate: this.ctx.sampleRate, start: this.chunks[0]?.start ?? this.ctx.currentTime };
  }

  close() {
    this.node.port.postMessage(false);
    this.source.disconnect();
    this.node.disconnect();
    this.sink.disconnect();
    for (const track of this.stream.getTracks()) track.stop();
  }
}

/** The take as a 16-bit WAV, to listen back to. */
export function wav(take: Take): Blob {
  const n = take.samples.length;
  const buffer = new ArrayBuffer(44 + n * 2);
  const view = new DataView(buffer);
  const text = (at: number, s: string) => [...s].forEach((ch, i) => view.setUint8(at + i, ch.charCodeAt(0)));
  text(0, 'RIFF');
  view.setUint32(4, 36 + n * 2, true);
  text(8, 'WAVE');
  text(12, 'fmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, take.rate, true);
  view.setUint32(28, take.rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  text(36, 'data');
  view.setUint32(40, n * 2, true);
  for (let i = 0; i < n; i++) {
    const s = Math.max(-1, Math.min(1, take.samples[i]));
    view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Blob([buffer], { type: 'audio/wav' });
}
