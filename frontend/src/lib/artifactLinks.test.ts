import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { linksOf, resetArtifactLinks, subscribe, subscriberFor } from './artifactLinks';

const m = vi.hoisted(() => ({ listArtifacts: vi.fn() }));
vi.mock('./artifactsApi', () => m);

const pub = (version: number) => ({
  id: 'p', version, title: 't', what: 'Google Doc', scope: 'private',
  url: 'https://docs.google.com/document/d/F/edit', share_link: null, at: 1,
});
const art = (id: string, drive?: unknown[]) => ({ id, title: id, type: 'markdown', drive });

const flush = async () => {
  await vi.advanceTimersByTimeAsync(0);
};

describe('the Drive links shared by the cards of the chat', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    m.listArtifacts.mockReset();
    resetArtifactLinks();
    vi.stubGlobal('document', { visibilityState: 'visible' });
  });
  afterEach(() => {
    resetArtifactLinks();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('reads once for the first card, shares the reading, and refreshes every 5 s', async () => {
    m.listArtifacts.mockResolvedValue([art('a-1', [pub(1)]), art('a-2')]);
    const seen = vi.fn();
    const stop = subscribe(seen);
    const second = vi.fn();
    const stopSecond = subscribe(second); // a second card: no second timer, no second read
    await flush();
    expect(m.listArtifacts).toHaveBeenCalledTimes(1);
    expect(linksOf('a-1')).toHaveLength(1);
    expect(linksOf('a-2')).toBeUndefined(); // nothing published: no entry
    expect(linksOf(null)).toBeUndefined();
    expect(seen).toHaveBeenCalledTimes(1);
    expect(second).toHaveBeenCalledTimes(1);

    m.listArtifacts.mockResolvedValue([art('a-1', [pub(1), pub(2)])]);
    await vi.advanceTimersByTimeAsync(5000);
    expect(m.listArtifacts).toHaveBeenCalledTimes(2);
    expect(linksOf('a-1')).toHaveLength(2);
    stop();
    stopSecond();
  });

  it('does not wake the cards when nothing changed', async () => {
    m.listArtifacts.mockResolvedValue([art('a-1', [pub(1)])]);
    const seen = vi.fn();
    const stop = subscribe(seen);
    await flush();
    await vi.advanceTimersByTimeAsync(10000);
    expect(m.listArtifacts).toHaveBeenCalledTimes(3);
    expect(seen).toHaveBeenCalledTimes(1);
    stop();
  });

  it('stops reading when the last card goes away, and starts again for the next one', async () => {
    m.listArtifacts.mockResolvedValue([]);
    const stop = subscribe(() => undefined);
    await flush();
    stop();
    await vi.advanceTimersByTimeAsync(20000);
    expect(m.listArtifacts).toHaveBeenCalledTimes(1);
    const again = subscribe(() => undefined);
    await flush();
    expect(m.listArtifacts).toHaveBeenCalledTimes(2);
    again();
  });

  it('keeps what it had when the server fails, and waits while the page is hidden', async () => {
    m.listArtifacts.mockResolvedValue([art('a-1', [pub(1)])]);
    const stop = subscribe(() => undefined);
    await flush();
    m.listArtifacts.mockRejectedValue(new Error('down'));
    await vi.advanceTimersByTimeAsync(5000);
    expect(linksOf('a-1')).toHaveLength(1);
    vi.stubGlobal('document', { visibilityState: 'hidden' });
    const calls = m.listArtifacts.mock.calls.length;
    await vi.advanceTimersByTimeAsync(15000);
    expect(m.listArtifacts.mock.calls.length).toBe(calls);
    stop();
  });

  it('does not read at all for a card that is not an artifact card', async () => {
    m.listArtifacts.mockResolvedValue([]);
    const stop = subscriberFor(null)(() => undefined);
    await vi.advanceTimersByTimeAsync(20000);
    expect(m.listArtifacts).not.toHaveBeenCalled();
    stop();
    const real = subscriberFor('a-1')(() => undefined);
    await flush();
    expect(m.listArtifacts).toHaveBeenCalledTimes(1);
    real();
  });
});
