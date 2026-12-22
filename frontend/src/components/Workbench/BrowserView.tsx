import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router';
import { ArrowLeft, ArrowRight, Hand, Maximize2, MessageSquare, Minimize2, MousePointerClick, RotateCw, X } from 'lucide-react';

import { interrupt as interruptChat } from '../../lib/claudeApi';
import {
  type BrowserInfo,
  type FrameLine,
  type GuideView,
  type InputMessage,
  type PageState,
  closeBrowser,
  controlBrowser,
  dismissGuide,
  listBrowsers,
  navigateBrowser,
  openBrowser,
  resizeBrowserView,
  sendBrowserInput,
  skipGuide,
  streamFrames,
} from '../../lib/browserApi';
import { WorkspaceError } from '../../lib/workspaceApi';
import {
  CHAT_WIDTH,
  MAX_PENDING_MOVES,
  buttonName,
  clampChatWidth,
  displayAddress,
  fitView,
  keyMessage,
  modifiersOf,
  pointOnPage,
  sameView,
  windowStatus,
} from './browserModel';
import { GuideOverlay } from './GuideOverlay';
import { useClaude } from './claudeStore';
import { newChatKey } from './workspaceModel';
import { useWorkspace } from './workspaceStore';

const ClaudeChat = lazy(() => import('./ClaudeChat'));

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
  // The Claude Code chat linked to this page, and what it may do on it.
  const chatKey = useWorkspace((st) => st.sessions[repo]?.tabs.find((t) => t.id === tabId)?.chat);
  const browserId = useWorkspace((st) => st.sessions[repo]?.tabs.find((t) => t.id === tabId)?.browser);
  const [chatOpen, setChatOpen] = useState(!!chatKey);
  // An address a link asked this tab to open (consumed once the browser is ready).
  const openUrl = useWorkspace((st) => st.sessions[repo]?.tabs.find((t) => t.id === tabId)?.openUrl);
  const [chatWidth, setChatWidth] = useState(() => {
    const saved = Number(localStorage.getItem('openjarvis.browser.chatWidth'));
    return saved > 0 ? saved : CHAT_WIDTH.default;
  });
  const [ctl, setCtl] = useState<Pick<BrowserInfo, 'mode' | 'paused'>>({ mode: 'guide', paused: false });
  const [pauseReason, setPauseReason] = useState('');
  // This browser keeps its sign-ins: a linked window would see the signed-in sites.
  const [keepsProfile, setKeepsProfile] = useState(false);
  // What the linked window points at, and the size to draw it at.
  const [guide, setGuide] = useState<GuideView | null>(null);
  const [area, setArea] = useState({ width: 0, height: 0 });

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
        setCtl({ mode: state.mode, paused: state.paused });
        setPauseReason(state.pause_reason);
        // a blank page, or a title that is only the address, names nothing: the tab stays "Browser"
        const named = state.title && state.title !== state.url && !state.title.startsWith(state.url) ? state.title : '';
        store().setBrowserTitle(repo, tabId, named);
      } else if (line.type === 'guide') {
        setGuide(line.guide);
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
      setGuide(null);
      askedView.current = { width: 0, height: 0 };
      void listBrowsers()
        .then((all) => {
          const info = all.find((b) => b.id === id);
          if (info && !ac.signal.aborted) {
            setCtl({ mode: info.mode, paused: info.paused });
            setKeepsProfile(info.persistent === true);
          }
        })
        .catch(() => undefined);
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
    const measure = () => {
      const r = el.getBoundingClientRect();
      setArea((a) => (a.width === r.width && a.height === r.height ? a : { width: r.width, height: r.height }));
    };
    const observer = new ResizeObserver(() => {
      measure(); // the ring follows the size at once ; the page takes its new size a moment later
      clearTimeout(timer);
      timer = setTimeout(apply, 250);
    });
    observer.observe(el);
    measure();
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

  // A link of a Claude message sent us somewhere: go there as soon as the browser runs.
  useEffect(() => {
    const id = idRef.current;
    if (!openUrl || phase !== 'running' || !id) return;
    setNote(''); // the last refusal (a file it cannot show) is not about this address
    store().clearBrowserUrl(repo, tabId);
    navigateBrowser(id, { url: openUrl }).catch((err) =>
      setNote(err instanceof Error ? err.message : 'Could not open that address.'),
    );
    surfaceRef.current?.focus();
  }, [openUrl, phase]); // eslint-disable-line react-hooks/exhaustive-deps

  // The chat shares the page of this tab (again when the tab gets another browser).
  useEffect(() => {
    if (chatKey && browserId) void useClaude.getState().setBrowserLink(chatKey, browserId);
  }, [chatKey, browserId]);

  const openChat = () => {
    if (!chatKey) store().setBrowserChat(repo, tabId, newChatKey());
    setChatOpen(true);
  };

  const control = (change: { mode?: 'guide' | 'act'; paused?: boolean }) => {
    const id = idRef.current;
    if (!id) return;
    controlBrowser(id, change)
      .then((info) => setCtl({ mode: info.mode, paused: info.paused }))
      .catch((err) => setNote(err instanceof Error ? err.message : 'Could not change that.'));
  };

  // "I take over": the window loses the browser at once and its task is interrupted.
  const takeOver = () => {
    control({ paused: true });
    const sessionId = chatKey ? useClaude.getState().chats[chatKey]?.sessionId : null;
    if (sessionId) void interruptChat(sessionId).catch(() => undefined);
  };

  const address = draft ?? displayAddress(page?.url ?? '');
  const dialogKey = page?.dialog ? `${page.url}|${page.dialog}` : '';
  const btn = { padding: '0.2rem 0.4rem' } as const;

  return (
    <div ref={rootRef} className="h-full flex min-h-0" style={{ background: '#050506' }}>
     <div className="flex-1 min-w-0 flex flex-col min-h-0">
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
        {keepsProfile && (
          <span
            className="text-xs px-1.5 py-0.5 rounded"
            style={{ border: '1px solid var(--color-warning, #f59e0b)', color: 'var(--color-warning, #f59e0b)' }}
            title="This browser keeps its sign-ins. A linked Claude Code window can see the sites you are signed in to."
          >
            Signed-in profile
          </span>
        )}
        {chatKey && (
          <>
            <button
              type="button"
              className="metal-btn text-xs flex items-center gap-1"
              style={btn}
              aria-pressed={ctl.paused}
              aria-label={ctl.paused ? 'Give the browser back to Claude' : 'Take over: stop Claude on this page'}
              title={
                ctl.paused
                  ? 'You have the browser: Claude sees nothing. Click to give it back.'
                  : 'Stop Claude now and take the browser: it can neither act nor look until you give it back.'
              }
              disabled={!browserId}
              onClick={() => (ctl.paused ? control({ paused: false }) : takeOver())}
            >
              <Hand size={14} />
              {ctl.paused ? 'Give back' : 'Take over'}
            </button>
            <button
              type="button"
              className="metal-btn text-xs flex items-center gap-1"
              style={btn}
              aria-pressed={ctl.mode === 'act'}
              aria-label={ctl.mode === 'act' ? 'Claude may act: back to guide mode' : 'Guide mode: let Claude act'}
              title={
                ctl.mode === 'act'
                  ? 'Claude may click and type on this page. Click to go back to guide mode.'
                  : 'Guide mode: Claude can look at the page and tell you what to do, but cannot click or type. Click to let it act.'
              }
              disabled={!browserId || ctl.paused}
              onClick={() => control({ mode: ctl.mode === 'act' ? 'guide' : 'act' })}
            >
              <MousePointerClick size={14} />
              {ctl.paused ? 'Paused' : ctl.mode === 'act' ? 'Acting' : 'Guide'}
            </button>
          </>
        )}
        <button
          type="button"
          className="metal-btn"
          style={btn}
          aria-label={chatOpen && chatKey ? 'Hide the chat' : 'Chat with Claude about this page'}
          title={chatOpen && chatKey ? 'Hide the chat' : 'Chat with Claude Code about this page'}
          aria-pressed={chatOpen && !!chatKey}
          onClick={() => (chatOpen && chatKey ? setChatOpen(false) : openChat())}
        >
          <MessageSquare size={14} />
        </button>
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

      {ctl.paused && pauseReason === 'secret' && (
        <div role="alert" className="text-xs px-3 py-1" style={{ color: 'var(--color-warning, #f59e0b)' }}>
          A password field or a key may be on screen: Claude cannot see the page until you press Give back.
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
        {guide && phase === 'running' && !ctl.paused && page && (
          <GuideOverlay
            guide={guide}
            frame={{ width: page.width, height: page.height }}
            area={area}
            onDismiss={() => idRef.current && void dismissGuide(idRef.current).catch(() => undefined)}
            onNext={() => idRef.current && void skipGuide(idRef.current).catch(() => undefined)}
          />
        )}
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
              <div className="flex gap-2">
                <button type="button" className="metal-btn text-xs" onClick={() => navigate('/settings')}>
                  Open Settings
                </button>
                {openUrl && /^https?:\/\//i.test(openUrl) && (
                  <button
                    type="button"
                    className="metal-btn text-xs"
                    onClick={() => {
                      window.open(openUrl, '_blank', 'noopener,noreferrer');
                      store().clearBrowserUrl(repo, tabId);
                    }}
                  >
                    Open the link in your own browser
                  </button>
                )}
              </div>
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
      {chatOpen && chatKey && (
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="Resize the chat"
          aria-valuemin={CHAT_WIDTH.min}
          aria-valuenow={chatWidth}
          tabIndex={0}
          className="metal-splitter shrink-0"
          style={{ width: 6, cursor: 'col-resize', touchAction: 'none' }}
          onPointerDown={(e) => e.currentTarget.setPointerCapture(e.pointerId)}
          onPointerMove={(e) => {
            if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
            const box = rootRef.current?.getBoundingClientRect();
            if (box) setChatWidth(clampChatWidth(box.right - e.clientX, box.width));
          }}
          onPointerUp={() => localStorage.setItem('openjarvis.browser.chatWidth', String(chatWidth))}
          onKeyDown={(e) => {
            const step = e.key === 'ArrowLeft' ? 24 : e.key === 'ArrowRight' ? -24 : 0;
            if (!step) return;
            e.preventDefault();
            const total = rootRef.current?.getBoundingClientRect().width ?? 1280;
            const next = clampChatWidth(chatWidth + step, total);
            setChatWidth(next);
            localStorage.setItem('openjarvis.browser.chatWidth', String(next));
          }}
        />
      )}
      {chatOpen && chatKey && (
        <aside
          aria-label="Claude Code, linked to this page"
          className="shrink-0 flex flex-col min-h-0"
          style={{ width: chatWidth, maxWidth: '70%' }}
        >
          <div className="text-xs px-3 py-1.5 shrink-0" style={{ color: 'var(--color-text-tertiary)' }}>
            Claude Code · {windowStatus(ctl, pauseReason)}
          </div>
          <div className="flex-1 min-h-0">
            <Suspense fallback={<div className="p-3 text-xs">Starting Claude Code…</div>}>
              <ClaudeChat key={chatKey} chatKey={chatKey} cwd={repo} />
            </Suspense>
          </div>
        </aside>
      )}
    </div>
  );
}
