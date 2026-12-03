import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import type { DragEvent as ReactDragEvent, KeyboardEvent as ReactKeyboardEvent, MouseEvent as ReactMouseEvent } from 'react';
import { ChevronDown, ChevronRight, ClipboardPaste, Copy, File, FilePlus, Folder, FolderPlus, Link, Pencil, RefreshCw, Trash2 } from 'lucide-react';

import {
  baseName,
  emitTreeChange,
  getTreeClip,
  grabDropped,
  importItems,
  nameProblem,
  onTreeChange,
  parentOf,
  readGrabbed,
  relativeTo,
  setTreeClip,
  type ImportItem,
} from '../../lib/fileActions';
import {
  WorkspaceError,
  copyEntry,
  createEntry,
  deleteEntry,
  listTree,
  prepareAction,
  renameEntry,
  type ActionSummary,
  type TreeEntry,
} from '../../lib/workspaceApi';
import { editorPathsUnder } from './workspaceModel';
import { isDirty, useWorkspace } from './workspaceStore';

const MUTED = new Set(['.git', 'node_modules', '__pycache__', '.venv', 'target', 'dist']);
const POLL_MS = 3000;

type Kind = 'dir' | 'file';
interface Target {
  path: string;
  type: Kind | 'root';
}

interface TreeCtx {
  repo: string;
  activeFile: string | undefined;
  selected: string | null;
  open: ReadonlySet<string>;
  toggle: (path: string) => void;
  select: (path: string, type: Kind) => void;
  openMenu: (e: ReactMouseEvent, target: Target) => void;
  dragOver: (e: ReactDragEvent, dest: string) => void;
  drop: (e: ReactDragEvent, dest: string) => void;
}

const Ctx = createContext<TreeCtx | null>(null);
const useTree = (): TreeCtx => {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error('FileTree context missing');
  return ctx;
};

const hasFiles = (e: ReactDragEvent): boolean => Array.from(e.dataTransfer?.types ?? []).includes('Files');

/** Content of one folder: loaded when first shown, then reloaded on every change. */
function Children({ path, depth }: { path: string; depth: number }) {
  const [entries, setEntries] = useState<TreeEntry[] | null>(null);
  const [error, setError] = useState('');
  const [truncated, setTruncated] = useState(false);
  const signature = useRef('');

  useEffect(() => {
    let cancelled = false;
    const load = () => {
      listTree(path)
        .then((res) => {
          if (cancelled) return;
          const sig = JSON.stringify([res.entries, res.truncated]);
          if (sig === signature.current) return; // nothing changed: no re-render
          signature.current = sig;
          setEntries(res.entries);
          setTruncated(res.truncated);
          setError('');
        })
        .catch((err) => {
          if (cancelled || signature.current) return; // keep showing what we had
          setError(err instanceof WorkspaceError ? err.message : 'Could not read this folder.');
        });
    };
    load();
    const timer = setInterval(() => {
      if (!document.hidden) load();
    }, POLL_MS);
    const unsubscribe = onTreeChange(load);
    const onVisible = () => {
      if (!document.hidden) load();
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      cancelled = true;
      clearInterval(timer);
      unsubscribe();
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [path]);

  const pad = { paddingLeft: 8 + depth * 12 };
  if (error) {
    return (
      <div role="alert" className="py-1 text-[11px]" style={{ ...pad, color: 'var(--color-error)' }}>
        {error}
      </div>
    );
  }
  if (!entries) {
    return (
      <div className="py-1 text-[11px]" style={{ ...pad, color: 'var(--color-text-tertiary)' }}>
        Loading…
      </div>
    );
  }
  return (
    <>
      {entries.map((e) => (
        <Node key={e.name} entry={e} parent={path} depth={depth} />
      ))}
      {entries.length === 0 && (
        <div className="py-1 text-[11px]" style={{ ...pad, color: 'var(--color-text-tertiary)' }}>
          Empty
        </div>
      )}
      {truncated && (
        <div className="py-1 text-[11px]" style={{ ...pad, color: 'var(--color-text-tertiary)' }}>
          Too many entries: showing the first part only.
        </div>
      )}
    </>
  );
}

function Node({ entry, parent, depth }: { entry: TreeEntry; parent: string; depth: number }) {
  const { repo, activeFile, selected, open, toggle, select, openMenu, dragOver, drop } = useTree();
  const full = `${parent.replace(/\/$/, '')}/${entry.name}`;
  const muted = MUTED.has(entry.name);
  const isSelected = selected === full;
  const rowStyle = {
    paddingLeft: 8 + depth * 12,
    opacity: muted ? 0.55 : 1,
    background: isSelected ? 'rgba(255, 255, 255, 0.09)' : undefined,
  };

  if (entry.type === 'dir') {
    const isOpen = open.has(full);
    return (
      <>
        <button
          type="button"
          className="flex w-full items-center gap-1.5 py-0.5 pr-2 text-left text-xs hover:bg-white/5"
          style={{ ...rowStyle, color: 'var(--color-text)' }}
          aria-expanded={isOpen}
          onClick={() => {
            select(full, 'dir');
            toggle(full);
          }}
          onContextMenu={(e) => openMenu(e, { path: full, type: 'dir' })}
          onDragOver={(e) => dragOver(e, full)}
          onDrop={(e) => drop(e, full)}
        >
          {isOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
          <Folder size={13} style={{ color: 'var(--color-text-tertiary)' }} />
          <span className="truncate">{entry.name}</span>
        </button>
        {isOpen && <Children path={full} depth={depth + 1} />}
      </>
    );
  }

  const isActive = activeFile === full;
  return (
    <button
      type="button"
      className="flex w-full items-center gap-1.5 py-0.5 pr-2 text-left text-xs hover:bg-white/5"
      style={{
        ...rowStyle,
        paddingLeft: rowStyle.paddingLeft + 14,
        color: isActive ? 'var(--color-accent)' : 'var(--color-text-secondary)',
        background: isSelected ? rowStyle.background : isActive ? 'rgba(239, 68, 68, 0.08)' : undefined,
      }}
      aria-current={isActive ? 'true' : undefined}
      onClick={() => {
        select(full, 'file');
        useWorkspace.getState().openFile(repo, full);
      }}
      onContextMenu={(e) => openMenu(e, { path: full, type: 'file' })}
      onDragOver={(e) => dragOver(e, parent)}
      onDrop={(e) => drop(e, parent)}
      title={full}
    >
      <File size={12} className="shrink-0" />
      <span className="truncate">{entry.name}</span>
    </button>
  );
}

// ---- menu and name dialog -------------------------------------------------------

interface MenuItem {
  label: string;
  icon: React.ReactNode;
  disabled?: boolean;
  run: () => void;
}

function ContextMenu({ x, y, items, onClose }: { x: number; y: number; items: (MenuItem | 'sep')[]; onClose: () => void }) {
  useEffect(() => {
    const close = () => onClose();
    const key = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('click', close);
    window.addEventListener('blur', close);
    window.addEventListener('keydown', key);
    window.addEventListener('scroll', close, true);
    return () => {
      window.removeEventListener('click', close);
      window.removeEventListener('blur', close);
      window.removeEventListener('keydown', key);
      window.removeEventListener('scroll', close, true);
    };
  }, [onClose]);
  const left = Math.min(x, window.innerWidth - 220);
  const top = Math.min(y, window.innerHeight - items.length * 28 - 16);
  return (
    <div
      role="menu"
      className="metal-panel fixed z-50 py-1 text-xs"
      style={{ left, top, minWidth: 200, boxShadow: '0 8px 24px rgba(0,0,0,0.5)' }}
      onContextMenu={(e) => e.preventDefault()}
    >
      {items.map((it, i) =>
        it === 'sep' ? (
          <div key={`s${i}`} className="my-1" style={{ borderTop: '1px solid var(--color-border)' }} />
        ) : (
          <button
            key={it.label}
            type="button"
            role="menuitem"
            disabled={it.disabled}
            className="flex w-full items-center gap-2 px-3 py-1 text-left hover:bg-white/10 disabled:opacity-40 disabled:hover:bg-transparent"
            style={{ color: 'var(--color-text)' }}
            onClick={() => {
              onClose();
              it.run();
            }}
          >
            {it.icon}
            {it.label}
          </button>
        ),
      )}
    </div>
  );
}

function NameDialog({
  title,
  where,
  initial = '',
  placeholder,
  submitLabel,
  onCancel,
  onSubmit,
}: {
  title: string;
  where: string;
  initial?: string;
  placeholder: string;
  submitLabel: string;
  onCancel: () => void;
  onSubmit: (name: string) => Promise<string>;
}) {
  const [name, setName] = useState(initial);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    const problem = nameProblem(name);
    if (problem) return setError(problem);
    setBusy(true);
    const failure = await onSubmit(name.trim());
    setBusy(false);
    if (failure) setError(failure);
  };
  const onKey = (e: ReactKeyboardEvent) => {
    if (e.key === 'Escape') onCancel();
    if (e.key === 'Enter') void submit();
  };
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center" style={{ background: 'rgba(0,0,0,0.5)' }} onMouseDown={onCancel}>
      <div role="dialog" aria-label={title} className="metal-panel flex w-80 flex-col gap-2 p-4" onMouseDown={(e) => e.stopPropagation()}>
        <div className="text-sm" style={{ color: 'var(--color-text)' }}>
          {title}
        </div>
        <div className="truncate text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>
          {where}
        </div>
        <input
          autoFocus
          value={name}
          onFocus={(e) => {
            // Rename: select the name without its extension, like VS Code.
            const dot = initial.lastIndexOf('.');
            e.currentTarget.setSelectionRange(0, dot > 0 ? dot : initial.length);
          }}
          onChange={(e) => {
            setName(e.target.value);
            setError('');
          }}
          onKeyDown={onKey}
          placeholder={placeholder}
          className="rounded px-2 py-1 text-sm"
          style={{ background: 'var(--color-bg)', border: '1px solid var(--color-border)', color: 'var(--color-text)' }}
        />
        {error && (
          <div role="alert" className="text-[11px]" style={{ color: 'var(--color-error)' }}>
            {error}
          </div>
        )}
        <div className="flex justify-end gap-2">
          <button type="button" className="metal-btn text-xs" onClick={onCancel}>
            Cancel
          </button>
          <button type="button" className="metal-btn text-xs" disabled={busy} onClick={() => void submit()}>
            {submitLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

const sizeLabel = (bytes: number): string =>
  bytes < 1024 ? `${bytes} B` : bytes < 1024 * 1024 ? `${Math.round(bytes / 1024)} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;

/** What a deletion will do, said before it happens; the server's confirmation token comes with it. */
function DeleteDialog({
  summary,
  unsaved,
  onCancel,
  onConfirm,
}: {
  summary: ActionSummary;
  unsaved: string[];
  onCancel: () => void;
  onConfirm: () => Promise<string>;
}) {
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const what =
    summary.type === 'dir'
      ? `the folder “${summary.name}” with ${summary.files} file${summary.files === 1 ? '' : 's'} (${sizeLabel(summary.bytes)})`
      : `the file “${summary.name}” (${sizeLabel(summary.bytes)})`;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center" style={{ background: 'rgba(0,0,0,0.5)' }} onMouseDown={onCancel}>
      <div
        role="alertdialog"
        aria-label="Delete"
        className="metal-panel flex w-96 flex-col gap-2 p-4"
        onMouseDown={(e) => e.stopPropagation()}
        onKeyDown={(e) => e.key === 'Escape' && onCancel()}
      >
        <div className="text-sm" style={{ color: 'var(--color-text)' }}>
          Delete {what}?
        </div>
        <div className="text-[11px]" style={{ color: 'var(--color-text-secondary)' }}>
          It is moved to <code>~/.jarvis-trash</code>, not erased: you can get it back from there.
        </div>
        {unsaved.length > 0 && (
          <div role="alert" className="text-[11px]" style={{ color: 'var(--color-warning, #f59e0b)' }}>
            Unsaved changes will be lost in: {unsaved.map((p) => p.slice(p.lastIndexOf('/') + 1)).join(', ')}
          </div>
        )}
        {error && (
          <div role="alert" className="text-[11px]" style={{ color: 'var(--color-error)' }}>
            {error}
          </div>
        )}
        <div className="flex justify-end gap-2">
          <button type="button" autoFocus className="metal-btn text-xs" onClick={onCancel}>
            Cancel
          </button>
          <button
            type="button"
            className="metal-btn text-xs"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              const failure = await onConfirm();
              setBusy(false);
              if (failure) setError(failure);
            }}
          >
            Move to trash
          </button>
        </div>
      </div>
    </div>
  );
}

/** Folder tree of one repo. Stays mounted while hidden so it keeps its open folders. */
export function FileTree({ repo, name }: { repo: string; name: string }) {
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());
  const [sel, setSel] = useState<{ path: string; type: Kind } | null>(null);
  const selected = sel?.path ?? null;
  const [menu, setMenu] = useState<{ x: number; y: number; target: Target } | null>(null);
  const [dialog, setDialog] = useState<{ kind: Kind; parent: string } | null>(null);
  const [renaming, setRenaming] = useState<{ path: string; type: Kind } | null>(null);
  const [deleting, setDeleting] = useState<{ path: string; token: string; summary: ActionSummary } | null>(null);
  const [notice, setNotice] = useState<{ text: string; error: boolean } | null>(null);
  const [dropDest, setDropDest] = useState<string | null>(null);
  const noticeTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  const activeFile = useWorkspace((s) => {
    const session = s.sessions[repo];
    const tab = session?.tabs.find((t) => t.id === session.activeTab);
    return tab?.kind === 'editor' ? tab.path : undefined;
  });

  const say = useCallback((text: string, error = false) => {
    setNotice({ text, error });
    clearTimeout(noticeTimer.current);
    noticeTimer.current = setTimeout(() => setNotice(null), error ? 8000 : 4000);
  }, []);
  useEffect(() => () => clearTimeout(noticeTimer.current), []);

  const expand = useCallback((path: string) => {
    setOpen((cur) => (path === repo || cur.has(path) ? cur : new Set(cur).add(path)));
  }, [repo]);
  const toggle = useCallback((path: string) => {
    setOpen((cur) => {
      const next = new Set(cur);
      if (!next.delete(path)) next.add(path);
      return next;
    });
  }, []);

  const failure = (err: unknown) => (err instanceof WorkspaceError ? err.message : 'The action failed.');

  const pasteInto = useCallback(
    async (dest: string) => {
      const clip = getTreeClip();
      if (!clip) return say('Nothing to paste: copy a file or folder first.', true);
      try {
        const res = await copyEntry(clip.path, dest);
        expand(dest);
        emitTreeChange();
        say(`Pasted ${baseName(res.path)}`);
      } catch (err) {
        say(failure(err), true);
      }
    },
    [expand, say],
  );

  const importInto = useCallback(
    async (dest: string, read: () => Promise<ImportItem[]>) => {
      try {
        const items = await read();
        if (items.length === 0) return;
        say(`Adding ${items.length} item${items.length > 1 ? 's' : ''}…`);
        const res = await importItems(dest, items);
        expand(dest);
        if (res.skipped.length) say(`${res.done} added. Not added: ${res.skipped.slice(0, 3).join('; ')}`, true);
        else say(`${res.done} item${res.done > 1 ? 's' : ''} added`);
      } catch (err) {
        say(failure(err), true);
      }
    },
    [expand, say],
  );

  const ctx: TreeCtx = {
    repo,
    activeFile,
    selected,
    open,
    toggle,
    select: (path, type) => setSel({ path, type }),
    openMenu: (e, target) => {
      e.preventDefault();
      e.stopPropagation();
      if (target.type !== 'root') setSel({ path: target.path, type: target.type });
      setMenu({ x: e.clientX, y: e.clientY, target });
    },
    dragOver: (e, dest) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      e.stopPropagation();
      e.dataTransfer.dropEffect = 'copy';
      if (dropDest !== dest) setDropDest(dest);
    },
    drop: (e, dest) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      e.stopPropagation();
      setDropDest(null);
      const grabbed = grabDropped(e.dataTransfer); // must happen before any await
      void importInto(dest, () => readGrabbed(grabbed));
    },
  };

  const askDelete = async (path: string) => {
    try {
      const prep = await prepareAction('delete', path);
      setDeleting({ path, token: prep.token, summary: prep.summary });
    } catch (err) {
      say(failure(err), true);
    }
  };

  /** Folder that "new" and "paste" act on for a target. */
  const folderOf = (t: Target): string => (t.type === 'dir' || t.type === 'root' ? t.path : parentOf(t.path));

  const menuItems = (t: Target): (MenuItem | 'sep')[] => {
    const dest = folderOf(t);
    const items: (MenuItem | 'sep')[] = [];
    if (t.type === 'file') {
      items.push({ label: 'Open', icon: <File size={12} />, run: () => useWorkspace.getState().openFile(repo, t.path) }, 'sep');
    }
    items.push(
      { label: 'New file…', icon: <FilePlus size={12} />, run: () => setDialog({ kind: 'file', parent: dest }) },
      { label: 'New folder…', icon: <FolderPlus size={12} />, run: () => setDialog({ kind: 'dir', parent: dest }) },
      'sep',
    );
    if (t.type !== 'root') {
      items.push({
        label: 'Copy',
        icon: <Copy size={12} />,
        run: () => {
          setTreeClip({ path: t.path, type: t.type as Kind });
          say(`Copied ${baseName(t.path)}`);
        },
      });
    }
    items.push({
      label: getTreeClip() ? `Paste “${baseName(getTreeClip()!.path)}”` : 'Paste',
      icon: <ClipboardPaste size={12} />,
      disabled: !getTreeClip(),
      run: () => void pasteInto(dest),
    });
    if (t.type !== 'root') {
      items.push(
        'sep',
        { label: 'Rename…', icon: <Pencil size={12} />, run: () => setRenaming({ path: t.path, type: t.type as Kind }) },
        { label: 'Delete', icon: <Trash2 size={12} />, run: () => void askDelete(t.path) },
        'sep',
        {
          label: 'Copy path',
          icon: <Link size={12} />,
          run: () => void navigator.clipboard?.writeText(t.path).then(() => say('Path copied'), () => say('Could not copy the path.', true)),
        },
        {
          label: 'Copy relative path',
          icon: <Link size={12} />,
          run: () => void navigator.clipboard?.writeText(relativeTo(repo, t.path)).then(() => say('Path copied'), () => say('Could not copy the path.', true)),
        },
      );
    }
    items.push('sep', { label: 'Refresh', icon: <RefreshCw size={12} />, run: () => emitTreeChange() });
    return items;
  };

  const pasteTarget = (): string => {
    if (!sel) return repo;
    return sel.type === 'dir' ? sel.path : parentOf(sel.path);
  };

  const onKeyDown = (e: ReactKeyboardEvent) => {
    if (e.key === 'F2' && sel) {
      e.preventDefault();
      setRenaming(sel);
      return;
    }
    if (e.key === 'Delete' && sel) {
      e.preventDefault();
      void askDelete(sel.path);
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'c' && sel) {
      setTreeClip({ path: sel.path, type: sel.type });
      say(`Copied ${baseName(sel.path)}`);
    }
  };

  const onPaste = (e: React.ClipboardEvent) => {
    const files = Array.from(e.clipboardData?.files ?? []);
    e.preventDefault();
    if (files.length) {
      void importInto(pasteTarget(), async () => files.map((file) => ({ rel: file.name, file })));
    } else {
      void pasteInto(pasteTarget());
    }
  };

  return (
    <Ctx.Provider value={ctx}>
      <div className="flex h-full min-h-0 flex-col">
        <div className="flex items-center gap-1 px-2 py-1 text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>
          <span className="metal-title truncate">{name}</span>
          <button
            type="button"
            className="metal-btn ml-auto"
            style={{ padding: '0.1rem 0.3rem' }}
            aria-label="Refresh the file tree"
            title="Refresh"
            onClick={() => emitTreeChange()}
          >
            <RefreshCw size={11} />
          </button>
        </div>
        {(notice || dropDest) && (
          <div
            role={notice?.error ? 'alert' : 'status'}
            className="px-2 pb-1 text-[11px] break-words"
            style={{ color: notice?.error ? 'var(--color-error)' : 'var(--color-text-secondary)' }}
          >
            {dropDest ? `Drop to add into ${relativeTo(repo, dropDest) || name}` : notice?.text}
          </div>
        )}
        <nav
          className="flex-1 min-h-0 overflow-y-auto pb-2 outline-none"
          aria-label={`Files of ${name}`}
          tabIndex={0}
          onKeyDown={onKeyDown}
          onPaste={onPaste}
          onContextMenu={(e) => ctx.openMenu(e, { path: repo, type: 'root' })}
          onClick={(e) => e.target === e.currentTarget && setSel(null)}
          onDragOver={(e) => ctx.dragOver(e, repo)}
          onDragLeave={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDropDest(null);
          }}
          onDrop={(e) => ctx.drop(e, repo)}
        >
          <Children path={repo} depth={0} />
        </nav>
      </div>
      {menu && <ContextMenu x={menu.x} y={menu.y} items={menuItems(menu.target)} onClose={() => setMenu(null)} />}
      {dialog && (
        <NameDialog
          title={dialog.kind === 'dir' ? 'New folder' : 'New file'}
          placeholder={dialog.kind === 'dir' ? 'folder-name' : 'file-name.ext'}
          submitLabel="Create"
          where={`in ${relativeTo(repo, dialog.parent) || name}`}
          onCancel={() => setDialog(null)}
          onSubmit={async (value) => {
            try {
              const res = await createEntry(dialog.parent, value, dialog.kind);
              expand(dialog.parent);
              setSel({ path: res.path, type: dialog.kind });
              setDialog(null);
              emitTreeChange();
              if (dialog.kind === 'file') useWorkspace.getState().openFile(repo, res.path);
              return '';
            } catch (err) {
              return failure(err);
            }
          }}
        />
      )}
      {renaming && (
        <NameDialog
          title="Rename"
          placeholder="new-name"
          submitLabel="Rename"
          initial={baseName(renaming.path)}
          where={relativeTo(repo, renaming.path)}
          onCancel={() => setRenaming(null)}
          onSubmit={async (value) => {
            try {
              // The server shows what it will do and hands back a one-shot token; pressing Rename is the OK.
              const prep = await prepareAction('rename', renaming.path, value);
              const res = await renameEntry(renaming.path, value, prep.token);
              const store = useWorkspace.getState();
              store.pathRenamed(renaming.path, res.path);
              const clip = getTreeClip();
              if (clip && (clip.path === renaming.path || clip.path.startsWith(`${renaming.path}/`))) {
                setTreeClip({ ...clip, path: res.path + clip.path.slice(renaming.path.length) });
              }
              setSel({ path: res.path, type: renaming.type });
              setOpen((cur) => new Set([...cur].map((p) => (p === renaming.path || p.startsWith(`${renaming.path}/`) ? res.path + p.slice(renaming.path.length) : p))));
              setRenaming(null);
              emitTreeChange();
              say(`Renamed to ${value}`);
              return '';
            } catch (err) {
              return failure(err);
            }
          }}
        />
      )}
      {deleting && (
        <DeleteDialog
          summary={deleting.summary}
          unsaved={editorPathsUnder(useWorkspace.getState(), deleting.path).filter((p) =>
            isDirty(useWorkspace.getState().buffers[p]),
          )}
          onCancel={() => setDeleting(null)}
          onConfirm={async () => {
            try {
              await deleteEntry(deleting.path, deleting.token);
              useWorkspace.getState().pathDeleted(deleting.path);
              const clip = getTreeClip();
              if (clip && (clip.path === deleting.path || clip.path.startsWith(`${deleting.path}/`))) setTreeClip(null);
              setSel(null);
              setDeleting(null);
              emitTreeChange();
              say(`${deleting.summary.name} moved to the trash`);
              return '';
            } catch (err) {
              return failure(err);
            }
          }}
        />
      )}
    </Ctx.Provider>
  );
}
