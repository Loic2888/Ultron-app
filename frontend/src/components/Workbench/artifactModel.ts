/**
 * Pure helpers of the artifact screens: no React, no network, easy to test.
 */

export const ARTIFACT_ID = /^a-[0-9a-f]{12}$/;
const TOOL_PREFIX = 'mcp__artifacts__';

/** The tools whose result is an artifact worth opening. */
export const isArtifactTool = (name: string): boolean =>
  name === `${TOOL_PREFIX}artifact_create` || name === `${TOOL_PREFIX}artifact_update`;

/** The artifact a create/update call returned (`{"id": "a-…", "title": …}`), if any. */
export function artifactFromResult(text: string): { id: string; title: string } | null {
  try {
    const v: unknown = JSON.parse(text);
    if (typeof v !== 'object' || v === null) return null;
    const { id, title } = v as { id?: unknown; title?: unknown };
    if (typeof id !== 'string' || !ARTIFACT_ID.test(id)) return null;
    return { id, title: typeof title === 'string' ? title : 'Artifact' };
  } catch {
    return null;
  }
}

/**
 * What an HTML artifact may do once shown. It runs in a sandboxed frame with no
 * origin of its own (no `allow-same-origin`): it cannot read the token or call
 * the API of the app. This policy adds that it loads nothing from outside: no
 * request, no image, no font, no frame. Inline script and style are allowed (an
 * artifact is one self-contained page) and so are `data:` images and fonts.
 */
export const ARTIFACT_CSP =
  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; media-src data:";

/**
 * The document put in the frame. The policy comes first, before any of the
 * artifact's own markup (a script above a `<head>` would otherwise run before
 * it), so we always write our own doctype and policy and the artifact follows.
 */
export const buildSrcdoc = (html: string): string =>
  `<!doctype html><meta http-equiv="Content-Security-Policy" content="${ARTIFACT_CSP}">${html}`;

/** `sandbox` value of the frame: scripts yes, everything else (same origin, forms, popups, top navigation) no. */
export const FRAME_SANDBOX = 'allow-scripts';

/** A CSV as rows of cells (quotes, doubled quotes, `,` `;` or tab as separator, CRLF). */
export function parseCsv(text: string): string[][] {
  const clean = text.replace(/^﻿/, '');
  const firstLine = clean.split(/\r?\n/, 1)[0] ?? '';
  const count = (ch: string) => firstLine.split(ch).length - 1;
  const sep = [',', ';', '\t'].reduce((best, ch) => (count(ch) > count(best) ? ch : best), ',');
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let quoted = false;
  for (let i = 0; i < clean.length; i += 1) {
    const ch = clean[i];
    if (quoted) {
      if (ch === '"' && clean[i + 1] === '"') {
        cell += '"';
        i += 1;
      } else if (ch === '"') quoted = false;
      else cell += ch;
    } else if (ch === '"') quoted = true;
    else if (ch === sep) {
      row.push(cell);
      cell = '';
    } else if (ch === '\n' || ch === '\r') {
      if (ch === '\r' && clean[i + 1] === '\n') i += 1;
      row.push(cell);
      rows.push(row);
      row = [];
      cell = '';
    } else cell += ch;
  }
  if (cell !== '' || row.length > 0) {
    row.push(cell);
    rows.push(row);
  }
  return rows;
}

export interface Table {
  columns: string[];
  rows: string[][];
}

const show = (v: unknown): string =>
  v === null || v === undefined ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v);

/** A JSON array of objects as a table (the union of the keys, in order of first use); anything else is not a table. */
export function jsonTable(value: unknown): Table | null {
  if (!Array.isArray(value) || value.length === 0) return null;
  if (!value.every((r) => typeof r === 'object' && r !== null && !Array.isArray(r))) return null;
  const columns: string[] = [];
  for (const r of value as Record<string, unknown>[]) {
    for (const k of Object.keys(r)) if (!columns.includes(k)) columns.push(k);
  }
  return { columns, rows: (value as Record<string, unknown>[]).map((r) => columns.map((c) => show(r[c]))) };
}

export const csvTable = (text: string): Table | null => {
  const rows = parseCsv(text).filter((r) => r.some((c) => c.trim() !== ''));
  if (rows.length === 0) return null;
  // A line longer than the header keeps its extra cells, under blank headers.
  // Not `Math.max(...rows.map(...))`: spreading 200 000 values overflows the stack.
  const width = rows.reduce((w, r) => Math.max(w, r.length), 0);
  const columns = [...rows[0], ...Array.from({ length: width - rows[0].length }, () => '')];
  return { columns, rows: rows.slice(1) };
};

export const MAX_TABLE_ROWS = 1000;

/** "5 min ago", "yesterday 14:03", "12/12/2026" — short, for lists. */
export function whenLabel(seconds: number, now: Date = new Date()): string {
  const then = new Date(seconds * 1000);
  const diff = (now.getTime() - then.getTime()) / 1000;
  if (diff < 60) return 'just now';
  if (diff < 3600) return `${Math.floor(diff / 60)} min ago`;
  const pad = (n: number) => String(n).padStart(2, '0');
  const sameDay = now.toDateString() === then.toDateString();
  const hm = `${pad(then.getHours())}:${pad(then.getMinutes())}`;
  if (sameDay) return `today ${hm}`;
  const yesterday = new Date(now.getTime() - 86_400_000);
  if (yesterday.toDateString() === then.toDateString()) return `yesterday ${hm}`;
  return `${pad(then.getDate())}/${pad(then.getMonth() + 1)}/${then.getFullYear()}`;
}

export const sizeLabel = (bytes: number): string =>
  bytes < 1024 ? `${bytes} B` : bytes < 1_048_576 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1_048_576).toFixed(1)} MB`;

// ---- sheets (a spreadsheet as tables) ------------------------------------------------

export interface Sheet extends Table {
  name: string;
  /** Title lines that were above the table in the file. */
  preamble: string[];
  total_rows?: number;
  truncated?: boolean;
}

const isText = (v: unknown): v is string => typeof v === 'string';
/** A cell is text; a number or a boolean that slipped in is shown as it reads. */
const cell = (v: unknown): string =>
  isText(v) ? v : typeof v === 'number' || typeof v === 'boolean' ? String(v) : '';

/** The sheets of a `sheets` artifact; anything that does not have the shape gives an empty list. */
export function parseSheets(content: string): Sheet[] {
  try {
    const data: unknown = JSON.parse(content);
    const list = typeof data === 'object' && data !== null ? (data as { sheets?: unknown }).sheets : null;
    if (!Array.isArray(list)) return [];
    const out: Sheet[] = [];
    for (const raw of list) {
      if (typeof raw !== 'object' || raw === null) continue;
      const s = raw as Record<string, unknown>;
      if (!isText(s.name) || !Array.isArray(s.columns) || !Array.isArray(s.rows)) continue;
      out.push({
        name: s.name,
        preamble: Array.isArray(s.preamble) ? s.preamble.filter(isText) : [],
        columns: s.columns.map(cell),
        rows: s.rows.filter(Array.isArray).map((r) => (r as unknown[]).map(cell)),
        total_rows: typeof s.total_rows === 'number' ? s.total_rows : undefined,
        truncated: s.truncated === true,
      });
    }
    return out;
  } catch {
    return [];
  }
}

export type Status = 'pass' | 'fail' | 'todo';

const PASS = /^(ok|pass|passed|success|succes|succès|réussi|reussi|réussie|vrai|true|oui|yes|validé|valide|done|terminé)(?![\p{L}\p{N}])/iu;
const FAIL = /^(ko|fail|failed|failure|échec|echec|erreur|error|faux|false|refusé|bloquant)(?![\p{L}\p{N}])/iu;
const TODO =
  /^(à confirmer|a confirmer|à faire|a faire|todo|to do|pending|en attente|en cours|bloqué|bloque|blocked|n\/a|na|partiel|partial|non testable|non applicable|not applicable|à vérifier|a verifier|inconnu|unknown)(?![\p{L}\p{N}])/iu;
// "non" and "no" alone are a failure; "No comment" or "Non applicable" are not.
const FAIL_WORD = /^(non|no)$/iu;
const PASS_MARK = /^[✔✓✅☑]/u;
const FAIL_MARK = /^[✖✗✘❌❎]/u;

/** What a cell says about a test result, or null when it is not a status word. */
export function statusOf(cell: string): Status | null {
  const text = cell.trim();
  if (!text || text.length > 40) return null;
  // "non testable" starts with "non": the longer phrases are checked first.
  if (TODO.test(text)) return 'todo';
  if (PASS.test(text) || PASS_MARK.test(text)) return 'pass';
  if (FAIL.test(text) || FAIL_WORD.test(text) || FAIL_MARK.test(text)) return 'fail';
  return null;
}

/** Columns made of statuses (at least 3 filled cells and 70% of them are status words). */
export function statusColumns(table: Table): Set<number> {
  const out = new Set<number>();
  table.columns.forEach((_, c) => {
    const filled = table.rows.map((r) => (r[c] ?? '').trim()).filter(Boolean);
    if (filled.length < 3) return;
    const hits = filled.filter((cell) => statusOf(cell) !== null).length;
    if (hits / filled.length >= 0.7) out.add(c);
  });
  return out;
}

export type SortDir = 'asc' | 'desc';

const asNumber = (s: string): number | null => {
  const t = s.trim().replace(/\s/g, '').replace(',', '.');
  return t !== '' && /^-?\d+(\.\d+)?%?$/.test(t) ? Number(t.replace('%', '')) : null;
};

/** Rows sorted on a column: numbers as numbers, empty cells last, same order for equal cells. */
export function sortRows(rows: string[][], col: number, dir: SortDir): string[][] {
  const sign = dir === 'asc' ? 1 : -1;
  return rows
    .map((row, i) => ({ row, i }))
    .sort((a, b) => {
      const x = a.row[col] ?? '';
      const y = b.row[col] ?? '';
      if (x.trim() === '' && y.trim() === '') return a.i - b.i;
      if (x.trim() === '') return 1;
      if (y.trim() === '') return -1;
      const nx = asNumber(x);
      const ny = asNumber(y);
      const cmp = nx !== null && ny !== null ? nx - ny : x.localeCompare(y, undefined, { numeric: true, sensitivity: 'base' });
      return cmp !== 0 ? sign * cmp : a.i - b.i;
    })
    .map((x) => x.row);
}

/** Rows that contain every word of the query (any column, any case, accents ignored). */
export function filterRows(rows: string[][], query: string): string[][] {
  const fold = (s: string) => s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  const words = fold(query).split(/\s+/).filter(Boolean);
  if (words.length === 0) return rows;
  return rows.filter((r) => {
    const line = fold(r.join(' \u0001 '));
    return words.every((w) => line.includes(w));
  });
}

// ---- export ------------------------------------------------------------------------

export interface ExportChoice {
  label: string;
  format: 'html' | 'md' | 'csv' | 'json' | 'xlsx';
  /** Sheet number (from 0) for a CSV of one sheet of a spreadsheet. */
  sheet?: number;
}

/** What an artifact can be downloaded as (the server refuses anything else). */
export function exportChoices(type: string, sheetNames: string[] = [], jsonIsTable = false): ExportChoice[] {
  switch (type) {
    case 'html':
      return [{ label: 'Page (.html)', format: 'html' }];
    case 'markdown':
      return [{ label: 'Text (.md)', format: 'md' }];
    case 'csv':
      return [
        { label: 'Table (.csv)', format: 'csv' },
        { label: 'Excel (.xlsx)', format: 'xlsx' },
      ];
    case 'json':
      return [
        { label: 'Data (.json)', format: 'json' },
        ...(jsonIsTable ? [{ label: 'Excel (.xlsx)', format: 'xlsx' as const }] : []),
      ];
    case 'sheets':
      return [
        { label: 'Excel, all sheets (.xlsx)', format: 'xlsx' },
        ...sheetNames.map((name, sheet): ExportChoice => ({ label: `CSV: ${name}`, format: 'csv', sheet })),
      ];
    default:
      return [];
  }
}

/** The file name the server put in `Content-Disposition` (UTF-8 form first), or the fallback. */
export function filenameFromDisposition(header: string | null, fallback: string): string {
  if (!header) return fallback;
  const star = /filename\*=UTF-8''([^;]+)/i.exec(header);
  if (star) {
    try {
      return decodeURIComponent(star[1].trim());
    } catch {
      // fall through
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(header);
  return plain ? plain[1].trim() : fallback;
}

/** One publication of an artifact on Google Drive (kept in its meta.json by the server). */
export interface DrivePublication {
  id: string;
  version: number | null;
  title: string | null;
  what: string | null;
  scope: string | null;
  url: string | null;
  share_link: string | null;
  at: number | null;
}

const DRIVE_HOSTS = ['docs.google.com', 'drive.google.com'];

/** A link the screen may open: https, on Google Docs or Drive, nothing else (meta.json is only a file). */
export function safeDriveUrl(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  try {
    const u = new URL(value);
    if (u.protocol !== 'https:' || !DRIVE_HOSTS.includes(u.hostname)) return null;
    return u.toString();
  } catch {
    return null;
  }
}

/**
 * The link to show for the version on screen: the newest publication of that
 * version, the public link if there is one, else the owner's link.
 */
export function driveLinkFor(
  drive: DrivePublication[] | undefined,
  version: number,
): { url: string; public: boolean; what: string } | null {
  const mine = (drive ?? []).filter((d) => d && d.version === version);
  for (let i = mine.length - 1; i >= 0; i--) {
    const d = mine[i];
    const shared = safeDriveUrl(d.share_link);
    if (shared) return { url: shared, public: true, what: d.what ?? 'file' };
    const own = safeDriveUrl(d.url);
    if (own) return { url: own, public: false, what: d.what ?? 'file' };
  }
  return null;
}

/** A folder of artifacts (one level, made by hand in the app). */
export interface ArtifactFolder {
  id: string;
  name: string;
  created_at: number | null;
}

/**
 * Artifacts by folder. The ones with no folder, or with a folder that no longer
 * exists, stay at the top: nothing is ever hidden by a broken folder id.
 */
export function groupByFolder<T extends { folder?: string | null }>(
  items: T[],
  folders: ArtifactFolder[],
): { top: T[]; inFolder: Record<string, T[]> } {
  const known = new Set(folders.map((f) => f.id));
  const top: T[] = [];
  const inFolder: Record<string, T[]> = Object.fromEntries(folders.map((f) => [f.id, [] as T[]]));
  for (const item of items) {
    if (item.folder && known.has(item.folder)) inFolder[item.folder].push(item);
    else top.push(item);
  }
  return { top, inFolder };
}

const FILE_MIME: Record<ExportChoice['format'], string> = {
  html: 'text/html',
  md: 'text/markdown',
  csv: 'text/csv',
  json: 'application/json',
  xlsx: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
};

/** The file an artifact becomes when it is dragged out of the app or downloaded in one click. */
export function mainFile(type: string): { format: ExportChoice['format']; mime: string; ext: string } | null {
  const first = exportChoices(type)[0];
  return first ? { format: first.format, mime: FILE_MIME[first.format], ext: first.format } : null;
}

/** `DownloadURL` drag data (`mime:name:url`): the name may not hold `:` or `/`. */
export function downloadUrlData(mime: string, name: string, url: string): string {
  return `${mime}:${name.replace(/[:/\\]/g, '-')}:${url}`;
}

/** What "Copy content" puts in the clipboard: the text itself, or tab-separated sheets (they paste as a table). */
export function copyText(type: string, content: string): string {
  if (type !== 'sheets') return content;
  return parseSheets(content)
    .map((sh) => [sh.name, sh.columns.join('\t'), ...sh.rows.map((r) => r.join('\t'))].join('\n'))
    .join('\n\n');
}

/** The id carried by a drag inside the app (never anything else). */
export const ARTIFACT_DRAG = 'application/x-jarvis-artifact';

/**
 * The link of the newest publication of an artifact on Drive (any version): the
 * public one if it was shared, else the owner's. Only safe Google links count.
 */
export function latestDriveLink(
  drive: DrivePublication[] | undefined,
): { url: string; public: boolean; version: number | null } | null {
  const list = drive ?? [];
  for (let i = list.length - 1; i >= 0; i--) {
    const d = list[i];
    if (!d) continue;
    const shared = safeDriveUrl(d.share_link);
    if (shared) return { url: shared, public: true, version: d.version };
    const own = safeDriveUrl(d.url);
    if (own) return { url: own, public: false, version: d.version };
  }
  return null;
}

/**
 * What the "Publish on Drive" button asks a Claude Code window to do. Fixed text
 * around the id, so nothing the artifact holds ever becomes an instruction. The
 * window then goes through the usual cards (folder, file, sharing).
 */
export function publishPrompt(artifactId: string): string {
  if (!ARTIFACT_ID.test(artifactId)) throw new Error('Not an artifact id.');
  return (
    `Publish the artifact ${artifactId} on my Google Drive so I can send the link to other people. ` +
    `Call artifact_publish_prepare with id "${artifactId}" and share "anyone_with_link", ` +
    'follow the steps it returns exactly (I will get a card for each one), ' +
    'then give me the link Drive returns.'
  );
}
