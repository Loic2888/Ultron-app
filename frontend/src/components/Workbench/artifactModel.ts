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
