import { describe, expect, it } from 'vitest';

import { trackFinished } from './repoStatus';

const none: ReadonlySet<string> = new Set();

describe('trackFinished', () => {
  it('marks a chat that stopped working', () => {
    expect(trackFinished({ a: true }, { a: false }, none)).toEqual(new Set(['a']));
  });
  it('does not mark a chat that was never working', () => {
    expect(trackFinished({}, { a: false }, none)).toBe(none);
    expect(trackFinished({ a: false }, { a: false }, none)).toBe(none);
  });
  it('keeps the dot on later updates, whatever the user looks at', () => {
    const finished = new Set(['a']);
    expect(trackFinished({ a: false }, { a: false, b: true }, finished)).toBe(finished);
  });
  it('clears the dot when the user answers (the chat works again)', () => {
    expect(trackFinished({ a: false }, { a: true }, new Set(['a']))).toEqual(new Set());
  });
  it('clears the dot of a closed chat', () => {
    expect(trackFinished({ a: false }, {}, new Set(['a']))).toEqual(new Set());
  });
  it('tracks several chats independently', () => {
    const r = trackFinished({ a: true, b: true }, { a: false, b: true }, none);
    expect(r).toEqual(new Set(['a']));
  });
});
