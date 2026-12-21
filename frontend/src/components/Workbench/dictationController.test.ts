import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { MAX_SECONDS } from './dictation';
import { DictationController, type Deps, type RecorderLike, type StreamLike } from './dictationController';

/** A microphone that remembers whether it was given back. */
class FakeStream implements StreamLike {
  stopped = 0;
  tracks = [{ stop: () => void (this.stopped += 1) }];
  getTracks() {
    return this.tracks;
  }
  get on() {
    return this.stopped === 0;
  }
}

class FakeRecorder implements RecorderLike {
  state = 'inactive';
  ondataavailable: RecorderLike['ondataavailable'] = null;
  onstop: RecorderLike['onstop'] = null;
  constructor(readonly bytes: number) {}
  start() {
    this.state = 'recording';
  }
  stop() {
    this.state = 'inactive';
    queueMicrotask(() => {
      this.ondataavailable?.({ data: new Blob([new Uint8Array(this.bytes)]) });
      this.onstop?.();
    });
  }
}

interface Setup {
  controller: DictationController;
  streams: FakeStream[];
  recorders: FakeRecorder[];
  heard: string[];
  transcribe: ReturnType<typeof vi.fn>;
  grant: (i?: number) => void;
  deny: (err: unknown, i?: number) => void;
  asked: () => number;
}

function setup(over: Partial<Deps> = {}, bytes = 5000): Setup {
  const streams: FakeStream[] = [];
  const recorders: FakeRecorder[] = [];
  const pending: { resolve: (s: StreamLike) => void; reject: (e: unknown) => void }[] = [];
  const heard: string[] = [];
  const transcribe = vi.fn(async () => ({ text: 'hello there' }));
  const deps: Deps = {
    supported: () => true,
    pickType: () => 'audio/webm',
    getStream: () =>
      new Promise<StreamLike>((resolve, reject) => {
        pending.push({ resolve, reject });
      }),
    makeRecorder: () => {
      const r = new FakeRecorder(bytes);
      recorders.push(r);
      return r;
    },
    transcribe,
    explain: (err, during) => `${during}: ${(err as Error)?.message ?? err}`,
    ...over,
  };
  const controller = new DictationController(deps, (t) => heard.push(t));
  return {
    controller,
    streams,
    recorders,
    heard,
    transcribe,
    asked: () => pending.length,
    grant: (i = pending.length - 1) => {
      const s = new FakeStream();
      streams.push(s);
      pending[i].resolve(s);
    },
    deny: (err, i = pending.length - 1) => pending[i].reject(err),
  };
}

const flush = () => vi.advanceTimersByTimeAsync(0);

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe('the ordinary round', () => {
  it('records, then writes down what was said, and gives the microphone back', async () => {
    const t = setup();
    const done = t.controller.start();
    expect(t.controller.getSnapshot().phase).toBe('starting');
    t.grant();
    await done;
    expect(t.controller.getSnapshot().phase).toBe('recording');
    await vi.advanceTimersByTimeAsync(2100);
    expect(t.controller.getSnapshot().seconds).toBeGreaterThanOrEqual(2);
    t.controller.stop();
    await flush();
    await flush();
    expect(t.heard).toEqual(['hello there']);
    expect(t.transcribe).toHaveBeenCalledTimes(1);
    expect(t.streams[0].on).toBe(false); // the microphone was given back
    expect(t.controller.getSnapshot()).toMatchObject({ phase: 'idle', error: '' });
  });
});

describe('a second click while the microphone is being asked for', () => {
  it('does nothing: one microphone, one recorder (the bug of the double click)', async () => {
    const t = setup();
    const first = t.controller.start();
    const second = t.controller.start();
    const third = t.controller.start();
    expect(t.asked()).toBe(1);
    t.grant();
    await Promise.all([first, second, third]);
    expect(t.recorders).toHaveLength(1);
    t.controller.stop();
    await flush();
    await flush();
    expect(t.streams.every((s) => !s.on)).toBe(true); // nothing is left on
    expect(t.transcribe).toHaveBeenCalledTimes(1);
  });

  it('shows the waiting state from the first click', () => {
    const t = setup();
    void t.controller.start();
    expect(t.controller.getSnapshot().phase).toBe('starting');
  });
});

describe('cancelling and leaving', () => {
  it('gives the microphone back at once when it arrives after a cancel', async () => {
    const t = setup();
    const started = t.controller.start();
    t.controller.cancel(); // the user changed their mind while the browser was asking
    expect(t.controller.getSnapshot().phase).toBe('idle');
    t.grant();
    await started;
    expect(t.streams[0].on).toBe(false);
    expect(t.recorders).toHaveLength(0);
    expect(t.transcribe).not.toHaveBeenCalled();
  });

  it('gives the microphone back when the page is left while it is being asked for', async () => {
    const t = setup();
    const started = t.controller.start();
    t.controller.dispose();
    t.grant();
    await started;
    expect(t.streams[0].on).toBe(false);
    expect(t.recorders).toHaveLength(0);
  });

  it('a stale microphone never replaces the one of a newer start', async () => {
    const t = setup();
    const old = t.controller.start();
    t.controller.cancel();
    const fresh = t.controller.start();
    expect(t.asked()).toBe(2);
    t.grant(0); // the old request answers late
    await old;
    expect(t.streams[0].on).toBe(false);
    expect(t.controller.getSnapshot().phase).toBe('starting'); // the new one is still waiting
    t.grant(1);
    await fresh;
    expect(t.streams[1].on).toBe(true);
    expect(t.controller.getSnapshot().phase).toBe('recording');
    expect(t.recorders).toHaveLength(1);
  });

  it('throws a recording away without sending anything', async () => {
    const t = setup();
    const started = t.controller.start();
    t.grant();
    await started;
    t.controller.cancel();
    await flush();
    await flush();
    expect(t.streams[0].on).toBe(false);
    expect(t.transcribe).not.toHaveBeenCalled();
    expect(t.heard).toEqual([]);
    expect(t.controller.getSnapshot().phase).toBe('idle');
  });

  it('leaving the page during a recording stops the microphone and sends nothing', async () => {
    const t = setup();
    const started = t.controller.start();
    t.grant();
    await started;
    t.controller.dispose();
    await flush();
    await flush();
    expect(t.streams[0].on).toBe(false);
    expect(t.transcribe).not.toHaveBeenCalled();
  });

  it('cancelling during the transcription drops its answer', async () => {
    let release: (v: { text: string }) => void = () => undefined;
    let seen: AbortSignal | undefined;
    const t = setup({
      transcribe: (_s, signal) => {
        seen = signal;
        return new Promise((r) => (release = r));
      },
    });
    const started = t.controller.start();
    t.grant();
    await started;
    t.controller.stop();
    await flush();
    await flush();
    expect(t.controller.getSnapshot().phase).toBe('transcribing');
    t.controller.cancel();
    expect(seen?.aborted).toBe(true);
    release({ text: 'too late' });
    await flush();
    expect(t.heard).toEqual([]);
    expect(t.controller.getSnapshot().phase).toBe('idle');
  });

  it('says nothing and starts nothing after it was disposed', async () => {
    const t = setup();
    const seen: string[] = [];
    t.controller.subscribe(() => seen.push(t.controller.getSnapshot().phase));
    t.controller.dispose();
    await t.controller.start();
    expect(t.asked()).toBe(0);
    expect(seen).toEqual([]);
  });
});

describe('a remount (React in development mounts, unmounts, mounts again)', () => {
  it('works again after dispose + revive, and no microphone is left on in between', async () => {
    const t = setup();
    t.controller.dispose(); // the first, simulated, unmount
    t.controller.revive(); // the second mount
    const started = t.controller.start();
    expect(t.controller.getSnapshot().phase).toBe('starting');
    t.grant();
    await started;
    expect(t.controller.getSnapshot().phase).toBe('recording');
    t.controller.stop();
    await flush();
    await flush();
    expect(t.heard).toEqual(['hello there']);
    expect(t.streams[0].on).toBe(false);
  });

  it('a microphone asked for before the unmount is still given back after the remount', async () => {
    const t = setup();
    const stale = t.controller.start();
    t.controller.dispose();
    t.controller.revive();
    t.grant(0); // the old request answers now
    await stale;
    expect(t.streams[0].on).toBe(false);
    expect(t.controller.getSnapshot().phase).toBe('idle');
    expect(t.recorders).toHaveLength(0);
  });

  it('keeps telling its listeners (the screen subscribed once and stays subscribed)', async () => {
    const t = setup();
    const phases: string[] = [];
    t.controller.subscribe(() => phases.push(t.controller.getSnapshot().phase));
    t.controller.dispose();
    t.controller.revive();
    const started = t.controller.start();
    t.grant();
    await started;
    expect(phases).toContain('starting');
    expect(phases[phases.length - 1]).toBe('recording');
  });

  it('reviving a controller that was not disposed changes nothing', async () => {
    const t = setup();
    const started = t.controller.start();
    t.grant();
    await started;
    t.controller.revive();
    expect(t.controller.getSnapshot().phase).toBe('recording');
  });
});

describe('what can go wrong', () => {
  it('explains a refused microphone and goes back to rest', async () => {
    const t = setup();
    const started = t.controller.start();
    t.deny(new Error('NotAllowedError'));
    await started;
    expect(t.controller.getSnapshot()).toMatchObject({ phase: 'idle', error: 'microphone: NotAllowedError' });
  });

  it('refuses at once when the browser cannot record', async () => {
    const t = setup({ supported: () => false });
    await t.controller.start();
    expect(t.asked()).toBe(0);
    expect(t.controller.getSnapshot()).toMatchObject({ phase: 'idle', error: 'This browser cannot record sound.' });
    const u = setup({ pickType: () => undefined });
    await u.controller.start();
    expect(u.asked()).toBe(0);
    expect(u.controller.getSnapshot().error).toContain('not supported');
  });

  it('does not send a recording that holds nothing', async () => {
    const t = setup({}, 100);
    const started = t.controller.start();
    t.grant();
    await started;
    t.controller.stop();
    await flush();
    await flush();
    expect(t.transcribe).not.toHaveBeenCalled();
    expect(t.controller.getSnapshot()).toMatchObject({ phase: 'idle', error: 'Nothing was recorded.' });
    expect(t.streams[0].on).toBe(false);
  });

  it('says so when nothing was heard, and keeps the draft untouched', async () => {
    const t = setup({ transcribe: async () => ({ text: '' }) });
    const started = t.controller.start();
    t.grant();
    await started;
    t.controller.stop();
    await flush();
    await flush();
    expect(t.heard).toEqual([]);
    expect(t.controller.getSnapshot().error).toBe('I heard nothing in that recording.');
  });

  it('reports a failed transcription and goes back to rest', async () => {
    const t = setup({
      transcribe: async () => {
        throw new Error('server down');
      },
    });
    const started = t.controller.start();
    t.grant();
    await started;
    t.controller.stop();
    await flush();
    await flush();
    expect(t.controller.getSnapshot()).toMatchObject({ phase: 'idle', error: 'transcription: server down' });
    expect(t.streams[0].on).toBe(false);
  });

  it('forgets an error after a few seconds', async () => {
    const t = setup({ supported: () => false });
    await t.controller.start();
    expect(t.controller.getSnapshot().error).not.toBe('');
    await vi.advanceTimersByTimeAsync(8100);
    expect(t.controller.getSnapshot().error).toBe('');
  });

  it('can be used again after an error', async () => {
    const t = setup();
    const first = t.controller.start();
    t.deny(new Error('busy'));
    await first;
    const second = t.controller.start();
    t.grant();
    await second;
    expect(t.controller.getSnapshot().phase).toBe('recording');
  });
});

describe('a long recording', () => {
  it('stops by itself at the limit and is written down', async () => {
    const t = setup();
    const started = t.controller.start();
    t.grant();
    await started;
    await vi.advanceTimersByTimeAsync((MAX_SECONDS + 1) * 1000);
    await flush();
    expect(t.recorders[0].state).toBe('inactive');
    expect(t.heard).toEqual(['hello there']);
    expect(t.streams[0].on).toBe(false);
  });
});
