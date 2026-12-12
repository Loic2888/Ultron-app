import { describe, expect, it } from 'vitest';

import { MAX_IMAGE_BYTES, MAX_TEXT_BYTES, classify, textOrNull } from './attachments';

const f = (name: string, type = '', size = 100) => ({ name, type, size });

describe('classify', () => {
  it('takes pictures, text and code', () => {
    expect(classify(f('a.png', 'image/png'))).toEqual({ kind: 'image' });
    expect(classify(f('notes.md', 'text/markdown'))).toEqual({ kind: 'text' });
    expect(classify(f('main.rs', ''))).toEqual({ kind: 'text' }); // the browser gave no type
    expect(classify(f('data.JSON', 'application/json'))).toEqual({ kind: 'text' });
    expect(classify(f('Makefile.txt', 'text/plain'))).toEqual({ kind: 'text' });
  });

  it('refuses the rest, saying why', () => {
    const zip = classify(f('x.zip', 'application/zip'));
    expect(zip).toEqual({ kind: 'refused', reason: expect.stringContaining('x.zip: this type is not supported') });
    expect(classify(f('doc.pdf', 'application/pdf')).kind).toBe('refused');
    expect(classify(f('image.svg', 'image/svg+xml')).kind).toBe('refused'); // scripts could hide in it
    expect(classify(f('Makefile', '')).kind).toBe('refused');
  });

  it('applies the size limits', () => {
    expect(classify(f('big.txt', 'text/plain', MAX_TEXT_BYTES + 1))).toEqual({
      kind: 'refused',
      reason: 'big.txt: too large (max 200 KB)',
    });
    expect(classify(f('ok.txt', 'text/plain', MAX_TEXT_BYTES)).kind).toBe('text');
    expect(classify(f('big.png', 'image/png', MAX_IMAGE_BYTES + 1)).kind).toBe('refused');
  });
});

describe('textOrNull', () => {
  it('rejects binary content', () => {
    expect(textOrNull('hello')).toBe('hello');
    expect(textOrNull('a\u0000b')).toBeNull();
  });
});
