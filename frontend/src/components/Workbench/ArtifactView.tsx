import { useEffect, useMemo, useRef, useState } from 'react';
import ReactMarkdown, { defaultUrlTransform, type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';

import { getArtifact, listArtifacts, type ArtifactFull } from '../../lib/artifactsApi';
import {
  FRAME_SANDBOX,
  MAX_TABLE_ROWS,
  buildSrcdoc,
  csvTable,
  jsonTable,
  sizeLabel,
  whenLabel,
  type Table,
} from './artifactModel';

function TableView({ table }: { table: Table }) {
  const shown = table.rows.slice(0, MAX_TABLE_ROWS);
  return (
    <div className="h-full overflow-auto">
      <table className="w-full border-collapse text-xs" style={{ color: 'var(--color-text)' }}>
        <thead className="sticky top-0" style={{ background: '#101012' }}>
          <tr>
            {table.columns.map((c, i) => (
              <th key={i} className="border px-2 py-1 text-left font-semibold" style={{ borderColor: '#000' }}>
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {shown.map((r, i) => (
            <tr key={i} className="hover:bg-white/5">
              {table.columns.map((_, j) => (
                <td key={j} className="border px-2 py-1 align-top" style={{ borderColor: '#000' }}>
                  {r[j] ?? ''}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {table.rows.length > shown.length && (
        <p className="p-2 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
          {table.rows.length - shown.length} more rows not shown (the first {MAX_TABLE_ROWS} are displayed).
        </p>
      )}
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
  useEffect(() => {
    if (version !== null) return;
    let alive = true;
    const t = setInterval(() => {
      listArtifacts()
        .then((list) => {
          const found = list.find((x) => x.id === artifactId);
          if (!alive || !found || found.version <= shown.current) return;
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
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 items-center gap-3 px-3 py-1.5 text-xs" style={{ borderBottom: '1px solid #000', color: 'var(--color-text-tertiary)' }}>
        <span className="min-w-0 flex-1 truncate font-semibold" style={{ color: 'var(--color-text)' }} title={art.title}>
          {art.title}
        </span>
        <span>{art.type} · {sizeLabel(art.size)} · {whenLabel(art.updated_at)}</span>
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
