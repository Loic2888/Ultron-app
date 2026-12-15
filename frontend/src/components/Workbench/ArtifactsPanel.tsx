import { useEffect, useState } from 'react';
import { FileCode2, FileJson, FileSpreadsheet, FileText } from 'lucide-react';

import { listArtifacts, type ArtifactSummary, type ArtifactType } from '../../lib/artifactsApi';
import { basename } from './workspaceModel';
import { sizeLabel, whenLabel } from './artifactModel';

const ICONS: Record<ArtifactType, typeof FileText> = {
  html: FileCode2,
  markdown: FileText,
  csv: FileSpreadsheet,
  json: FileJson,
  sheets: FileSpreadsheet,
};

/** Every artifact made by the Claude Code windows, newest first. */
export default function ArtifactsPanel({ onOpen }: { onOpen: (a: ArtifactSummary) => void }) {
  const [items, setItems] = useState<ArtifactSummary[] | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let alive = true;
    const load = () =>
      listArtifacts()
        .then((list) => {
          if (!alive) return;
          setItems(list);
          setError('');
        })
        .catch((err: unknown) => alive && setError(err instanceof Error ? err.message : 'Could not read the artifacts.'));
    void load();
    const t = setInterval(() => void load(), 4000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);

  if (error && !items) return <p className="p-4 text-xs" style={{ color: 'var(--color-error)' }} role="alert">{error}</p>;
  if (!items) return <p className="p-4 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>Loading…</p>;
  if (items.length === 0) {
    return (
      <div className="p-6 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
        <p className="font-semibold" style={{ color: 'var(--color-text-secondary)' }}>No artifact yet</p>
        <p className="mt-1">Ask a Claude Code window to make a page or a table: it shows up here.</p>
      </div>
    );
  }
  return (
    <ul className="flex h-full flex-col gap-1 overflow-auto p-2" aria-label="Artifacts">
      {items.map((a) => {
        const Icon = ICONS[a.type] ?? FileText;
        return (
          <li key={a.id}>
            <button
              type="button"
              className="flex w-full items-center gap-3 rounded px-2.5 py-2 text-left text-xs hover:bg-white/5"
              style={{ color: 'var(--color-text)' }}
              onClick={() => onOpen(a)}
            >
              <Icon size={16} style={{ color: 'var(--color-accent)' }} />
              <span className="min-w-0 flex-1">
                <span className="block truncate font-semibold">{a.title}</span>
                <span className="block truncate" style={{ color: 'var(--color-text-tertiary)' }}>
                  {a.type} · v{a.version} · {sizeLabel(a.size)}
                  {a.repo ? ` · ${basename(a.repo)}` : ''}
                </span>
              </span>
              <span className="shrink-0" style={{ color: 'var(--color-text-tertiary)' }}>{whenLabel(a.updated_at)}</span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}
