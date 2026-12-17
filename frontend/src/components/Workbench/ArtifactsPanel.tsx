import { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ChevronDown, ChevronRight, Cloud, FileCode2, FileJson, FileSpreadsheet, FileText, Folder, FolderPlus, MoreHorizontal } from 'lucide-react';

import {
  artifactFile,
  createFolder,
  deleteArtifact,
  deleteFolder,
  downloadArtifact,
  getArtifact,
  listArtifacts,
  listFolders,
  moveArtifact,
  prepareDelete,
  renameFolder,
  type ArtifactSummary,
  type ArtifactType,
  type DeletePlan,
} from '../../lib/artifactsApi';
import { basename } from './workspaceModel';
import {
  ARTIFACT_DRAG,
  copyText,
  downloadUrlData,
  exportChoices,
  filenameFromDisposition,
  groupByFolder,
  latestDriveLink,
  mainFile,
  sizeLabel,
  whenLabel,
  type ArtifactFolder,
} from './artifactModel';

const ICONS: Record<ArtifactType, typeof FileText> = {
  html: FileCode2,
  markdown: FileText,
  csv: FileSpreadsheet,
  json: FileJson,
  sheets: FileSpreadsheet,
};

const message = (err: unknown, fallback: string) => (err instanceof Error ? err.message : fallback);

const MENU_WIDTH = 208;

interface MenuState {
  artifact: ArtifactSummary;
  x: number;
  y: number;
}

/** Every artifact made by the Claude Code windows: tidy them in folders, copy, download, drag out, trash. */
export default function ArtifactsPanel({
  onOpen,
  onDeleted,
  onPublish,
  publishNote = '',
  onNoteSeen,
}: {
  onOpen: (a: ArtifactSummary) => void;
  onDeleted?: (id: string) => void;
  /** Opens a Claude Code window that publishes the artifact on Drive (behind the usual cards). */
  onPublish?: (a: ArtifactSummary) => Promise<void>;
  /** The reason a publication failed (the list was closed while the window opened). */
  publishNote?: string;
  onNoteSeen?: () => void;
}) {
  const [items, setItems] = useState<ArtifactSummary[] | null>(null);
  const [folders, setFolders] = useState<ArtifactFolder[]>([]);
  const [error, setError] = useState('');
  const [readError, setReadError] = useState('');
  const [notice, setNotice] = useState('');
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const [menu, setMenu] = useState<MenuState | null>(null);
  const [plan, setPlan] = useState<{ artifact: ArtifactSummary; plan: DeletePlan } | null>(null);
  const [naming, setNaming] = useState<{ id: string | null; text: string } | null>(null);
  const [dropOn, setDropOn] = useState<string | null>(null);
  const files = useRef(new Map<string, { key: string; url: string; name: string; mime: string }>());

  const load = useCallback(
    () =>
      Promise.all([listArtifacts(), listFolders()])
        .then(([list, dirs]) => {
          setItems(list);
          setFolders(dirs);
          setReadError('');
        })
        .catch((err: unknown) => setReadError(message(err, 'Could not read the artifacts.'))),
    [],
  );

  useEffect(() => {
    if (!menu) return;
    const close = (e: KeyboardEvent) => e.key === 'Escape' && setMenu(null);
    window.addEventListener('keydown', close);
    return () => window.removeEventListener('keydown', close);
  }, [menu]);

  useEffect(() => {
    void load();
    const t = setInterval(() => void load(), 4000);
    const urls = files.current;
    return () => {
      clearInterval(t);
      urls.forEach((f) => URL.revokeObjectURL(f.url));
    };
  }, [load]);

  const act = async (job: () => Promise<unknown>, done = '') => {
    if (publishNote) onNoteSeen?.();
    try {
      await job();
      setNotice(done);
      setError('');
      await load();
    } catch (err) {
      setError(message(err, 'That did not work.'));
    }
  };

  // The file is made ahead (on hover) because a drag out of the page cannot wait for the server.
  const prepareFile = (a: ArtifactSummary) => {
    const main = mainFile(a.type);
    if (!main) return;
    const key = `${a.id}:${a.version}:${a.updated_at}`;
    if (files.current.get(a.id)?.key === key) return;
    void artifactFile(a.id, main.format)
      .then(({ blob, name }) => {
        const old = files.current.get(a.id);
        if (old) URL.revokeObjectURL(old.url);
        files.current.set(a.id, { key, url: URL.createObjectURL(blob), name, mime: main.mime });
      })
      .catch(() => undefined);
  };

  const startDrag = (e: React.DragEvent, a: ArtifactSummary) => {
    e.dataTransfer.setData(ARTIFACT_DRAG, a.id);
    e.dataTransfer.effectAllowed = 'copyMove';
    const file = files.current.get(a.id);
    // To a desktop folder, Discord, Slack…: dragged out, it is a file, not a link to the app.
    if (file) e.dataTransfer.setData('DownloadURL', downloadUrlData(file.mime, file.name, file.url));
  };

  const isOurs = (e: React.DragEvent) => e.dataTransfer.types.includes(ARTIFACT_DRAG);
  const dropInto = (e: React.DragEvent, folder: string | null) => {
    setDropOn(null);
    if (!isOurs(e)) return;
    e.preventDefault();
    e.stopPropagation(); // a folder sits inside the list: only the innermost target moves it
    const id = e.dataTransfer.getData(ARTIFACT_DRAG);
    if (id) void act(() => moveArtifact(id, folder));
  };
  const dropTarget = (key: string, folder: string | null) => ({
    onDragOver: (e: React.DragEvent) => {
      if (!isOurs(e)) return;
      e.preventDefault();
      e.stopPropagation();
      e.dataTransfer.dropEffect = 'move';
      setDropOn(key);
    },
    onDragLeave: () => setDropOn((cur) => (cur === key ? null : cur)),
    onDrop: (e: React.DragEvent) => dropInto(e, folder),
  });

  const copy = (a: ArtifactSummary) =>
    act(async () => {
      const full = await getArtifact(a.id);
      await navigator.clipboard.writeText(copyText(full.type, full.content));
    }, `Copied “${a.title}”.`);

  const download = (a: ArtifactSummary) =>
    act(
      () => downloadArtifact(a.id, exportChoices(a.type)[0].format, {}, (d) => filenameFromDisposition(d, a.title)),
      '',
    );

  const copyDriveLink = (a: ArtifactSummary) =>
    act(async () => {
      const link = latestDriveLink(a.drive);
      if (!link) throw new Error('This artifact is not on Drive yet.');
      await navigator.clipboard.writeText(link.url);
    }, driveCopiedNotice(a));

  const publish = (a: ArtifactSummary) =>
    act(async () => {
      if (!onPublish) throw new Error('Publishing is not available here.');
      await onPublish(a);
    });

  const askDelete = async (a: ArtifactSummary) => {
    try {
      setPlan({ artifact: a, plan: await prepareDelete(a.id) });
    } catch (err) {
      setError(message(err, 'Could not prepare the deletion.'));
    }
  };

  const confirmDelete = async () => {
    if (!plan) return;
    const { artifact, plan: p } = plan;
    setPlan(null);
    await act(async () => {
      await deleteArtifact(artifact.id, p.token);
      onDeleted?.(artifact.id);
    }, `“${artifact.title}” is in the trash (~/.jarvis-trash).`);
  };

  const submitName = () => {
    if (!naming) return;
    const text = naming.text.trim();
    const id = naming.id;
    setNaming(null);
    if (!text) return;
    void act(() => (id ? renameFolder(id, text) : createFolder(text)));
  };

  if (readError && !items) return <p className="p-4 text-xs" style={{ color: 'var(--color-error)' }} role="alert">{readError}</p>;
  if (!items) return <p className="p-4 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>Loading…</p>;

  const { top, inFolder } = groupByFolder(items, folders);

  const row = (a: ArtifactSummary) => {
    const Icon = ICONS[a.type] ?? FileText;
    return (
      <li
        key={a.id}
        draggable
        onDragStart={(e) => startDrag(e, a)}
        onMouseEnter={() => prepareFile(a)}
        onFocus={() => prepareFile(a)}
        onContextMenu={(e) => {
          e.preventDefault();
          setMenu({ artifact: a, x: e.clientX, y: e.clientY });
        }}
        className="group flex items-center rounded hover:bg-white/5"
      >
        <button
          type="button"
          className="flex min-w-0 flex-1 items-center gap-3 px-2.5 py-2 text-left text-xs"
          style={{ color: 'var(--color-text)' }}
          onClick={() => onOpen(a)}
        >
          <Icon size={16} style={{ color: 'var(--color-accent)' }} />
          <span className="min-w-0 flex-1">
            <span className="flex items-center gap-1.5 truncate font-semibold">
              <span className="truncate">{a.title}</span>
              {latestDriveLink(a.drive) && (
                <Cloud size={12} aria-label="On Google Drive" style={{ color: 'var(--color-accent)', flexShrink: 0 }} />
              )}
            </span>
            <span className="block truncate" style={{ color: 'var(--color-text-tertiary)' }}>
              {a.type} · v{a.version} · {sizeLabel(a.size)}
              {a.repo ? ` · ${basename(a.repo)}` : ''}
            </span>
          </span>
          <span className="shrink-0" style={{ color: 'var(--color-text-tertiary)' }}>{whenLabel(a.updated_at)}</span>
        </button>
        <button
          type="button"
          className="metal-btn mr-1 shrink-0"
          style={{ padding: '0.1rem 0.3rem' }}
          aria-label={`Actions for ${a.title}`}
          onClick={(e) => {
            const box = e.currentTarget.getBoundingClientRect();
            setMenu({ artifact: a, x: box.right - MENU_WIDTH, y: box.bottom });
          }}
        >
          <MoreHorizontal size={14} />
        </button>
      </li>
    );
  };

  return (
    <div className="flex h-full min-h-0 flex-col" onClick={() => menu && setMenu(null)} onContextMenu={(e) => menu && !e.defaultPrevented && setMenu(null)}>
      <div className="flex shrink-0 items-center gap-2 px-3 py-1.5 text-xs" style={{ borderBottom: '1px solid #000' }}>
        <span className="font-semibold" style={{ color: 'var(--color-text)' }}>Artifacts</span>
        <span style={{ color: 'var(--color-text-tertiary)' }}>
          {items.length} · drag one onto a folder · ⋯ to copy it, publish it on Drive or trash it
        </span>
        <span className="flex-1" />
        {naming && naming.id === null ? (
          <FolderNameInput value={naming.text} onChange={(text) => setNaming({ id: null, text })} onSubmit={submitName} onCancel={() => setNaming(null)} />
        ) : (
          <button type="button" className="metal-btn flex items-center gap-1" onClick={() => setNaming({ id: null, text: '' })}>
            <FolderPlus size={13} /> New folder
          </button>
        )}
      </div>
      {(error || readError || publishNote || notice) && (
        <p className="px-3 py-1 text-xs" role={error || readError || publishNote ? 'alert' : 'status'} style={{ color: error || readError || publishNote ? 'var(--color-error)' : 'var(--color-text-secondary)' }}>
          {error || readError || (publishNote ? `Could not publish: ${publishNote}` : notice)}
        </p>
      )}
      <div className="min-h-0 flex-1 overflow-auto p-2" {...dropTarget('top', null)} style={{ outline: dropOn === 'top' ? '1px dashed var(--color-accent)' : undefined }}>
        {items.length === 0 && folders.length === 0 && (
          <div className="p-4 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
            <p className="font-semibold" style={{ color: 'var(--color-text-secondary)' }}>No artifact yet</p>
            <p className="mt-1">Ask a Claude Code window to make a page or a table: it shows up here.</p>
          </div>
        )}
        {folders.map((f) => {
          const open = !closed.has(f.id);
          const inside = inFolder[f.id] ?? [];
          return (
            <section
              key={f.id}
              className="mb-1 rounded"
              aria-label={`Folder ${f.name}`}
              style={{ background: dropOn === f.id ? 'rgba(255,255,255,0.08)' : undefined, outline: dropOn === f.id ? '1px dashed var(--color-accent)' : undefined }}
              {...dropTarget(f.id, f.id)}
            >
              <div className="flex items-center gap-1.5 rounded px-1.5 py-1 text-xs" style={{ color: 'var(--color-text)' }}>
                <button
                  type="button"
                  aria-label={`${open ? 'Close' : 'Open'} ${f.name}`}
                  onClick={() => setClosed((c) => { const n = new Set(c); if (n.has(f.id)) n.delete(f.id); else n.add(f.id); return n; })}
                >
                  {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                </button>
                <Folder size={14} style={{ color: 'var(--color-accent)' }} />
                {naming && naming.id === f.id ? (
                  <FolderNameInput value={naming.text} onChange={(text) => setNaming({ id: f.id, text })} onSubmit={submitName} onCancel={() => setNaming(null)} />
                ) : (
                  <span className="min-w-0 flex-1 truncate font-semibold">{f.name}</span>
                )}
                <span style={{ color: 'var(--color-text-tertiary)' }}>{inside.length}</span>
                <button type="button" className="metal-btn" style={{ padding: '0.05rem 0.35rem' }} onClick={() => setNaming({ id: f.id, text: f.name })}>
                  Rename
                </button>
                <button
                  type="button"
                  className="metal-btn"
                  style={{ padding: '0.05rem 0.35rem' }}
                  title="The artifacts inside go back to the top: nothing is deleted"
                  onClick={() => void act(() => deleteFolder(f.id), `Folder “${f.name}” removed: its artifacts are back at the top.`)}
                >
                  Remove
                </button>
              </div>
              {open && (
                <ul className="ml-4 flex flex-col gap-0.5" aria-label={`Artifacts in ${f.name}`}>
                  {inside.length === 0 ? (
                    <li className="px-2 py-1 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>Empty: drop an artifact here.</li>
                  ) : (
                    inside.map(row)
                  )}
                </ul>
              )}
            </section>
          );
        })}
        <ul className="flex flex-col gap-0.5" aria-label="Artifacts">
          {top.map(row)}
        </ul>
      </div>

      {menu && createPortal(
        <div
          role="menu"
          aria-label={`Actions for ${menu.artifact.title}`}
          className="metal-panel fixed flex flex-col gap-0.5 rounded-md p-1 text-xs"
          style={{
            width: MENU_WIDTH,
            zIndex: 1000, // above the floating gauges and the Jarvis orb
            left: Math.max(8, Math.min(menu.x, window.innerWidth - MENU_WIDTH - 8)),
            top: Math.max(8, Math.min(menu.y, window.innerHeight - 300)),
          }}
          onClick={(e) => e.stopPropagation()}
        >
          <MenuItem onClick={() => { setMenu(null); onOpen(menu.artifact); }}>Open</MenuItem>
          <MenuItem onClick={() => { setMenu(null); void download(menu.artifact); }}>
            Download (.{mainFile(menu.artifact.type)?.ext ?? 'file'})
          </MenuItem>
          <MenuItem onClick={() => { setMenu(null); void copy(menu.artifact); }}>Copy content</MenuItem>
          {latestDriveLink(menu.artifact.drive) && (
            <>
              <MenuItem onClick={() => { setMenu(null); void copyDriveLink(menu.artifact); }}>Copy Drive link</MenuItem>
              <MenuItem
                onClick={() => {
                  const link = latestDriveLink(menu.artifact.drive);
                  setMenu(null);
                  if (link) window.open(link.url, '_blank', 'noopener,noreferrer');
                }}
              >
                Open on Drive
              </MenuItem>
            </>
          )}
          {onPublish && (
            <MenuItem onClick={() => { setMenu(null); void publish(menu.artifact); }}>
              {latestDriveLink(menu.artifact.drive) ? 'Publish this version on Drive again…' : 'Publish on Drive…'}
            </MenuItem>
          )}
          <div className="px-2 pt-1 text-[10px] uppercase" style={{ color: 'var(--color-text-tertiary)' }}>Move to</div>
          {menu.artifact.folder && <MenuItem onClick={() => { setMenu(null); void act(() => moveArtifact(menu.artifact.id, null)); }}>Top (no folder)</MenuItem>}
          {folders.filter((f) => f.id !== menu.artifact.folder).map((f) => (
            <MenuItem key={f.id} onClick={() => { setMenu(null); void act(() => moveArtifact(menu.artifact.id, f.id)); }}>
              {f.name}
            </MenuItem>
          ))}
          {folders.length === 0 && <div className="px-2 py-1" style={{ color: 'var(--color-text-tertiary)' }}>No folder yet: use “New folder”.</div>}
          <MenuItem danger onClick={() => { setMenu(null); void askDelete(menu.artifact); }}>Move to trash…</MenuItem>
        </div>,
        document.querySelector('.wb-root') ?? document.body,
      )}

      {plan && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60">
          <div role="alertdialog" aria-label="Move to trash" className="metal-panel max-w-sm rounded-md p-4 text-xs">
            <p className="mb-2 font-semibold" style={{ color: 'var(--color-text)' }}>Move “{plan.plan.summary.title}” to the trash?</p>
            <p className="mb-3" style={{ color: 'var(--color-text-secondary)' }}>
              {plan.plan.summary.versions === 1 ? '1 version goes' : `${plan.plan.summary.versions} versions go`} to <code>~/.jarvis-trash</code>: you can get {plan.plan.summary.versions === 1 ? 'it' : 'them'} back from there.
              {plan.plan.summary.published > 0 && ` The ${plan.plan.summary.published === 1 ? 'copy' : `${plan.plan.summary.published} copies`} already published on Google Drive ${plan.plan.summary.published === 1 ? 'stays' : 'stay'} there (and the links keep working).`}
            </p>
            <div className="flex justify-end gap-2">
              <button type="button" className="metal-btn" onClick={() => setPlan(null)}>Cancel</button>
              <button type="button" className="metal-btn" onClick={() => void confirmDelete()}>Move to trash</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function driveCopiedNotice(a: ArtifactSummary): string {
  return latestDriveLink(a.drive)?.public
    ? 'Drive link copied: anyone with it can read the file. Paste it in Discord or Slack.'
    : 'Drive link copied, but only you can open it (it was published as private).';
}

function MenuItem({ children, onClick, danger = false }: { children: React.ReactNode; onClick: () => void; danger?: boolean }) {
  return (
    <button
      type="button"
      role="menuitem"
      className="rounded px-2 py-1 text-left hover:bg-white/10"
      style={{ color: danger ? 'var(--color-error)' : 'var(--color-text)' }}
      onClick={onClick}
    >
      {children}
    </button>
  );
}

function FolderNameInput({
  value,
  onChange,
  onSubmit,
  onCancel,
}: {
  value: string;
  onChange: (v: string) => void;
  onSubmit: () => void;
  onCancel: () => void;
}) {
  const done = useRef(false); // Enter or Escape already answered: the blur that follows does nothing
  return (
    <input
      autoFocus
      aria-label="Folder name"
      className="min-w-0 flex-1 rounded px-1.5 py-0.5 text-xs"
      style={{ background: '#050607', color: 'var(--color-text)', border: '1px solid var(--color-accent)' }}
      value={value}
      maxLength={60}
      placeholder="Folder name"
      onChange={(e) => onChange(e.target.value)}
      onKeyDown={(e) => {
        if (e.key === 'Enter') {
          done.current = true;
          onSubmit();
        }
        if (e.key === 'Escape') {
          done.current = true;
          onCancel();
        }
      }}
      onBlur={() => {
        if (!done.current) onSubmit();
      }}
    />
  );
}
