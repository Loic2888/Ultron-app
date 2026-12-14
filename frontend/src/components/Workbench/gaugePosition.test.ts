import { describe, expect, it } from 'vitest';

import { ORIGIN, dragOffset, parseOffset, serializeOffset } from './gaugePosition';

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
