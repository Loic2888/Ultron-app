/**
 * The state machine of the microphone button, with no React and no browser objects of its
 * own (they are handed in), so every race can be tested with fake microphones and timers.
 *
 * What it guarantees:
 *  - a second click while the microphone is being asked for does nothing (`starting`);
 *  - whatever happens (cancel, leaving the page, an error, a second start), a microphone
 *    that was obtained is always given back: its tracks are stopped;
 *  - nothing is sent for transcription unless the user stopped a real recording.
 */
import { MAX_SECONDS, MIN_BYTES } from './dictation';

export type Phase = 'idle' | 'starting' | 'recording' | 'transcribing';

export interface Snapshot {
  phase: Phase;
  seconds: number;
  error: string;
}

export interface TrackLike {
  stop(): void;
}
export interface StreamLike {
  getTracks(): TrackLike[];
}
export interface RecorderLike {
  state: string;
  ondataavailable: ((e: { data: Blob }) => void) | null;
  onstop: (() => void) | null;
  start(): void;
  stop(): void;
}

/** What the controller needs from the outside world. */
export interface Deps {
  supported(): boolean;
  pickType(): string | undefined;
  getStream(): Promise<StreamLike>;
  makeRecorder(stream: StreamLike, type: string): RecorderLike;
  transcribe(sound: Blob, signal: AbortSignal): Promise<{ text: string }>;
  /** A sentence for an error of the microphone, or of the transcription. */
  explain(err: unknown, during: 'microphone' | 'transcription'): string;
}

const ERROR_SHOWN_MS = 8000;
const TICK_MS = 250;

export class DictationController {
  private snap: Snapshot = { phase: 'idle', seconds: 0, error: '' };
  private listeners = new Set<() => void>();
  private stream: StreamLike | null = null;
  private recorder: RecorderLike | null = null;
  private timer: ReturnType<typeof setInterval> | null = null;
  private errorTimer: ReturnType<typeof setTimeout> | null = null;
  private abort: AbortController | null = null;
  private cancelled = false;
  private disposed = false;
  /** Bumped by every start and every cancel: an older microphone request that finally answers is stale. */
  private generation = 0;

  constructor(
    private readonly deps: Deps,
    private readonly onText: (text: string) => void,
  ) {}

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): Snapshot => this.snap;

  private set(change: Partial<Snapshot>): void {
    if (this.disposed) return;
    this.snap = { ...this.snap, ...change };
    this.listeners.forEach((l) => l());
  }

  private fail(message: string): void {
    this.set({ error: message });
    if (this.errorTimer) clearTimeout(this.errorTimer);
    this.errorTimer = setTimeout(() => this.set({ error: '' }), ERROR_SHOWN_MS);
  }

  /** Gives the microphone back: stops every track and the clock. */
  private release(): void {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    this.recorder = null;
  }

  async start(): Promise<void> {
    // Synchronous, before the first await: a second click is refused from this moment on.
    if (this.snap.phase !== 'idle' || this.disposed) return;
    this.set({ phase: 'starting', error: '', seconds: 0 });
    if (!this.deps.supported()) {
      this.set({ phase: 'idle' });
      return this.fail('This browser cannot record sound.');
    }
    const type = this.deps.pickType();
    if (!type) {
      this.set({ phase: 'idle' });
      return this.fail('This browser records in a sound format that is not supported here.');
    }
    const generation = ++this.generation;
    let stream: StreamLike;
    try {
      stream = await this.deps.getStream();
    } catch (err) {
      if (generation === this.generation && !this.disposed) {
        this.set({ phase: 'idle' });
        this.fail(this.deps.explain(err, 'microphone'));
      }
      return;
    }
    if (generation !== this.generation || this.disposed) {
      // Cancelled (or the page left) while the browser was asking: give it back at once.
      stream.getTracks().forEach((t) => t.stop());
      return;
    }
    this.stream = stream;
    this.cancelled = false;
    const chunks: Blob[] = [];
    const recorder = this.deps.makeRecorder(stream, type);
    this.recorder = recorder;
    recorder.ondataavailable = (e) => {
      if (e.data.size > 0) chunks.push(e.data);
    };
    recorder.onstop = () => void this.finished(chunks, type, recorder);
    const began = Date.now();
    this.timer = setInterval(() => {
      const elapsed = (Date.now() - began) / 1000;
      this.set({ seconds: elapsed });
      if (elapsed >= MAX_SECONDS && recorder.state === 'recording') recorder.stop(); // long enough
    }, TICK_MS);
    recorder.start();
    this.set({ phase: 'recording' });
  }

  private async finished(chunks: Blob[], type: string, recorder: RecorderLike): Promise<void> {
    if (recorder !== this.recorder && this.recorder !== null) return; // an older recorder: nothing to do
    this.release();
    if (this.cancelled || this.disposed) {
      this.set({ phase: 'idle' });
      return;
    }
    const sound = new Blob(chunks, { type });
    if (sound.size < MIN_BYTES) {
      this.set({ phase: 'idle' });
      return this.fail('Nothing was recorded.');
    }
    this.set({ phase: 'transcribing' });
    const ctl = new AbortController();
    this.abort = ctl;
    try {
      const heard = await this.deps.transcribe(sound, ctl.signal);
      if (!ctl.signal.aborted) {
        if (heard.text) this.onText(heard.text);
        else this.fail('I heard nothing in that recording.');
      }
    } catch (err) {
      if (!ctl.signal.aborted) this.fail(this.deps.explain(err, 'transcription'));
    } finally {
      this.abort = null;
      this.set({ phase: 'idle' });
    }
  }

  /** Stops recording; the words follow a moment later. */
  stop(): void {
    if (this.recorder?.state === 'recording') this.recorder.stop();
  }

  /** Throws away what is going on: the microphone request, the recording or the transcription. */
  cancel(): void {
    this.generation++; // a microphone request still pending is now stale
    this.abort?.abort();
    if (this.recorder?.state === 'recording') {
      this.cancelled = true;
      this.recorder.stop(); // onstop gives the microphone back and goes to idle
      return;
    }
    this.release();
    if (this.snap.phase !== 'idle') this.set({ phase: 'idle' });
  }

  /**
   * The page is leaving: nothing may stay on, and nothing may be reported any more.
   * Undone by `revive()` (React in development mounts, unmounts and mounts again).
   */
  dispose(): void {
    this.cancel();
    this.disposed = true;
    this.release();
    if (this.errorTimer) clearTimeout(this.errorTimer);
    this.errorTimer = null;
  }

  /** The page is back (a remount): the controller works again, from rest. */
  revive(): void {
    if (!this.disposed) return;
    this.disposed = false;
    this.snap = { phase: 'idle', seconds: 0, error: '' };
    this.listeners.forEach((l) => l());
  }
}
