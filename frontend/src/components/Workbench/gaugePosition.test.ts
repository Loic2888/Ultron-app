import { describe, expect, it } from 'vitest';

import { ORIGIN, clampOffset, dragOffset, nudgeOffset, parseOffset, serializeOffset } from './gaugePosition';

describe('parseOffset', () => {
  it('reads what serializeOffset wrote', () => {
    expect(parseOffset(serializeOffset({ dx: -120, dy: 45 }))).toEqual({ dx: -120, dy: 45 });
  });
  it('falls back to the default on missing or broken values', () => {
    expect(parseOffset(null)).toEqual(ORIGIN);
    expect(parseOffset('nope')).toEqual(ORIGIN);
    expect(parseOffset('{"dx":"a","dy":1}')).toEqual(ORIGIN);
    expect(parseOffset('{"dx":1}')).toEqual(ORIGIN);
    expect(parseOffset('null')).toEqual(ORIGIN);
    expect(parseOffset('{"dx":1e9,"dy":0}')).toEqual(ORIGIN);
  });
});

describe('dragOffset', () => {
  it('adds the pointer travel to the starting offset', () => {
    expect(dragOffset({ dx: 10, dy: -5 }, { x: 100, y: 100 }, { x: 70, y: 130 })).toEqual({ dx: -20, dy: 25 });
  });
});

describe('clampOffset', () => {
  // 1000x600 area, 100x200 block: default spot x=890..990, y=200..400.
  const b = { vw: 1000, vh: 600, w: 100, h: 200 };
  it('leaves a position that fits untouched', () => {
    expect(clampOffset({ dx: -300, dy: 50 }, b)).toEqual({ dx: -300, dy: 50 });
    expect(clampOffset(ORIGIN, b)).toEqual(ORIGIN);
  });
  it('pulls a block pushed past an edge back inside', () => {
    expect(clampOffset({ dx: 500, dy: 0 }, b)).toEqual({ dx: 10, dy: 0 });
    expect(clampOffset({ dx: -5000, dy: 0 }, b)).toEqual({ dx: -890, dy: 0 });
    expect(clampOffset({ dx: 0, dy: -5000 }, b)).toEqual({ dx: 0, dy: -200 });
    expect(clampOffset({ dx: 0, dy: 5000 }, b)).toEqual({ dx: 0, dy: 200 });
  });
  it('survives a window smaller than the block', () => {
    const r = clampOffset({ dx: 40, dy: 40 }, { vw: 80, vh: 100, w: 100, h: 200 });
    expect(Number.isFinite(r.dx) && Number.isFinite(r.dy)).toBe(true);
  });
  it('shrinking the window moves a stored position back into view', () => {
    const stored = { dx: -800, dy: 0 };
    expect(clampOffset(stored, { vw: 500, vh: 600, w: 100, h: 200 }).dx).toBe(-390);
  });
});

describe('nudgeOffset', () => {
  it('moves by 10, or 50 with Shift', () => {
    expect(nudgeOffset(ORIGIN, 'ArrowLeft', false)).toEqual({ dx: -10, dy: 0 });
    expect(nudgeOffset(ORIGIN, 'ArrowDown', true)).toEqual({ dx: 0, dy: 50 });
  });
  it('ignores other keys', () => {
    expect(nudgeOffset(ORIGIN, 'a', false)).toBeNull();
  });
});
