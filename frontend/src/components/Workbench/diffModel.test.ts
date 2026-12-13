import { describe, expect, it } from 'vitest';

import { MAX_DIFF_CHARS, changesOf, diffStats, languageFor, withDiskBefore } from './diffModel';

describe('changesOf', () => {
  it('reads an Edit as before/after', () => {
    expect(changesOf('Edit', { file_path: '/r/a.ts', old_string: 'a', new_string: 'b' })).toEqual([
      { path: '/r/a.ts', before: 'a', after: 'b', kind: 'edit' },
    ]);
  });

  it('reads every edit of a MultiEdit, skipping broken ones', () => {
    const out = changesOf('MultiEdit', {
      file_path: '/r/a.ts',
      edits: [{ old_string: '1', new_string: '2' }, { old_string: 3 }, null, { old_string: '', new_string: 'x' }],
    });
    expect(out?.map((c) => [c.before, c.after])).toEqual([
      ['1', '2'],
      ['', 'x'],
    ]);
    expect(changesOf('MultiEdit', { file_path: '/r/a.ts', edits: [] })).toBeNull();
    expect(changesOf('MultiEdit', { file_path: '/r/a.ts' })).toBeNull();
  });

  it('reads a Write as a whole new content', () => {
    expect(changesOf('Write', { file_path: '/r/n.md', content: '# hi\n' })).toEqual([
      { path: '/r/n.md', before: '', after: '# hi\n', kind: 'write' },
    ]);
  });

  it('is null for other tools and for malformed input', () => {
    expect(changesOf('Bash', { command: 'ls' })).toBeNull();
    expect(changesOf('Edit', { file_path: '/r/a.ts', old_string: 'a' })).toBeNull();
    expect(changesOf('Edit', { old_string: 'a', new_string: 'b' })).toBeNull();
    expect(changesOf('Edit', null)).toBeNull();
    expect(changesOf('Write', 'x')).toBeNull();
  });

  it('cuts huge texts', () => {
    const big = 'x'.repeat(MAX_DIFF_CHARS + 50);
    expect(changesOf('Write', { file_path: '/r/a', content: big })?.[0].after.length).toBe(MAX_DIFF_CHARS);
  });
});

describe('diffStats', () => {
  it('counts added and removed lines', () => {
    expect(diffStats('a\nb\nc', 'a\nB\nc')).toEqual({ added: 1, removed: 1 });
    expect(diffStats('', 'a\nb\n')).toEqual({ added: 2, removed: 0 });
    expect(diffStats('a\nb', '')).toEqual({ added: 0, removed: 2 });
    expect(diffStats('same', 'same')).toEqual({ added: 0, removed: 0 });
    expect(diffStats('a\nb\nc\nd', 'a\nc\nd\ne')).toEqual({ added: 1, removed: 1 });
  });

  it('does not freeze on big inputs', () => {
    const a = Array.from({ length: 3000 }, (_, i) => `a${i}`).join('\n');
    const b = Array.from({ length: 3000 }, (_, i) => `b${i}`).join('\n');
    expect(diffStats(a, b)).toEqual({ added: 3000, removed: 3000 });
  });
});

describe('languageFor', () => {
  it('maps extensions and falls back to plain text', () => {
    expect(languageFor('/r/src/App.tsx')).toBe('typescript');
    expect(languageFor('/r/x.PY')).toBe('python');
    expect(languageFor('/r/Makefile')).toBe('plaintext');
    expect(languageFor('/r/.env')).toBe('plaintext');
  });
});

describe('withDiskBefore', () => {
  const big = Array.from({ length: 12_000 }, (_, i) => `line ${i} of a long file`).join('\n');

  it('cuts the file on disk like the new content, so one changed line stays one', () => {
    expect(big.length).toBeGreaterThan(MAX_DIFF_CHARS);
    const write = changesOf('Write', { file_path: 'a.txt', content: big.replace('line 0 ', 'LINE 0 ') })![0];
    expect(write.truncated).toBe(true);
    const c = withDiskBefore(write, big);
    expect(c.before.length).toBe(MAX_DIFF_CHARS);
    expect(c.truncated).toBe(true);
    expect(diffStats(c.before, c.after)).toEqual({ added: 1, removed: 1 });
  });

  it('marks a small new content against a big file as truncated', () => {
    const write = changesOf('Write', { file_path: 'a.txt', content: 'short' })![0];
    expect(write.truncated).toBeUndefined();
    expect(withDiskBefore(write, big).truncated).toBe(true);
    expect(withDiskBefore(write, 'old').truncated).toBeUndefined();
  });

  it('marks an edit that was cut', () => {
    const edit = changesOf('Edit', { file_path: 'a.txt', old_string: big, new_string: 'x' })![0];
    expect(edit.truncated).toBe(true);
  });
});
