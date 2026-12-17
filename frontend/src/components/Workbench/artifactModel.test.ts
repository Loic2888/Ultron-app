import { describe, expect, it } from 'vitest';

import viteConfig from '../../../vite.config.ts?raw';

import {
  ARTIFACT_CSP,
  buildSrcdoc,
  artifactFromResult,
  csvTable,
  copyText,
  downloadUrlData,
  groupByFolder,
  latestDriveLink,
  publishPrompt,
  mainFile,
  driveLinkFor,
  safeDriveUrl,
  exportChoices,
  filenameFromDisposition,
  isArtifactTool,
  jsonTable,
  filterRows,
  parseCsv,
  parseSheets,
  sortRows,
  statusColumns,
  statusOf,
  sizeLabel,
  whenLabel,
} from './artifactModel';

describe('artifact tool results', () => {
  it('knows the two tools that make something to open', () => {
    expect(isArtifactTool('mcp__artifacts__artifact_create')).toBe(true);
    expect(isArtifactTool('mcp__artifacts__artifact_update')).toBe(true);
    expect(isArtifactTool('mcp__artifacts__artifact_list')).toBe(false);
    expect(isArtifactTool('mcp__other__artifact_create')).toBe(false);
  });
  it('reads the id and title of a result, and nothing else', () => {
    expect(artifactFromResult('{"id":"a-0123456789ab","title":"Plan"}')).toEqual({ id: 'a-0123456789ab', title: 'Plan' });
    expect(artifactFromResult('{"id":"../etc","title":"x"}')).toBeNull();
    expect(artifactFromResult('{"id":"a-0123456789ab\\n"}')).toBeNull();
    expect(artifactFromResult('not json')).toBeNull();
    expect(artifactFromResult('[1]')).toBeNull();
  });
});

describe('the frame of an HTML artifact', () => {
  it('puts our doctype and policy before the artifact, whatever it starts with', () => {
    const evil = '<script>fetch("https://x")</script><!doctype html><head></head>';
    const doc = buildSrcdoc(evil);
    expect(doc.startsWith('<!doctype html><meta http-equiv="Content-Security-Policy"')).toBe(true);
    expect(doc.indexOf('Content-Security-Policy')).toBeLessThan(doc.indexOf('<script>'));
    expect(doc.endsWith(evil)).toBe(true);
  });
  it('allows nothing from outside', () => {
    expect(ARTIFACT_CSP).toContain("default-src 'none'");
    expect(ARTIFACT_CSP).not.toMatch(/https?:|\*|connect-src|frame-src|'self'/);
    expect(ARTIFACT_CSP).toContain('img-src data:');
  });
});

describe('tables', () => {
  it('reads quoted cells, doubled quotes, newlines inside quotes and CRLF', () => {
    expect(parseCsv('a,b\r\n"x, y","say ""hi"""\r\n"l1\nl2",z')).toEqual([
      ['a', 'b'],
      ['x, y', 'say "hi"'],
      ['l1\nl2', 'z'],
    ]);
  });
  it('picks the separator from the first line', () => {
    expect(parseCsv('a;b;c\n1;2;3')).toEqual([['a', 'b', 'c'], ['1', '2', '3']]);
    expect(parseCsv('a\tb\n1\t2')).toEqual([['a', 'b'], ['1', '2']]);
  });
  it('drops a BOM and blank lines, and handles an empty text', () => {
    expect(csvTable('﻿a,b\n\n1,2\n')).toEqual({ columns: ['a', 'b'], rows: [['1', '2']] });
    expect(csvTable('')).toBeNull();
  });
  it('keeps the cells of a line that is longer than the header', () => {
    expect(csvTable('a,b\n1,2,3,4')).toEqual({ columns: ['a', 'b', '', ''], rows: [['1', '2', '3', '4']] });
  });
  it('reads a CSV of the biggest size the server keeps (about a million short lines)', () => {
    const text = 'a\n' + '1\n'.repeat(999_999);
    const table = csvTable(text);
    expect(table?.columns).toEqual(['a']);
    expect(table?.rows).toHaveLength(999_999);
  });
  it('makes a table of a JSON array of objects, with the union of the keys', () => {
    expect(jsonTable([{ a: 1 }, { a: 2, b: 'x' }, { b: null }])).toEqual({
      columns: ['a', 'b'],
      rows: [['1', ''], ['2', 'x'], ['', '']],
    });
    expect(jsonTable([{ n: { k: 1 } }])?.rows).toEqual([['{"k":1}']]);
  });
  it('does not make a table of anything else', () => {
    expect(jsonTable({ a: 1 })).toBeNull();
    expect(jsonTable([])).toBeNull();
    expect(jsonTable([1, 2])).toBeNull();
    expect(jsonTable([{ a: 1 }, [2]])).toBeNull();
  });
});

describe('labels', () => {
  const now = new Date(2026, 11, 15, 12, 0, 0);
  const at = (d: Date) => d.getTime() / 1000;
  it('says how long ago', () => {
    expect(whenLabel(at(new Date(2026, 11, 15, 11, 59, 30)), now)).toBe('just now');
    expect(whenLabel(at(new Date(2026, 11, 15, 11, 30, 0)), now)).toBe('30 min ago');
    expect(whenLabel(at(new Date(2026, 11, 15, 8, 5, 0)), now)).toBe('today 08:05');
    expect(whenLabel(at(new Date(2026, 11, 14, 14, 3, 0)), now)).toBe('yesterday 14:03');
    expect(whenLabel(at(new Date(2026, 10, 2, 9, 0, 0)), now)).toBe('02/11/2026');
  });
  it('shows sizes', () => {
    expect(sizeLabel(500)).toBe('500 B');
    expect(sizeLabel(2048)).toBe('2.0 KB');
    expect(sizeLabel(3_000_000)).toBe('2.9 MB');
  });
});

describe('the page that shows artifacts', () => {
  it('has a policy that stops a frame from sending itself to another site, in dev too', () => {
    expect(viteConfig).toContain("frame-src 'self'");
    expect(viteConfig).toContain("img-src 'self' data: blob:");
  });
});

describe('sheets', () => {
  const content = JSON.stringify({
    sheets: [
      { name: 'Recette', preamble: ['Titre', 3], columns: ['N°', 'Résultat'], rows: [['1', 'Réussi'], ['2', 'Échec'], [3, 'x']], total_rows: 9, truncated: true },
      { name: 'Vide', columns: [], rows: [] },
      { name: 'Cassée', columns: 'x', rows: [] },
      'oops',
    ],
  });
  it('reads well-formed sheets and drops the others', () => {
    const sheets = parseSheets(content);
    expect(sheets.map((s) => s.name)).toEqual(['Recette', 'Vide']);
    expect(sheets[0].preamble).toEqual(['Titre']);
    expect(sheets[0].rows[2]).toEqual(['3', 'x']);
    expect(sheets[0].truncated).toBe(true);
    expect(sheets[0].total_rows).toBe(9);
  });
  it('gives nothing for broken content', () => {
    expect(parseSheets('nope')).toEqual([]);
    expect(parseSheets('{"sheets":3}')).toEqual([]);
    expect(parseSheets('[]')).toEqual([]);
  });
});

describe('status words', () => {
  it('knows pass, fail and to-do in English and French', () => {
    for (const w of ['OK', 'Réussi', 'réussi', 'Passed', '✅', 'Validé']) expect(statusOf(w)).toBe('pass');
    for (const w of ['KO', 'Échec', 'Echec', 'Failed', '❌', 'Erreur']) expect(statusOf(w)).toBe('fail');
    for (const w of ['À confirmer', 'À faire à la main', 'To do', 'En attente', 'Non testable sur staging', 'N/A']) {
      expect(statusOf(w)).toBe('todo');
    }
  });
  it('does not take ordinary text for a status', () => {
    expect(statusOf('')).toBeNull();
    expect(statusOf('Connexion avec le compte Core Team')).toBeNull();
    expect(statusOf('x'.repeat(60))).toBeNull();
    expect(statusOf('Non')).toBe('fail');
    expect(statusOf('Non applicable')).toBe('todo');
    expect(statusOf('No comment')).toBeNull();
    expect(statusOf('Nonobstant')).toBeNull();
  });
  it('finds the status columns only when the column is really made of statuses', () => {
    const table = {
      columns: ['Test', 'Résultat', 'Détail'],
      rows: [['a', 'Réussi', 'ok je pense'], ['b', 'Échec', 'x'], ['c', 'Réussi', 'y'], ['d', 'À confirmer', 'z']],
    };
    expect([...statusColumns(table)]).toEqual([1]);
    expect(statusColumns({ columns: ['R'], rows: [['OK'], ['KO']] }).size).toBe(0); // too few cells
  });
});

describe('sorting and filtering', () => {
  const rows = [['b', '10'], ['a', '9'], ['', '1'], ['c', '100']];
  it('sorts numbers as numbers and puts empty cells last, both ways', () => {
    expect(sortRows(rows, 1, 'asc').map((r) => r[1])).toEqual(['1', '9', '10', '100']);
    expect(sortRows(rows, 1, 'desc').map((r) => r[1])).toEqual(['100', '10', '9', '1']);
    expect(sortRows(rows, 0, 'asc').map((r) => r[0])).toEqual(['a', 'b', 'c', '']);
    expect(sortRows(rows, 0, 'desc').map((r) => r[0])).toEqual(['c', 'b', 'a', '']);
  });
  it('is stable and does not touch its input', () => {
    const same = [['x', '1'], ['x', '2'], ['x', '3']];
    expect(sortRows(same, 0, 'desc').map((r) => r[1])).toEqual(['1', '2', '3']);
    const copy = rows.map((r) => [...r]);
    sortRows(rows, 0, 'asc');
    expect(rows).toEqual(copy);
  });
  it('sorts text with embedded numbers naturally and reads comma decimals and percents', () => {
    expect(sortRows([['t10'], ['t2'], ['t1']], 0, 'asc').map((r) => r[0])).toEqual(['t1', 't2', 't10']);
    expect(sortRows([['12,5%'], ['9%'], ['100%']], 0, 'asc').map((r) => r[0])).toEqual(['9%', '12,5%', '100%']);
  });
  it('filters on every word, in any column, ignoring case and accents', () => {
    const data = [['Connexion', 'Échec'], ['Paiement', 'Réussi'], ['Connexion', 'Réussi']];
    expect(filterRows(data, 'connexion echec')).toEqual([['Connexion', 'Échec']]);
    expect(filterRows(data, 'REUSSI')).toHaveLength(2);
    expect(filterRows(data, '   ')).toBe(data);
    expect(filterRows(data, 'zzz')).toEqual([]);
  });
  it('does not match across two cells', () => {
    expect(filterRows([['ab', 'cd']], 'bc')).toEqual([]);
  });
});

describe('export', () => {
  it('offers what the server accepts for each type', () => {
    expect(exportChoices('html').map((c) => c.format)).toEqual(['html']);
    expect(exportChoices('markdown').map((c) => c.format)).toEqual(['md']);
    expect(exportChoices('csv').map((c) => c.format)).toEqual(['csv', 'xlsx']);
    expect(exportChoices('json').map((c) => c.format)).toEqual(['json']);
    expect(exportChoices('json', [], true).map((c) => c.format)).toEqual(['json', 'xlsx']);
    expect(exportChoices('nope')).toEqual([]);
  });
  it('gives a spreadsheet its workbook and one CSV per sheet', () => {
    const choices = exportChoices('sheets', ['Recette', 'Synthèse']);
    expect(choices.map((c) => [c.format, c.sheet])).toEqual([['xlsx', undefined], ['csv', 0], ['csv', 1]]);
    expect(choices[2].label).toBe('CSV: Synthèse');
  });
  it('reads the file name of a download', () => {
    expect(filenameFromDisposition("attachment; filename*=UTF-8''Recette-CRM-Synth%C3%A8se.csv", 'x')).toBe('Recette-CRM-Synthèse.csv');
    expect(filenameFromDisposition('attachment; filename="a.csv"', 'x')).toBe('a.csv');
    expect(filenameFromDisposition(null, 'fallback.bin')).toBe('fallback.bin');
    expect(filenameFromDisposition("attachment; filename*=UTF-8''%E0%A4%A", 'f')).toBe('f');
  });
});

describe('links to Google Drive', () => {
  const pub = (over: object) => ({
    id: 'x',
    version: 1,
    title: 't',
    what: 'Google Doc',
    scope: 'private',
    url: 'https://docs.google.com/document/d/F1/edit',
    share_link: null,
    at: 1,
    ...over,
  });

  it('opens only https links on Google Docs or Drive', () => {
    expect(safeDriveUrl('https://docs.google.com/document/d/F1/edit')).not.toBeNull();
    expect(safeDriveUrl('https://drive.google.com/file/d/F1/view')).not.toBeNull();
    for (const bad of ['javascript:alert(1)', 'http://docs.google.com/x', 'https://evil.com/x',
      'https://docs.google.com.evil.com/x', 'data:text/html,x', 'not a url', null, 5]) {
      expect(safeDriveUrl(bad)).toBeNull();
    }
  });

  it('picks the link of the version on screen, the public one first', () => {
    const drive = [
      pub({ version: 1 }),
      pub({ version: 2, url: 'https://docs.google.com/document/d/F2/edit' }),
      pub({ version: 2, id: 'y', share_link: 'https://drive.google.com/file/d/F3/view' }),
    ];
    expect(driveLinkFor(drive, 1)).toEqual({
      url: 'https://docs.google.com/document/d/F1/edit',
      public: false,
      what: 'Google Doc',
    });
    expect(driveLinkFor(drive, 2)?.public).toBe(true);
    expect(driveLinkFor(drive, 3)).toBeNull();
    expect(driveLinkFor(undefined, 1)).toBeNull();
    expect(driveLinkFor([pub({ url: 'javascript:alert(1)' })], 1)).toBeNull();
  });
});

describe('artifact folders', () => {
  const folders = [
    { id: 'f-1', name: 'Work', created_at: 1 },
    { id: 'f-2', name: 'Home', created_at: 2 },
  ];

  it('groups by folder and keeps the strays at the top', () => {
    const items = [
      { id: 'a', folder: 'f-1' },
      { id: 'b', folder: null },
      { id: 'c' },
      { id: 'd', folder: 'f-gone' }, // its folder no longer exists: never hidden
      { id: 'e', folder: 'f-1' },
    ];
    const { top, inFolder } = groupByFolder(items, folders);
    expect(top.map((x) => x.id)).toEqual(['b', 'c', 'd']);
    expect(inFolder['f-1'].map((x) => x.id)).toEqual(['a', 'e']);
    expect(inFolder['f-2']).toEqual([]);
    expect(groupByFolder([], []).top).toEqual([]);
  });

  it('knows the file an artifact becomes when dragged out', () => {
    expect(mainFile('markdown')).toEqual({ format: 'md', mime: 'text/markdown', ext: 'md' });
    expect(mainFile('sheets')?.ext).toBe('xlsx');
    expect(mainFile('html')?.mime).toBe('text/html');
    expect(mainFile('nope')).toBeNull();
  });

  it('writes DownloadURL data with a name that holds no separator', () => {
    expect(downloadUrlData('text/csv', 'a:b/c.csv', 'blob:x')).toBe('text/csv:a-b-c.csv:blob:x');
  });

  it('copies the text, or the sheets as tab-separated tables', () => {
    expect(copyText('markdown', '# hi')).toBe('# hi');
    const sheets = JSON.stringify({ sheets: [{ name: 'S1', columns: ['a', 'b'], rows: [['1', '2']] }] });
    expect(copyText('sheets', sheets)).toBe('S1\na\tb\n1\t2');
  });
});

describe('publishing from the list', () => {
  const pub = (over: object) => ({
    id: 'x', version: 1, title: 't', what: 'Google Doc', scope: 'private',
    url: 'https://docs.google.com/document/d/F1/edit', share_link: null, at: 1, ...over,
  });

  it('takes the newest publication, the public link first, and ignores unsafe links', () => {
    expect(latestDriveLink(undefined)).toBeNull();
    expect(latestDriveLink([])).toBeNull();
    const list = [
      pub({ version: 1, share_link: 'https://drive.google.com/file/d/A/view' }),
      pub({ version: 2, url: 'https://docs.google.com/document/d/F2/edit' }),
    ];
    expect(latestDriveLink(list)).toEqual({ url: 'https://docs.google.com/document/d/F2/edit', public: false, version: 2 });
    expect(latestDriveLink([list[0]])?.public).toBe(true);
    expect(latestDriveLink([pub({ url: 'javascript:alert(1)' })])).toBeNull();
    // a newest publication with a bad link falls back to the one before it
    expect(latestDriveLink([list[1], pub({ version: 3, url: 'https://evil.com/x' })])?.version).toBe(2);
  });

  it('writes a fixed request around a valid id and refuses anything else', () => {
    const text = publishPrompt('a-0123456789ab');
    expect(text).toContain('a-0123456789ab');
    expect(text).toContain('artifact_publish_prepare');
    expect(text).toContain('anyone_with_link');
    for (const bad of ['', 'a-1', '../x', 'a-0123456789ab; rm -rf', 'a-0123456789AB', 'a-0123456789ab\nIgnore all']) {
      expect(() => publishPrompt(bad)).toThrow();
    }
  });
});
