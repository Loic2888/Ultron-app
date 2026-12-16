import { useEffect, useMemo, useRef, useState } from 'react';
import ReactMarkdown, { defaultUrlTransform, type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';

import { downloadArtifact, getArtifact, listArtifacts, type ArtifactFull } from '../../lib/artifactsApi';
import {
  FRAME_SANDBOX,
  MAX_TABLE_ROWS,
  buildSrcdoc,
  csvTable,
  exportChoices,
  driveLinkFor,
  filenameFromDisposition,
  filterRows,
  jsonTable,
  parseSheets,
  sizeLabel,
  sortRows,
  statusColumns,
  statusOf,
  whenLabel,
  type SortDir,
  type Status,
  type Table,
} from './artifactModel';

const STATUS_STYLE: Record<Status, { background: string; color: string }> = {
  pass: { background: 'rgba(34,197,94,0.16)', color: '#4ade80' },
  fail: { background: 'rgba(239,68,68,0.18)', color: '#f87171' },
  todo: { background: 'rgba(245,158,11,0.16)', color: '#fbbf24' },
};

/** A table you can sort (click a header), filter (the box) and read with a fixed header and first column. */
function TableView({ table, preamble = [], note }: { table: Table; preamble?: string[]; note?: string }) {
  const [sort, setSort] = useState<{ col: number; dir: SortDir } | null>(null);
  const [query, setQuery] = useState('');
  const statuses = useMemo(() => statusColumns(table), [table]);
  const rows = useMemo(() => {
    const kept = filterRows(table.rows, query);
    return sort ? sortRows(kept, sort.col, sort.dir) : kept;
  }, [table, query, sort]);
  const shown = rows.slice(0, MAX_TABLE_ROWS);
  const cycle = (col: number) =>
    setSort((cur) => (cur?.col !== col ? { col, dir: 'asc' } : cur.dir === 'asc' ? { col, dir: 'desc' } : null));

  return (
    <div className="flex h-full min-h-0 flex-col">
      {preamble.length > 0 && (
        <div className="shrink-0 px-3 pt-2 text-xs" style={{ color: 'var(--color-text-secondary)' }}>
          {preamble.map((line, i) => (
            <p key={i} className={i === 0 ? 'font-semibold' : ''}>
              {line}
            </p>
          ))}
        </div>
      )}
      <div className="flex shrink-0 items-center gap-3 px-3 py-1.5 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Filter…"
          aria-label="Filter the rows"
          className="metal-well rounded px-2 py-1"
          style={{ color: 'var(--color-text)', minWidth: 180 }}
        />
        <span>
          {rows.length === table.rows.length ? `${table.rows.length} rows` : `${rows.length} of ${table.rows.length} rows`}
        </span>
        {note && <span style={{ color: 'var(--color-warning, #f59e0b)' }}>{note}</span>}
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        <table className="w-full border-collapse text-xs" style={{ color: 'var(--color-text)' }}>
          <thead className="sticky top-0 z-10" style={{ background: '#101012' }}>
            <tr>
              {table.columns.map((c, i) => (
                <th
                  key={i}
                  scope="col"
                  aria-sort={sort?.col === i ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none'}
                  className="border p-0 text-left font-semibold"
                  style={{ borderColor: '#000', position: i === 0 ? 'sticky' : undefined, left: i === 0 ? 0 : undefined, background: '#101012' }}
                >
                  <button type="button" className="w-full px-2 py-1 text-left hover:bg-white/5" onClick={() => cycle(i)} title="Sort">
                    {c || ' '}
                    {sort?.col === i && <span aria-hidden="true"> {sort.dir === 'asc' ? '▲' : '▼'}</span>}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((r, i) => (
              <tr key={i} className="hover:bg-white/5">
                {table.columns.map((_, j) => {
                  const text = r[j] ?? '';
                  const kind = statuses.has(j) ? statusOf(text) : null;
                  return (
                    <td
                      key={j}
                      className="border px-2 py-1 align-top"
                      style={{
                        borderColor: '#000',
                        position: j === 0 ? 'sticky' : undefined,
                        left: j === 0 ? 0 : undefined,
                        background: j === 0 ? '#0a0a0b' : undefined,
                      }}
                    >
                      {kind ? (
                        <span className="rounded px-1.5 py-0.5 font-semibold" style={STATUS_STYLE[kind]}>
                          {text}
                        </span>
                      ) : (
                        text
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
        {rows.length > shown.length && (
          <p className="p-2 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
            {rows.length - shown.length} more rows not shown (the first {MAX_TABLE_ROWS} are displayed): filter to narrow them down.
          </p>
        )}
      </div>
    </div>
  );
}

/** A spreadsheet: one tab per sheet, each a table. */
function SheetsView({ content }: { content: string }) {
  const sheets = useMemo(() => parseSheets(content), [content]);
  const [index, setIndex] = useState(0);
  if (sheets.length === 0) {
    return <p className="p-4 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>This spreadsheet has no readable sheet.</p>;
  }
  const sheet = sheets[Math.min(index, sheets.length - 1)];
  const left = sheet.truncated && sheet.total_rows ? sheet.total_rows - sheet.rows.length : 0;
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div role="tablist" aria-label="Sheets" className="flex shrink-0 gap-1 overflow-x-auto px-2 pt-1.5" style={{ borderBottom: '1px solid #000' }}>
        {sheets.map((s, i) => (
          <button
            key={i}
            type="button"
            role="tab"
            aria-selected={i === index}
            className="metal-tab"
            onClick={() => setIndex(i)}
          >
            {s.name}
          </button>
        ))}
      </div>
      <div className="min-h-0 flex-1">
        <TableView
          key={index}
          table={sheet}
          preamble={sheet.preamble}
          note={left > 0 ? `${left} more rows were left out of the import (too many rows).` : undefined}
        />
      </div>
    </div>
  );
}

/**
 * Raw HTML in a markdown artifact is already shown as text. Two more things stay
 * on this side of the page: an image is shown only when its data is inside the
 * text (`data:image/…`), so opening an artifact never fetches anything from
 * another site; a link opens in a new tab and does not send the app away.
 */
/** `react-markdown` drops `data:` addresses; an image whose data is in the text is the one kind we keep. */
const keepDataImages = (url: string): string =>
  /^data:image\/(png|jpe?g|gif|webp);/i.test(url) ? url : defaultUrlTransform(url);

const MARKDOWN_PARTS: Components = {
  img: ({ src, alt }) =>
    typeof src === 'string' && /^data:image\/(png|jpe?g|gif|webp);/i.test(src) ? (
      <img src={src} alt={alt ?? ''} className="max-w-full" />
    ) : (
      <span title="Images from other sites are not loaded">[{alt || 'image'}]</span>
    ),
  a: ({ href, children }) => (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  ),
};

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function Body({ a }: { a: ArtifactFull }) {
  const table = useMemo<Table | null>(() => {
    if (a.type === 'csv') return csvTable(a.content);
    if (a.type === 'json') {
      try {
        return jsonTable(JSON.parse(a.content));
      } catch {
        return null;
      }
    }
    return null;
  }, [a.type, a.content]);

  if (a.type === 'html') {
    // No `allow-same-origin`: the page has no origin of its own, so it cannot read the
    // token or call the API of the app; the policy in the document blocks any request.
    return (
      <iframe
        title={a.title}
        sandbox={FRAME_SANDBOX}
        srcDoc={buildSrcdoc(a.content)}
        referrerPolicy="no-referrer"
        className="h-full w-full border-0"
        style={{ background: '#fff' }}
      />
    );
  }
  if (a.type === 'markdown') {
    return (
      <div className="prose prose-invert h-full max-w-none overflow-auto p-4 text-sm">
        <ReactMarkdown remarkPlugins={[remarkGfm]} components={MARKDOWN_PARTS} urlTransform={keepDataImages}>
          {a.content}
        </ReactMarkdown>
      </div>
    );
  }
  if (a.type === 'sheets') return <SheetsView content={a.content} />;
  if (table) return <TableView table={table} />;
  let text = a.content;
  if (a.type === 'json') {
    try {
      text = JSON.stringify(JSON.parse(a.content), null, 2);
    } catch {
      // shown as it is
    }
  }
  return (
    <pre className="h-full overflow-auto p-3 font-mono text-xs" style={{ color: 'var(--color-text-secondary)' }}>
      {text}
    </pre>
  );
}

/** One artifact in the centre area: its content, and a choice among its versions. */
export default function ArtifactView({ artifactId }: { artifactId: string }) {
  const [art, setArt] = useState<ArtifactFull | null>(null);
  const [version, setVersion] = useState<number | null>(null); // null = follow the newest
  const [error, setError] = useState('');
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    let alive = true;
    getArtifact(artifactId, version ?? undefined)
      .then((a) => {
        if (!alive) return;
        setArt(a);
        setError('');
      })
      .catch((err: unknown) => alive && setError(err instanceof Error ? err.message : 'Could not read this artifact.'));
    return () => {
      alive = false;
    };
  }, [artifactId, version]);

  // A window that updates the artifact shows up here by itself while the newest version is followed.
  const shown = useRef(0);
  shown.current = art?.shown_version ?? 0;
  const driveCount = useRef(0);
  driveCount.current = art?.drive?.length ?? 0;
  useEffect(() => {
    if (version !== null) return;
    let alive = true;
    const t = setInterval(() => {
      listArtifacts()
        .then((list) => {
          const found = list.find((x) => x.id === artifactId);
          if (!alive || !found) return;
          const sameDrive = (found.drive?.length ?? 0) === driveCount.current;
          if (found.version <= shown.current && sameDrive) return;
          return getArtifact(artifactId).then((fresh) => alive && setArt(fresh));
        })
        .catch(() => undefined);
    }, 4000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [artifactId, version]);

  if (error && !art) return <p className="p-4 text-xs" style={{ color: 'var(--color-error)' }} role="alert">{error}</p>;
  if (!art) return <p className="p-4 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>Loading…</p>;
  const newest = art.version;
  const choices = exportChoices(
    art.type,
    art.type === 'sheets' ? parseSheets(art.content).map((x) => x.name) : [],
    art.type === 'json' && jsonTable(safeJson(art.content)) !== null,
  );
  const driveLink = driveLinkFor(art.drive, art.shown_version);
  const copyLink = () => {
    if (!driveLink) return;
    navigator.clipboard
      .writeText(driveLink.url)
      .then(() => {
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      })
      .catch(() => setError('Could not copy the link.'));
  };
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 items-center gap-3 px-3 py-1.5 text-xs" style={{ borderBottom: '1px solid #000', color: 'var(--color-text-tertiary)' }}>
        <span className="min-w-0 flex-1 truncate font-semibold" style={{ color: 'var(--color-text)' }} title={art.title}>
          {art.title}
        </span>
        <span>{art.type} · {sizeLabel(art.size)} · {whenLabel(art.updated_at)}</span>
        {driveLink && (
          <span className="flex items-center gap-1.5">
            <a
              className="metal-btn"
              style={{ padding: '0.1rem 0.4rem' }}
              href={driveLink.url}
              target="_blank"
              rel="noopener noreferrer"
              title={driveLink.public ? 'Anyone with this link can read it' : 'Only you can open it'}
            >
              Open on Drive
            </a>
            <button type="button" className="metal-btn" style={{ padding: '0.1rem 0.4rem' }} onClick={copyLink}>
              {copied ? 'Copied' : 'Copy link'}
            </button>
            <span>{driveLink.public ? 'anyone with the link' : 'private'}</span>
          </span>
        )}
        <label className="flex items-center gap-1">
          Download
          <select
            className="metal-btn"
            style={{ padding: '0.1rem 0.3rem' }}
            value=""
            aria-label="Download as"
            disabled={choices.length === 0}
            onChange={(e) => {
              const choice = choices[Number(e.target.value)];
              if (!choice) return;
              setError('');
              downloadArtifact(
                art.id,
                choice.format,
                { version: art.shown_version, sheet: choice.sheet },
                (d) => filenameFromDisposition(d, `${art.title}.${choice.format}`),
              ).catch((err: unknown) => setError(err instanceof Error ? err.message : 'Could not download.'));
            }}
          >
            <option value="">…</option>
            {choices.map((c, i) => (
              <option key={i} value={i}>
                {c.label}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-1">
          Version
          <select
            className="metal-btn"
            style={{ padding: '0.1rem 0.3rem' }}
            value={version ?? 'latest'}
            aria-label="Version"
            onChange={(e) => setVersion(e.target.value === 'latest' ? null : Number(e.target.value))}
          >
            <option value="latest">latest (v{newest})</option>
            {[...art.versions].reverse().map((v) => (
              <option key={v} value={v}>
                v{v}
              </option>
            ))}
          </select>
        </label>
      </div>
      {error && (
        <p className="px-3 py-1 text-xs" style={{ color: 'var(--color-error)' }} role="alert">
          {error}
        </p>
      )}
      <div className="min-h-0 flex-1">
        <Body a={art} />
      </div>
    </div>
  );
}
