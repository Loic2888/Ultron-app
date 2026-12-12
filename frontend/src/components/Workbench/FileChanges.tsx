import { lazy, Suspense, useEffect, useState } from 'react';

import { WorkspaceError, readFile } from '../../lib/workspaceApi';
import { changesOf, diffStats, type FileChange } from './diffModel';

const DiffView = lazy(() => import('./DiffView'));

const MAX_SHOWN = 6;

/**
 * The diff of a file-editing tool call. `current`: read the file as it is now, for a `Write`
 * still waiting for its approval (the file on disk is the "before" side). Otherwise a
 * `Write` only has its new content, shown as added.
 */
export default function FileChanges({ name, input, current = false }: { name: string; input: unknown; current?: boolean }) {
  const changes = changesOf(name, input);
  const path = changes?.[0]?.path ?? '';
  const isWrite = changes?.[0]?.kind === 'write';
  const [onDisk, setOnDisk] = useState<string | null | undefined>(undefined);

  useEffect(() => {
    if (!current || !isWrite || !path) return;
    let alive = true;
    readFile(path)
      .then((f) => alive && setOnDisk(f.content))
      .catch((e) => alive && setOnDisk(e instanceof WorkspaceError && e.status === 404 ? '' : null));
    return () => {
      alive = false;
    };
  }, [current, isWrite, path]);

  if (!changes) return null;
  if (current && isWrite && onDisk === undefined) {
    return <div className="text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>Reading the current file…</div>;
  }
  const shown: FileChange[] = changes
    .slice(0, MAX_SHOWN)
    .map((c) => (c.kind === 'write' && typeof onDisk === 'string' ? { ...c, before: onDisk } : c));
  const created = isWrite && current && onDisk === '';
  return (
    <div className="flex flex-col gap-2">
      {shown.map((c, i) => {
        const { added, removed } = diffStats(c.before, c.after);
        return (
          <div key={i} className="flex flex-col gap-1">
            <div className="flex items-center gap-2 font-mono text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>
              <span className="min-w-0 flex-1 truncate" title={c.path}>
                {c.path}
              </span>
              {created && <span>new file</span>}
              {c.kind === 'write' && !created && typeof onDisk !== 'string' && <span>whole file</span>}
              <span style={{ color: '#4ade80' }}>+{added}</span>
              <span style={{ color: 'var(--color-error)' }}>−{removed}</span>
            </div>
            <Suspense fallback={<div className="text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>Loading the diff…</div>}>
              <DiffView path={c.path} before={c.before} after={c.after} />
            </Suspense>
          </div>
        );
      })}
      {changes.length > MAX_SHOWN && (
        <div className="text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>
          … and {changes.length - MAX_SHOWN} more edits (see the raw input below)
        </div>
      )}
    </div>
  );
}
