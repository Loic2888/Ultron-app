/**
 * Actions of the file tree: the in-app clipboard, a change signal so every open
 * folder reloads, and the import of dropped / pasted files and folders.
 */
import { WorkspaceError, listTree, uploadFile, uploadFolder } from './workspaceApi';

export const MAX_IMPORT_FILE_BYTES = 50 * 1024 * 1024;
export const MAX_IMPORT_FILES = 2000;

// ---- change signal ---------------------------------------------------------

const listeners = new Set<() => void>();

/** Called by every open folder: reload when something changed. */
export function onTreeChange(fn: () => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

export function emitTreeChange(): void {
  for (const fn of [...listeners]) fn();
}

// ---- in-app clipboard (files cannot be put on the system clipboard from a page) ----

export interface TreeClip {
  path: string;
  type: 'file' | 'dir';
}

let clip: TreeClip | null = null;
export const getTreeClip = (): TreeClip | null => clip;
export const setTreeClip = (next: TreeClip | null): void => {
  clip = next;
};

// ---- paths -------------------------------------------------------------------

export function parentOf(path: string): string {
  const trimmed = path.replace(/\/+$/, '');
  const i = trimmed.lastIndexOf('/');
  return i <= 0 ? '/' : trimmed.slice(0, i);
}

export function baseName(path: string): string {
  const trimmed = path.replace(/\/+$/, '');
  return trimmed.slice(trimmed.lastIndexOf('/') + 1);
}

export function relativeTo(root: string, path: string): string {
  const r = root.replace(/\/+$/, '');
  return path === r ? '' : path.startsWith(`${r}/`) ? path.slice(r.length + 1) : path;
}

/** `name` if free, else `name copy`, `name copy 2`... (same rule as the server). */
export function freeName(taken: ReadonlySet<string>, name: string): string {
  if (!taken.has(name)) return name;
  const dot = name.lastIndexOf('.');
  const stem = dot > 0 ? name.slice(0, dot) : name;
  const ext = dot > 0 ? name.slice(dot) : '';
  for (let n = 1; n < 1000; n += 1) {
    const candidate = `${stem}${n === 1 ? ' copy' : ` copy ${n}`}${ext}`;
    if (!taken.has(candidate)) return candidate;
  }
  return name;
}

/** Why a new name is not acceptable, or '' when it is. */
export function nameProblem(name: string): string {
  const n = name.trim();
  if (!n) return 'Type a name.';
  if (n === '.' || n === '..') return 'This name is not allowed.';
  if (/[\\/\0]/.test(n)) return 'A name cannot contain / or \\.';
  if (n.length > 200) return 'This name is too long.';
  return '';
}

// ---- dropped / pasted items -----------------------------------------------------

export interface ImportItem {
  /** Path below the destination folder, with `/`. */
  rel: string;
  file?: File; // absent = empty folder
}

interface FsEntry {
  isFile: boolean;
  isDirectory: boolean;
  name: string;
  file?: (ok: (f: File) => void, ko: (e: unknown) => void) => void;
  createReader?: () => { readEntries: (ok: (e: FsEntry[]) => void, ko: (e: unknown) => void) => void };
}

async function walk(entry: FsEntry, prefix: string, out: ImportItem[]): Promise<void> {
  if (out.length > MAX_IMPORT_FILES) return;
  const rel = `${prefix}${entry.name}`;
  if (entry.isFile && entry.file) {
    const file = await new Promise<File>((ok, ko) => entry.file!(ok, ko));
    out.push({ rel, file });
    return;
  }
  if (!entry.isDirectory || !entry.createReader) return;
  const reader = entry.createReader();
  const children: FsEntry[] = [];
  for (;;) {
    const batch = await new Promise<FsEntry[]>((ok, ko) => reader.readEntries(ok, ko));
    if (batch.length === 0) break;
    children.push(...batch);
  }
  if (children.length === 0) out.push({ rel });
  for (const child of children) await walk(child, `${rel}/`, out);
}

/**
 * Files and folders of a drop. The entries must be taken synchronously inside
 * the drop handler (the browser empties the list afterwards), so this is split
 * in two: `grabDropped` now, `readGrabbed` after.
 */
export function grabDropped(dt: DataTransfer): { entries: FsEntry[]; files: File[] } {
  const entries: FsEntry[] = [];
  const files: File[] = [];
  const items = Array.from(dt.items ?? []);
  for (const item of items) {
    if (item.kind !== 'file') continue;
    const entry = (item as unknown as { webkitGetAsEntry?: () => FsEntry | null }).webkitGetAsEntry?.();
    if (entry) entries.push(entry);
    else {
      const f = item.getAsFile();
      if (f) files.push(f);
    }
  }
  if (items.length === 0) files.push(...Array.from(dt.files));
  return { entries, files };
}

export async function readGrabbed(g: { entries: FsEntry[]; files: File[] }): Promise<ImportItem[]> {
  const out: ImportItem[] = g.files.map((file) => ({ rel: file.name, file }));
  for (const entry of g.entries) await walk(entry, '', out);
  return out;
}

/**
 * Give each dropped top-level name a free one. A dropped folder keeps its inside
 * names (all its files share one new name); two dropped files with the same
 * name each get their own.
 */
export function remapTopLevel(items: ImportItem[], taken: ReadonlySet<string>): ImportItem[] {
  const used = new Set(taken);
  const folderNames = new Map<string, string>();
  return items.map((it) => {
    const [top, ...rest] = it.rel.split('/');
    if (rest.length === 0 && it.file) {
      const free = freeName(used, top); // a lone file
      used.add(free);
      return { ...it, rel: free };
    }
    let free = folderNames.get(top);
    if (free === undefined) {
      free = freeName(used, top);
      used.add(free);
      folderNames.set(top, free);
    }
    return { ...it, rel: [free, ...rest].join('/') };
  });
}

export interface ImportResult {
  done: number;
  skipped: string[];
}

/** Save dropped / pasted items into `destDir`. Never overwrites: a taken name gets " copy". */
export async function importItems(destDir: string, raw: ImportItem[]): Promise<ImportResult> {
  const skipped: string[] = [];
  if (raw.length > MAX_IMPORT_FILES) {
    return { done: 0, skipped: [`Too many files at once (more than ${MAX_IMPORT_FILES}).`] };
  }
  let taken = new Set<string>();
  try {
    taken = new Set((await listTree(destDir)).entries.map((e) => e.name));
  } catch {
    // the upload itself will report a real problem
  }
  let done = 0;
  for (const it of remapTopLevel(raw, taken)) {
    try {
      if (!it.file) await uploadFolder(destDir, it.rel);
      else if (it.file.size > MAX_IMPORT_FILE_BYTES) skipped.push(`${it.rel}: over 50 MB`);
      else {
        await uploadFile(destDir, it.rel, it.file);
        done += 1;
        continue;
      }
      if (!it.file) done += 1;
    } catch (err) {
      skipped.push(`${it.rel}: ${err instanceof WorkspaceError ? err.message : 'failed'}`);
    }
  }
  emitTreeChange();
  return { done, skipped };
}
