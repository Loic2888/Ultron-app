import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router';
import { ArrowLeft, ArrowRight, Maximize2, Minimize2, RotateCw, X } from 'lucide-react';

import {
  type FrameLine,
  type InputMessage,
  type PageState,
  closeBrowser,
  listBrowsers,
  navigateBrowser,
  openBrowser,
  resizeBrowserView,
  sendBrowserInput,
  streamFrames,
} from '../../lib/browserApi';
import { WorkspaceError } from '../../lib/workspaceApi';
import {
  MAX_PENDING_MOVES,
  buttonName,
  displayAddress,
  fitView,
  keyMessage,
  modifiersOf,
  pointOnPage,
  sameView,
} from './browserModel';
import { useWorkspace } from './workspaceStore';

type Phase = 'starting' | 'running' | 'blocked' | 'closed' | 'replaced' | 'error';

/** A browser being opened for a tab: a second mount (dev double effect, tab switch) joins it. */
const opening = new Map<string, Promise<string>>();

const tabExists = (repo: string, tabId: number): boolean =>
  !!useWorkspace.getState().sessions[repo]?.tabs.some((t) => t.id === tabId);

const storedBrowser = (repo: string, tabId: number): string | undefined =>
  useWorkspace.getState().sessions[repo]?.tabs.find((t) => t.id === tabId)?.browser;

const sleep = (ms: number, signal: AbortSignal) =>
  new Promise<void>((resolve) => {
    const t = setTimeout(resolve, ms);
    signal.addEventListener('abort', () => (clearTimeout(t), resolve()), { once: true });
  });

/** The id of this tab's browser: the one remembered if the server still has it, else a new one. */
async function browserFor(repo: string, tabId: number, forceNew: boolean): Promise<string> {
  const key = `${repo}:${tabId}`;
  const joined = opening.get(key);
  if (joined) return joined;
  const job = (async () => {
    const known = forceNew ? undefined : storedBrowser(repo, tabId);
    if (known && (await listBrowsers()).some((b) => b.id === known && b.alive)) return known;
    const id = (await openBrowser()).id;
    useWorkspace.getState().setBrowserId(repo, tabId, id);
    // The tab was closed while the browser was starting: nobody will ever close it.
    if (!tabExists(repo, tabId)) void closeBrowser(id);
    return id;
  })().finally(() => opening.delete(key));
  opening.set(key, job);
  return job;
}

/** The Browser tab: the page of a Chromium owned by the server, with an address bar. */
export default function BrowserView({ repo, tabId }: { repo: string; tabId: number }) {
  const navigate = useNavigate();
  const [phase, setPhase] = useState<Phase>('starting');
  const [message, setMessage] = useState('');
  const [page, setPage] = useState<PageState | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [note, setNote] = useState('');
  const [dismissed, setDismissed] = useState('');
  const [fullscreen, setFullscreen] = useState(false);
  const [attempt, setAttempt] = useState(0);

  const rootRef = useRef<HTMLDivElement>(null);
  const surfaceRef = useRef<HTMLDivElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  const idRef = useRef<string | null>(null);
  const forceNew = useRef(false);
  const frameSize = useRef({ width: 0, height: 0 });
  const askedView = useRef({ width: 0, height: 0 });
  const chain = useRef<Promise<unknown>>(Promise.resolve());
  const pending = useRef(0);
  const lastMove = useRef(0);
  const phaseRef = useRef<Phase>('starting');
  phaseRef.current = phase;

  const store = useWorkspace.getState;

  // -- connection: find or start the browser, then follow its frames -----------------

  useEffect(() => {
    const ac = new AbortController();
    let ended = false;
    let retries = 0;

    const onLine = (line: FrameLine) => {
      if (line.type === 'frame') {
        if (imgRef.current) imgRef.current.src = `data:image/jpeg;base64,${line.data}`;
        frameSize.current = { width: line.width, height: line.height };
        retries = 0;
        if (phaseRef.current !== 'running') setPhase('running');
      } else if (line.type === 'state') {
        const { type: _type, ...state } = line;
        void _type;
        setPage(state);
        // a blank page, or a title that is only the address, names nothing: the tab stays "Browser"
        const named = state.title && state.title !== state.url && !state.title.startsWith(state.url) ? state.title : '';
        store().setBrowserTitle(repo, tabId, named);
      } else if (line.type === 'replaced') {
        ended = true;
        setPhase('replaced');
      } else if (line.type === 'closed') {
        ended = true;
        setPhase('closed');
      }
    };

    void (async () => {
      setPhase('starting');
      setMessage('');
      let id: string;
      try {
        id = await browserFor(repo, tabId, forceNew.current);
        forceNew.current = false;
      } catch (err) {
        if (ac.signal.aborted) return;
        const status = err instanceof WorkspaceError ? err.status : 0;
        setMessage(err instanceof Error ? err.message : 'Could not start the browser.');
        setPhase(status === 409 ? 'blocked' : 'error');
        return;
      }
      if (ac.signal.aborted) return;
      idRef.current = id;
      askedView.current = { width: 0, height: 0 };
      while (!ac.signal.aborted && !ended) {
        try {
          await streamFrames(id, onLine, ac.signal);
        } catch (err) {
          if (ac.signal.aborted) return;
          if (err instanceof WorkspaceError && err.status === 404) {
            setPhase('closed');
            return;
          }
        }
        if (ended || ac.signal.aborted) return;
        retries += 1;
        if (retries > 5) {
          setMessage('Lost the connection to the browser.');
          setPhase('error');
          return;
        }
        await sleep(Math.min(1000 * retries, 5000), ac.signal);
      }
    })();

    return () => ac.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [repo, tabId, attempt]);

  // -- the page takes the size of the area, so one picture pixel is one screen pixel ---

  useEffect(() => {
    const el = surfaceRef.current;
    if (!el || phase !== 'running') return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const apply = () => {
      const id = idRef.current;
      const rect = el.getBoundingClientRect();
      if (!id || rect.width < 1 || rect.height < 1) return;
      const want = fitView(rect);
      if (sameView(want, askedView.current)) return;
      askedView.current = want;
      void resizeBrowserView(id, want.width, want.height).catch(() => undefined);
    };
    const observer = new ResizeObserver(() => {
      clearTimeout(timer);
      timer = setTimeout(apply, 250);
    });
    observer.observe(el);
    apply();
    return () => {
      clearTimeout(timer);
      observer.disconnect();
    };
  }, [phase]);

  useEffect(() => {
    const onChange = () => setFullscreen(document.fullscreenElement === rootRef.current);
    document.addEventListener('fullscreenchange', onChange);
    return () => document.removeEventListener('fullscreenchange', onChange);
  }, []);

  // -- input: one request per event, in order; mouse moves are dropped when behind ----

  const send = useCallback((message: InputMessage, droppable = false) => {
    const id = idRef.current;
    if (!id || (droppable && pending.current >= MAX_PENDING_MOVES)) return;
    pending.current += 1;
    chain.current = chain.current
      .then(() => sendBrowserInput(id, message))
      .catch((err) => {
        if (err instanceof WorkspaceError && err.status === 404) setPhase('closed');
      })
      .finally(() => {
        pending.current -= 1;
      });
  }, []);

  const pointOf = (e: { clientX: number; clientY: number }) => {
    const img = imgRef.current;
    if (!img) return null;
    const size = frameSize.current.width ? frameSize.current : { width: page?.width ?? 0, height: page?.height ?? 0 };
    return pointOnPage(e.clientX, e.clientY, img.getBoundingClientRect(), size);
  };

  const onMouse = (action: 'down' | 'up', e: React.MouseEvent) => {
    const p = pointOf(e);
    if (!p) return;
    if (action === 'down') surfaceRef.current?.focus();
    send({
      kind: 'mouse',
      action,
      ...p,
      button: buttonName(e.button),
      clicks: Math.max(1, Math.min(3, e.detail || 1)),
      modifiers: modifiersOf(e),
    });
  };

  const onMove = (e: React.MouseEvent) => {
    const now = performance.now();
    if (now - lastMove.current < 33) return;
    lastMove.current = now;
    const p = pointOf(e);
    if (p) send({ kind: 'mouse', action: 'move', ...p, modifiers: modifiersOf(e) }, true);
  };

  // Wheel must be a non-passive listener to stop the page behind from scrolling.
  useEffect(() => {
    const el = surfaceRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      const p = pointOf(e);
      if (!p) return;
      e.preventDefault();
      const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 800 : 1;
      send({ kind: 'mouse', action: 'wheel', ...p, dx: e.deltaX * unit, dy: e.deltaY * unit, modifiers: modifiersOf(e) });
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [send, page?.width, page?.height, phase]);

  const onKey = (action: 'down' | 'up', e: React.KeyboardEvent) => {
    const msg = keyMessage(e, action);
    if (!msg) return;
    e.preventDefault();
    e.stopPropagation();
    send(msg);
  };

  const onPaste = (e: React.ClipboardEvent) => {
    const text = e.clipboardData.getData('text/plain');
    e.preventDefault();
    if (text) send({ kind: 'text', text: text.slice(0, 20000) });
  };

  // -- address bar and buttons --------------------------------------------------------

  const go = (target: { url: string } | { action: 'back' | 'forward' | 'reload' | 'stop' }) => {
    const id = idRef.current;
    if (!id) return;
    setNote('');
    navigateBrowser(id, target).catch((err) => setNote(err instanceof Error ? err.message : 'Could not do that.'));
  };

  const toggleFullscreen = () => {
    if (document.fullscreenElement) void document.exitFullscreen();
    else void rootRef.current?.requestFullscreen?.();
  };

  const retry = (fresh: boolean) => {
    forceNew.current = fresh;
    setAttempt((n) => n + 1);
  };

  const address = draft ?? displayAddress(page?.url ?? '');
  const dialogKey = page?.dialog ? `${page.url}|${page.dialog}` : '';
  const btn = { padding: '0.2rem 0.4rem' } as const;

  return (
    <div ref={rootRef} className="h-full flex flex-col min-h-0" style={{ background: '#050506' }}>
      <div className="flex items-center gap-1 px-2 py-1.5 shrink-0">
        <button type="button" className="metal-btn" style={btn} aria-label="Back" title="Back" disabled={!page?.can_back} onClick={() => go({ action: 'back' })}>
          <ArrowLeft size={14} />
        </button>
        <button type="button" className="metal-btn" style={btn} aria-label="Forward" title="Forward" disabled={!page?.can_forward} onClick={() => go({ action: 'forward' })}>
          <ArrowRight size={14} />
        </button>
        <button
          type="button"
          className="metal-btn"
          style={btn}
          aria-label={page?.loading ? 'Stop loading' : 'Reload'}
          title={page?.loading ? 'Stop loading' : 'Reload'}
          disabled={phase !== 'running'}
          onClick={() => go({ action: page?.loading ? 'stop' : 'reload' })}
        >
          {page?.loading ? <X size={14} /> : <RotateCw size={14} />}
        </button>
        <form
          className="flex-1 min-w-0"
          onSubmit={(e) => {
            e.preventDefault();
            const text = (draft ?? '').trim();
            setDraft(null);
            if (text) go({ url: text });
            surfaceRef.current?.focus();
          }}
        >
          <input
            aria-label="Address"
            className="w-full text-xs rounded px-2 py-1"
            style={{ background: '#0b0b0d', color: 'var(--color-text)', border: '1px solid #26262b' }}
            placeholder="Type an address"
            spellCheck={false}
            autoComplete="off"
            disabled={phase !== 'running'}
            value={address}
            onFocus={(e) => e.currentTarget.select()}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={() => setDraft(null)}
          />
        </form>
        <button
          type="button"
          className="metal-btn"
          style={btn}
          aria-label={fullscreen ? 'Leave full screen' : 'Full screen'}
          title={fullscreen ? 'Leave full screen (Esc)' : 'Full screen'}
          onClick={toggleFullscreen}
        >
          {fullscreen ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
        </button>
      </div>
      <div className="h-0.5 shrink-0" style={{ background: page?.loading ? 'var(--color-accent)' : 'transparent' }} aria-hidden />

      {note && (
        <div role="alert" className="text-xs px-3 py-1" style={{ color: 'var(--color-warning, #f59e0b)' }}>
          {note}
        </div>
      )}
      {dialogKey && dismissed !== dialogKey && (
        <div className="text-xs px-3 py-1 flex items-center gap-2" style={{ color: 'var(--color-text-secondary)' }}>
          The page showed a {page?.dialog} dialog; it was dismissed.
          <button type="button" className="underline" onClick={() => setDismissed(dialogKey)}>
            OK
          </button>
        </div>
      )}

      <div
        ref={surfaceRef}
        role="application"
        aria-label="Web page. Keys and mouse go to the page; click the address bar to leave it."
        tabIndex={0}
        className="relative flex-1 min-h-0 outline-none"
        style={{ cursor: phase === 'running' ? 'default' : 'auto' }}
        onMouseDown={(e) => onMouse('down', e)}
        onMouseUp={(e) => onMouse('up', e)}
        onMouseMove={onMove}
        onContextMenu={(e) => e.preventDefault()}
        onKeyDown={(e) => onKey('down', e)}
        onKeyUp={(e) => onKey('up', e)}
        onPaste={onPaste}
        onCompositionEnd={(e) => {
          if (e.data) send({ kind: 'text', text: e.data });
        }}
      >
        <img
          ref={imgRef}
          alt=""
          draggable={false}
          className="absolute inset-0 w-full h-full select-none"
          style={{ objectFit: 'fill', pointerEvents: 'none', visibility: phase === 'running' ? 'visible' : 'hidden' }}
        />
        {phase !== 'running' && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 text-center px-6" style={{ color: 'var(--color-text-secondary)' }}>
            <p className="text-sm">
              {phase === 'starting' && 'Starting the browser…'}
              {phase === 'blocked' && (message || 'The browser is off.')}
              {phase === 'closed' && 'This browser was closed. It stops after 30 minutes without use, or when the server restarts.'}
              {phase === 'replaced' && 'This browser is shown in another window.'}
              {phase === 'error' && (message || 'The browser is not available.')}
            </p>
            {phase === 'blocked' && (
              <button type="button" className="metal-btn text-xs" onClick={() => navigate('/settings')}>
                Open Settings
              </button>
            )}
            {phase === 'closed' && (
              <button type="button" className="metal-btn text-xs" onClick={() => retry(true)}>
                Open a new browser
              </button>
            )}
            {phase === 'replaced' && (
              <button type="button" className="metal-btn text-xs" onClick={() => retry(false)}>
                Show it here
              </button>
            )}
            {phase === 'error' && (
              <button type="button" className="metal-btn text-xs" onClick={() => retry(false)}>
                Try again
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
