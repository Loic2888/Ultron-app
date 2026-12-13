import { useEffect, useRef, useState } from 'react';
import { FitAddon } from '@xterm/addon-fit';
import { Terminal } from '@xterm/xterm';
import '@xterm/xterm/css/xterm.css';

import { WorkspaceError } from '../../lib/workspaceApi';
import { closeShell, openShell, resizeShell, sendInput, streamOutput } from '../../lib/terminalApi';
import { describeFailure } from './terminalProtocol';

type Status = 'connecting' | 'ready' | 'closed' | 'failed';

/**
 * One shell in the browser: xterm.js on the front, a PTY on the server.
 * Stays mounted while hidden so the shell keeps running when you switch tabs.
 */
export function TerminalView({
  active,
  cwd,
  shell,
  onShell,
}: {
  active: boolean;
  cwd?: string;
  /** The server shell this tab was attached to before a page reload, if it is still there. */
  shell?: string;
  /** Called with the id of the shell this tab is now attached to (to remember it). */
  onShell?: (id: string) => void;
}) {
  // Read once, when the tab first mounts: later ids are the ones this view opened itself.
  const restoreRef = useRef<string | undefined>(shell);
  const onShellRef = useRef(onShell);
  onShellRef.current = onShell;
  const hostRef = useRef<HTMLDivElement | null>(null);
  const termRef = useRef<Terminal | null>(null);
  const fitRef = useRef<FitAddon | null>(null);
  // Set by the connection below: where typed keys and new sizes go.
  const inputRef = useRef<((data: string) => void) | null>(null);
  const resizeRef = useRef<((cols: number, rows: number) => void) | null>(null);
  const statusRef = useRef<Status>('connecting');
  const [status, setStatusState] = useState<Status>('connecting');
  const [message, setMessage] = useState('');
  const [attempt, setAttempt] = useState(0);

  const setStatus = (next: Status) => {
    statusRef.current = next;
    setStatusState(next);
  };

  // The terminal itself: created once, disposed on unmount.
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const term = new Terminal({
      cursorBlink: true,
      scrollback: 5000,
      fontSize: 13,
      fontFamily: "'IBM Plex Mono', 'JetBrains Mono', ui-monospace, monospace",
      theme: {
        background: '#07090b',
        foreground: '#ededef',
        cursor: '#ef4444',
        selectionBackground: 'rgba(239, 68, 68, 0.28)',
      },
    });
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(host);
    termRef.current = term;
    fitRef.current = fit;

    const safeFit = () => {
      // Hidden tabs have no size; fitting them would produce NaN.
      if (host.clientWidth > 0 && host.clientHeight > 0) {
        try {
          fit.fit();
        } catch {
          // the renderer is not ready yet; the next resize retries
        }
      }
    };
    safeFit();

    // Clipboard: Ctrl+V / Ctrl+Shift+V paste, Ctrl+C copies when text is
    // selected (otherwise it stays the interrupt key), and a right click copies
    // the selection or, with none, pastes — like Windows Terminal.
    const pasteFromClipboard = () => {
      navigator.clipboard
        .readText()
        .then((text) => {
          if (text) term.paste(text);
        })
        .catch(() => {
          // clipboard access refused by the browser: nothing to paste
        });
    };
    const copySelection = () => {
      const text = term.getSelection();
      if (text) void navigator.clipboard.writeText(text).catch(() => undefined);
      return text.length > 0;
    };
    term.attachCustomKeyEventHandler((e) => {
      if (e.type !== 'keydown' || !(e.ctrlKey || e.metaKey) || e.altKey) return true;
      const key = e.key.toLowerCase();
      if (key === 'v') {
        e.preventDefault();
        pasteFromClipboard();
        return false;
      }
      if (key === 'c' && (e.shiftKey || term.hasSelection())) {
        e.preventDefault();
        copySelection();
        return false;
      }
      return true;
    });
    const onContextMenu = (e: MouseEvent) => {
      e.preventDefault();
      if (!copySelection()) pasteFromClipboard();
    };
    host.addEventListener('contextmenu', onContextMenu);

    const data = term.onData((d) => inputRef.current?.(d));
    const size = term.onResize(({ cols, rows }) => resizeRef.current?.(cols, rows));
    const observer = new ResizeObserver(safeFit);
    observer.observe(host);

    return () => {
      observer.disconnect();
      host.removeEventListener('contextmenu', onContextMenu);
      data.dispose();
      size.dispose();
      term.dispose();
      termRef.current = null;
      fitRef.current = null;
    };
  }, []);

  // The connection: restarts when the user presses "Reconnect".
  useEffect(() => {
    const abort = new AbortController();
    let cancelled = false;
    let shellId: string | null = null;
    let restoredId: string | null = null; // the shell found again after a reload
    const term = termRef.current;

    const fail = (reason: string) => {
      if (cancelled) return;
      setMessage(reason);
      setStatus('failed');
    };
    const explain = (e: unknown) =>
      e instanceof WorkspaceError ? describeFailure(e.status) + (e.status === 403 ? '' : ` (${e.message})`) : describeFailure(null);

    // Typed keys leave one request at a time and in order; keys typed while a
    // request is in flight travel together in the next one.
    let pending = '';
    let sending = false;
    const flush = async () => {
      if (sending || !shellId) return;
      sending = true;
      while (pending && !cancelled) {
        const chunk = pending;
        pending = '';
        try {
          await sendInput(shellId, chunk);
        } catch (e) {
          if (e instanceof WorkspaceError && (e.status === 404 || e.status === 409)) break;
        }
      }
      sending = false;
    };

    const run = async () => {
      setStatus('connecting');
      setMessage('');
      term?.reset();

      // After a page reload the tab remembers its shell: re-attach to it (the server
      // replays what it kept of the output) instead of starting a new one.
      // (Kept until used up, and never reused by "Reconnect": React's development mode
      // runs this effect twice and the second run must find the same shell.)
      let reattached = false;
      if (attempt === 0 && restoreRef.current) {
        shellId = restoreRef.current;
        restoredId = restoreRef.current;
        reattached = true;
      }

      // Starting the shell is one quick request; if the server never answers
      // (stuck proxy, old server), say so instead of "Connecting…" forever.
      const start = async (): Promise<string | null> => {
        const startTimer = window.setTimeout(() => abort.abort(), 45000);
        let opened: string;
        try {
          opened = await openShell(cwd, term?.cols ?? 80, term?.rows ?? 24, abort.signal);
        } catch (e) {
          window.clearTimeout(startTimer);
          if (cancelled) return null;
          fail(
            abort.signal.aborted
              ? 'The terminal did not answer within 45 seconds. Press Reconnect; if it keeps happening, restart jarvis gui.'
              : explain(e),
          );
          return null;
        }
        window.clearTimeout(startTimer);
        shellId = opened;
        if (cancelled) {
          void closeShell(opened);
          return null;
        }
        onShellRef.current?.(opened);
        return opened;
      };
      if (!reattached) {
        const first = await start();
        if (!first) return;
      }
      let id = shellId as unknown as string;
      inputRef.current = (d) => {
        if (statusRef.current !== 'ready') return;
        pending += d;
        void flush();
      };
      resizeRef.current = (cols, rows) => {
        if (statusRef.current === 'ready') void resizeShell(id, cols, rows);
      };

      // Read the output; if the connection drops, resume where it stopped.
      let after = -1;
      let exited = false;
      let failures = 0;
      while (!cancelled && !exited) {
        try {
          await streamOutput(
            id,
            after,
            {
              onOpen: () => {
                failures = 0;
                if (statusRef.current !== 'ready') {
                  setStatus('ready');
                  fitRef.current?.fit();
                }
              },
              onLines: (lines) => {
                const t = termRef.current;
                for (const line of lines) {
                  if ('exit' in line) {
                    exited = true;
                    t?.write(`\r\n\x1b[2m[process exited with code ${line.exit}]\x1b[0m\r\n`);
                    setStatus('closed');
                  } else {
                    after = line.seq;
                    t?.write(line.data);
                  }
                }
              },
            },
            abort.signal,
          );
          if (!exited && !cancelled) await new Promise((r) => window.setTimeout(r, 500));
        } catch (e) {
          if (cancelled) return;
          if (e instanceof WorkspaceError && e.status === 404) {
            if (reattached) {
              // The server forgot this shell (restart, or left alone for too long): start a new one.
              reattached = false;
              restoredId = null;
              restoreRef.current = undefined;
              term?.write('\r\n\x1b[2m[the previous shell is gone: new shell]\x1b[0m\r\n');
              const fresh = await start();
              if (!fresh) return;
              id = fresh;
              after = -1;
              continue;
            }
            return fail('This terminal no longer exists on the server.');
          }
          failures += 1;
          if (failures > 5) return fail(explain(e));
          await new Promise((r) => window.setTimeout(r, Math.min(1000 * failures, 4000)));
        }
      }
    };

    void run();
    return () => {
      cancelled = true;
      abort.abort();
      inputRef.current = null;
      resizeRef.current = null;
      // A shell found again after a reload is not closed here (a development double-run
      // would kill it); closing its tab closes it (see Workbench).
      if (shellId && shellId !== restoredId) void closeShell(shellId);
    };
  }, [attempt, cwd]);

  // Give the keyboard to the terminal that just became visible.
  useEffect(() => {
    if (!active) return;
    const frame = requestAnimationFrame(() => {
      const host = hostRef.current;
      if (host && host.clientWidth > 0) {
        try {
          fitRef.current?.fit();
        } catch {
          // ignore: retried on the next resize
        }
      }
      termRef.current?.focus();
    });
    return () => cancelAnimationFrame(frame);
  }, [active]);

  return (
    <div className="relative h-full w-full" style={{ background: '#07090b' }}>
      <div ref={hostRef} className="h-full w-full p-2" />
      {status !== 'ready' && (
        <div
          className="absolute right-3 top-3 flex items-center gap-2 rounded-md px-3 py-1.5 text-xs"
          style={{
            background: 'rgba(5, 6, 7, 0.88)',
            border: '1px solid #000',
            boxShadow: 'inset 0 1px 0 rgba(255,255,255,0.08)',
            color: status === 'failed' ? 'var(--color-error)' : 'var(--color-text-secondary)',
            maxWidth: '70%',
          }}
          role="status"
        >
          <span>
            {status === 'connecting' && 'Connecting…'}
            {status === 'closed' && 'Terminal closed'}
            {status === 'failed' && message}
          </span>
          {status !== 'connecting' && (
            <button type="button" className="metal-btn text-xs" onClick={() => setAttempt((a) => a + 1)}>
              Reconnect
            </button>
          )}
        </div>
      )}
    </div>
  );
}
