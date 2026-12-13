/**
 * What a file-editing tool call changes, as before/after texts, so the chat can
 * show a diff. Pure: no React, no Monaco. `Edit` and `MultiEdit` carry the replaced
 * and the new text; `Write` only carries the new content (the old one is on disk,
 * which the approval card reads while the file is still unchanged).
 */

export interface FileChange {
  path: string;
  before: string;
  after: string;
  /** `write`: the whole file is the "after" side and the "before" side is unknown. */
  kind: 'edit' | 'write';
  /** Set when one side was cut to `MAX_DIFF_CHARS`: the diff only covers the start. */
  truncated?: true;
}

/** Longest text kept per side: a diff of more is not readable in a chat card anyway. */
export const MAX_DIFF_CHARS = 200_000;

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);
const text = (v: unknown): string | null => (typeof v === 'string' ? v.slice(0, MAX_DIFF_CHARS) : null);
const cut = (...values: unknown[]): boolean => values.some((v) => typeof v === 'string' && v.length > MAX_DIFF_CHARS);
const mark = (c: FileChange, wasCut: boolean): FileChange => (wasCut ? { ...c, truncated: true } : c);

/** The changes of an `Edit`, `MultiEdit` or `Write` call; null for any other tool or malformed input. */
export function changesOf(name: string, input: unknown): FileChange[] | null {
  if (!isObj(input)) return null;
  const path = text(input.file_path);
  if (!path) return null;
  if (name === 'Edit') {
    const before = text(input.old_string);
    const after = text(input.new_string);
    if (before === null || after === null) return null;
    return [mark({ path, before, after, kind: 'edit' }, cut(input.old_string, input.new_string))];
  }
  if (name === 'MultiEdit') {
    if (!Array.isArray(input.edits)) return null;
    const out: FileChange[] = [];
    for (const e of input.edits) {
      if (!isObj(e)) continue;
      const before = text(e.old_string);
      const after = text(e.new_string);
      if (before !== null && after !== null) out.push(mark({ path, before, after, kind: 'edit' }, cut(e.old_string, e.new_string)));
    }
    return out.length > 0 ? out : null;
  }
  if (name === 'Write') {
    const after = text(input.content);
    return after === null ? null : [mark({ path, before: '', after, kind: 'write' }, cut(input.content))];
  }
  return null;
}

/**
 * A `Write` with the file as it is on disk for its "before" side, cut to the same
 * limit as the new content: an uncut file against a cut content would show the
 * whole cut-off end as removed, which the write will not do.
 */
export function withDiskBefore(change: FileChange, onDisk: string): FileChange {
  return mark({ ...change, before: onDisk.slice(0, MAX_DIFF_CHARS) }, change.truncated === true || cut(onDisk));
}

const lines = (s: string): string[] => (s === '' ? [] : s.replace(/\n$/, '').split('\n'));

/** Lines added and removed between two texts (a longest-common-subsequence count; big inputs are approximated). */
export function diffStats(before: string, after: string): { added: number; removed: number } {
  const a = lines(before);
  const b = lines(after);
  // Equal ends cost nothing: strip them first.
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start += 1;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) {
    endA -= 1;
    endB -= 1;
  }
  const x = a.slice(start, endA);
  const y = b.slice(start, endB);
  if (x.length * y.length > 4_000_000) return { added: y.length, removed: x.length };
  let prev = new Array<number>(y.length + 1).fill(0);
  for (let i = 1; i <= x.length; i += 1) {
    const row = new Array<number>(y.length + 1).fill(0);
    for (let j = 1; j <= y.length; j += 1) {
      row[j] = x[i - 1] === y[j - 1] ? prev[j - 1] + 1 : Math.max(prev[j], row[j - 1]);
    }
    prev = row;
  }
  const common = prev[y.length];
  return { added: y.length - common, removed: x.length - common };
}

const LANGUAGES: Record<string, string> = {
  ts: 'typescript',
  tsx: 'typescript',
  js: 'javascript',
  jsx: 'javascript',
  mjs: 'javascript',
  json: 'json',
  py: 'python',
  rs: 'rust',
  md: 'markdown',
  css: 'css',
  html: 'html',
  yml: 'yaml',
  yaml: 'yaml',
  toml: 'ini',
  sh: 'shell',
  go: 'go',
  java: 'java',
  sql: 'sql',
};

/** Monaco language id from the file name (plain text when unknown). */
export function languageFor(path: string): string {
  const ext = path.split('/').pop()?.split('.').pop()?.toLowerCase() ?? '';
  return LANGUAGES[ext] ?? 'plaintext';
}
