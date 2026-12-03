import { describe, expect, it } from 'vitest';

import {
  baseName,
  freeName,
  nameProblem,
  parentOf,
  readGrabbed,
  relativeTo,
  remapTopLevel,
} from './fileActions';

describe('paths', () => {
  it('parent, base name and relative path', () => {
    expect(parentOf('/home/a/b.txt')).toBe('/home/a');
    expect(parentOf('/home')).toBe('/');
    expect(parentOf('/home/a/')).toBe('/home');
    expect(baseName('/home/a/b.txt')).toBe('b.txt');
    expect(relativeTo('/home/a', '/home/a/src/x.ts')).toBe('src/x.ts');
    expect(relativeTo('/home/a', '/home/a')).toBe('');
  });
});

describe('freeName', () => {
  it('keeps a free name and numbers the copies like the server', () => {
    expect(freeName(new Set(), 'a.txt')).toBe('a.txt');
    expect(freeName(new Set(['a.txt']), 'a.txt')).toBe('a copy.txt');
    expect(freeName(new Set(['a.txt', 'a copy.txt']), 'a.txt')).toBe('a copy 2.txt');
    expect(freeName(new Set(['.env']), '.env')).toBe('.env copy');
    expect(freeName(new Set(['dir']), 'dir')).toBe('dir copy');
  });
});

describe('nameProblem', () => {
  it('refuses empty names, separators and dot-dot', () => {
    expect(nameProblem('  ')).not.toBe('');
    expect(nameProblem('a/b')).not.toBe('');
    expect(nameProblem('..')).not.toBe('');
    expect(nameProblem('notes.md')).toBe('');
  });
});

describe('remapTopLevel', () => {
  it('renames a taken dropped folder once for all its files', () => {
    const f = new File(['x'], 'f');
    const items = [{ rel: 'docs/a.md', file: f }, { rel: 'docs/b/c.md', file: f }, { rel: 'x.txt', file: f }];
    const out = remapTopLevel(items, new Set(['docs']));
    expect(out.map((i) => i.rel)).toEqual(['docs copy/a.md', 'docs copy/b/c.md', 'x.txt']);
  });
  it('two dropped items with the same name do not collide', () => {
    const f = new File(['x'], 'a.txt');
    const out = remapTopLevel([{ rel: 'a.txt', file: f }, { rel: 'a.txt', file: f }], new Set());
    expect(out.map((i) => i.rel)).toEqual(['a.txt', 'a copy.txt']);
  });
});

describe('readGrabbed', () => {
  const file = (name: string) => ({
    isFile: true,
    isDirectory: false,
    name,
    file: (ok: (f: File) => void) => ok(new File(['x'], name)),
  });
  const dir = (name: string, children: unknown[]) => {
    let given = false;
    return {
      isFile: false,
      isDirectory: true,
      name,
      createReader: () => ({
        readEntries: (ok: (e: unknown[]) => void) => {
          ok(given ? [] : children);
          given = true;
        },
      }),
    };
  };
  it('walks folders and keeps empty ones', async () => {
    const tree = dir('proj', [file('a.txt'), dir('empty', []), dir('sub', [file('b.txt')])]);
    const out = await readGrabbed({ entries: [tree as never], files: [new File(['y'], 'solo.txt')] });
    expect(out.map((i) => i.rel).sort()).toEqual(
      ['proj/a.txt', 'proj/empty', 'proj/sub/b.txt', 'solo.txt'].sort(),
    );
    expect(out.find((i) => i.rel === 'proj/empty')?.file).toBeUndefined();
  });
});
