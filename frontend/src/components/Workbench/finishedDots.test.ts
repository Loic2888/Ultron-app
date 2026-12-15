import { describe, expect, it } from 'vitest';

import { parseFinished, serializeFinished } from './finishedDots';

describe('finished dots kept while the app window is open', () => {
  it('reads back what was saved', () => {
    expect(parseFinished(serializeFinished({ a: true, b: true }))).toEqual({ a: true, b: true });
  });
  it('ignores missing or broken data', () => {
    expect(parseFinished(null)).toEqual({});
    expect(parseFinished('nope')).toEqual({});
    expect(parseFinished('{"a":true}')).toEqual({});
    expect(parseFinished('[1,"",null,"ok"]')).toEqual({ ok: true });
  });
});
