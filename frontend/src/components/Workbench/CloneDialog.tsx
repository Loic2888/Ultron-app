import { useEffect, useRef, useState } from 'react';
import { X } from 'lucide-react';

import { WorkspaceError, cloneRepository, getHome, type RepoInfo } from '../../lib/workspaceApi';
import { FolderPicker } from './FolderPicker';

const LAST_DIR_KEY = 'openjarvis.workbench.lastDir';

/** Guess the folder name from an address: `.../owner/name.git` -> `name`. */
export const nameFromAddress = (address: string): string =>
  address
    .trim()
    .replace(/\/+$/, '')
    .replace(/\.git$/, '')
    .split(/[/:]/)
    .pop() ?? '';

/** Modal to clone a repository into a folder of your home, then open it. */
export function CloneDialog({
  onCloned,
  onClose,
}: {
  onCloned: (repo: RepoInfo) => void;
  onClose: () => void;
}) {
  const [url, setUrl] = useState('');
  const [parent, setParent] = useState('');
  const [name, setName] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [browsing, setBrowsing] = useState(false);
  const urlRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      let start = '';
      try {
        start = localStorage.getItem(LAST_DIR_KEY) ?? '';
      } catch {
        // not important
      }
      if (!start) {
        try {
          start = (await getHome()).home;
        } catch {
          // the server error shows when you submit
        }
      }
      if (!cancelled) setParent((p) => p || start);
    })();
    urlRef.current?.focus();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !busy && !browsing) onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, busy, browsing]);

  const folderName = name.trim() || nameFromAddress(url);
  const canSubmit = url.trim() !== '' && parent.trim() !== '' && !busy;

  const submit = async () => {
    if (!canSubmit) return;
    setBusy(true);
    setError('');
    try {
      const repo = await cloneRepository(url.trim(), parent.trim(), name.trim());
      onCloned(repo);
    } catch (err) {
      setError(err instanceof WorkspaceError ? err.message : 'The clone failed.');
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center"
      style={{ background: 'rgba(0,0,0,0.6)' }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <form
        role="dialog"
        aria-modal="true"
        aria-label="Clone a repository"
        className="metal-panel flex flex-col gap-2 rounded-lg p-3 outline-none"
        style={{ width: 520, maxWidth: '92vw' }}
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <div className="flex items-center gap-2">
          <span className="metal-title text-xs">Clone a repository</span>
          <button type="button" className="metal-btn ml-auto" aria-label="Close" disabled={busy} onClick={onClose}>
            <X size={14} />
          </button>
        </div>

        <label className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
          Repository address
          <input
            ref={urlRef}
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            aria-label="Repository address"
            placeholder="https://github.com/owner/name or owner/name"
            spellCheck={false}
            className="metal-well mt-1 w-full rounded-md px-2 py-1.5 text-xs"
            style={{ color: 'var(--color-text)' }}
          />
        </label>

        <div className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
          Into this folder
          <div className="mt-1 flex gap-2">
            <input
              value={parent}
              onChange={(e) => setParent(e.target.value)}
              aria-label="Destination folder"
              spellCheck={false}
              className="metal-well min-w-0 flex-1 rounded-md px-2 py-1.5 text-xs"
              style={{ color: 'var(--color-text)' }}
            />
            <button type="button" className="metal-btn text-xs" onClick={() => setBrowsing(true)}>
              Browse…
            </button>
          </div>
        </div>

        <label className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
          Folder name (optional)
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            aria-label="Folder name"
            placeholder={nameFromAddress(url) || 'same as the repository'}
            spellCheck={false}
            className="metal-well mt-1 w-full rounded-md px-2 py-1.5 text-xs"
            style={{ color: 'var(--color-text)' }}
          />
        </label>

        {error && (
          <div role="alert" className="text-xs" style={{ color: 'var(--color-error)' }}>
            {error}
          </div>
        )}

        <div className="flex items-center gap-2">
          <span className="min-w-0 truncate text-[10px]" style={{ color: 'var(--color-text-tertiary)' }}>
            {folderName && parent ? `${parent.replace(/\/$/, '')}/${folderName}` : ''}
          </span>
          <button type="submit" className="metal-btn ml-auto text-xs" disabled={!canSubmit}>
            {busy ? 'Cloning…' : 'Clone'}
          </button>
        </div>
      </form>

      {browsing && (
        <FolderPicker
          title="Choose the destination folder"
          pickLabel="Use this folder"
          onPick={(path) => {
            setParent(path);
            setBrowsing(false);
          }}
          onClose={() => setBrowsing(false)}
        />
      )}
    </div>
  );
}
