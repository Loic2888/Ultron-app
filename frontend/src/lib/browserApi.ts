/** Settings of the headless browser of the Claude Code windows (server/browser_routes.py). */
import { WorkspaceError, authedFetch, describeStatus } from './workspaceApi';

/** What the kept profile (the sign-ins of the Browser tab) holds on disk. */
export interface ProfileInfo {
  exists: boolean;
  files: number;
  mb: number;
}

export interface BrowserStatus {
  enabled: boolean;
  /** The Browser tab keeps its sign-ins between runs (off unless the owner turns it on). */
  persistent_profile: boolean;
  profile: ProfileInfo;
  available: boolean;
  problem: string;
  chromium: string | null;
  package: string;
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await authedFetch(path, init);
  if (!res.ok) {
    let detail: string | undefined;
    try {
      detail = ((await res.json()) as { detail?: string }).detail;
    } catch {
      // not JSON
    }
    throw new WorkspaceError(res.status, describeStatus(res.status, detail));
  }
  return (await res.json()) as T;
}

export const fetchBrowserStatus = () => call<BrowserStatus>('/v1/browser/settings');

const putSettings = (change: { enabled?: boolean; persistent_profile?: boolean }) =>
  call<BrowserStatus>('/v1/browser/settings', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(change),
  });

export const setBrowserEnabled = (enabled: boolean) => putSettings({ enabled });
export const setProfilePersistent = (persistent_profile: boolean) => putSettings({ persistent_profile });

/** Clearing the profile takes two steps: what will happen (and a one-shot token), then the move to the trash. */
export const prepareClearProfile = () =>
  call<{ token: string; expires_in: number; summary: ProfileInfo }>('/v1/browser/profile/prepare-clear', {
    method: 'POST',
  });

export const clearProfile = (token: string) =>
  call<{ moved_to: string; settings: BrowserStatus }>('/v1/browser/profile/clear', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token }),
  });

// ---- the Browser tab: one Chromium per tab, owned by the server -----------------

export interface BrowserInfo {
  id: string;
  started: number;
  idle_seconds: number;
  alive: boolean;
  /** What a linked Claude Code window may do: look only (guide) or click and type (act). */
  mode: 'guide' | 'act';
  /** The user took the browser back: every browser tool of the window is refused. */
  paused: boolean;
  /** This browser keeps its sign-ins (a linked window sees the sites you are signed in to). */
  persistent?: boolean;
}

export interface PageState {
  url: string;
  title: string;
  loading: boolean;
  can_back: boolean;
  can_forward: boolean;
  width: number;
  height: number;
  /** Kind of the JavaScript dialog the server dismissed, or ''. */
  dialog: string;
  /** What a linked Claude Code window may do, and whether the user took the browser back. */
  mode: 'guide' | 'act';
  paused: boolean;
  /** 'secret' when the browser was closed to the window automatically, '' otherwise. */
  pause_reason: string;
}

/** What the window points at: the step being shown (the page box is in page pixels). */
export interface GuideView {
  index: number;
  total: number;
  text: string;
  shape: 'circle' | 'box' | 'arrow';
  rect: { x: number; y: number; w: number; h: number };
  /** The element is outside the visible part of the page. */
  offscreen: boolean;
}

/** One line of the frame stream (`GET /v1/browser/{id}/frames`). */
export type FrameLine =
  | ({ type: 'state' } & PageState)
  | { type: 'frame'; seq: number; width: number; height: number; data: string }
  | { type: 'guide'; guide: GuideView | null }
  | { type: 'keepalive' }
  | { type: 'replaced' }
  | { type: 'closed' };

/** Input events the page can take (mirrors `InputBody` on the server). */
export type InputMessage =
  | { kind: 'mouse'; action: 'move' | 'down' | 'up' | 'wheel'; x: number; y: number; button?: string; clicks?: number; dx?: number; dy?: number; modifiers?: number }
  | { kind: 'key'; action: 'down' | 'up'; key: string; code?: string; modifiers?: number }
  | { kind: 'text'; text: string };

const isNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

/** Parses one stream line; garbage and unknown kinds give null. */
export function parseFrameLine(line: string): FrameLine | null {
  let v: Record<string, unknown> | null;
  try {
    v = JSON.parse(line) as Record<string, unknown> | null;
  } catch {
    return null;
  }
  if (!v || typeof v !== 'object') return null;
  switch (v.type) {
    case 'frame':
      return isNum(v.seq) && isNum(v.width) && isNum(v.height) && typeof v.data === 'string'
        ? { type: 'frame', seq: v.seq, width: v.width, height: v.height, data: v.data }
        : null;
    case 'state':
      return typeof v.url === 'string' && typeof v.title === 'string' && isNum(v.width) && isNum(v.height)
        ? {
            type: 'state',
            url: v.url,
            title: v.title,
            loading: v.loading === true,
            can_back: v.can_back === true,
            can_forward: v.can_forward === true,
            width: v.width,
            height: v.height,
            dialog: typeof v.dialog === 'string' ? v.dialog : '',
            mode: v.mode === 'act' ? 'act' : 'guide',
            paused: v.paused === true,
            pause_reason: v.pause_reason === 'secret' ? 'secret' : '',
          }
        : null;
    case 'guide': {
      if (v.guide === null) return { type: 'guide', guide: null };
      const g = v.guide as Record<string, unknown> | undefined;
      const r = g?.rect as Record<string, unknown> | undefined;
      if (
        !g || typeof g !== 'object' || !r ||
        !isNum(g.index) || !isNum(g.total) || typeof g.text !== 'string' ||
        !isNum(r.x) || !isNum(r.y) || !isNum(r.w) || !isNum(r.h)
      ) {
        return null;
      }
      return {
        type: 'guide',
        guide: {
          index: g.index,
          total: g.total,
          text: g.text,
          shape: g.shape === 'box' || g.shape === 'arrow' ? g.shape : 'circle',
          rect: { x: r.x, y: r.y, w: r.w, h: r.h },
          offscreen: g.offscreen === true,
        },
      };
    }
    case 'keepalive':
    case 'replaced':
    case 'closed':
      return { type: v.type };
    default:
      return null;
  }
}

const post = (body: unknown): RequestInit => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
});

export const openBrowser = () => call<BrowserInfo>('/v1/browser/open', { method: 'POST' });

export const listBrowsers = async (): Promise<BrowserInfo[]> =>
  (await call<{ browsers: BrowserInfo[] }>('/v1/browser/list')).browsers;

export const closeBrowser = (id: string): Promise<unknown> =>
  call('/v1/browser/close', post({ id })).catch(() => undefined);

export const controlBrowser = (id: string, change: { mode?: 'guide' | 'act'; paused?: boolean }) =>
  call<BrowserInfo>(`/v1/browser/${id}/control`, post(change));

/** The user closes the bubble / skips to the next step of the guide. */
export const dismissGuide = (id: string) => call<{ ok: boolean }>(`/v1/browser/${id}/guide/clear`, post({}));
export const skipGuide = (id: string) => call<{ ok: boolean }>(`/v1/browser/${id}/guide/next`, post({}));

export const sendBrowserInput = (id: string, message: InputMessage) =>
  call<{ ok: boolean }>(`/v1/browser/${id}/input`, post(message));

export const navigateBrowser = (id: string, target: { url: string } | { action: 'back' | 'forward' | 'reload' | 'stop' }) =>
  call<{ ok: boolean }>(`/v1/browser/${id}/navigate`, post(target));

export const resizeBrowserView = (id: string, width: number, height: number) =>
  call<{ ok: boolean }>(`/v1/browser/${id}/resize`, post({ width, height }));

/**
 * Follows the frame stream until it ends or `signal` aborts. Resolves when the
 * server closes the stream; rejects on HTTP or network errors (`WorkspaceError`,
 * 404 = the browser is gone). One viewer at a time: a newer one makes this
 * stream end with a `replaced` line.
 */
export async function streamFrames(
  id: string,
  onLine: (line: FrameLine) => void,
  signal: AbortSignal,
): Promise<void> {
  const res = await authedFetch(`/v1/browser/${id}/frames`, { signal });
  if (!res.ok || !res.body) {
    let detail: string | undefined;
    try {
      detail = ((await res.json()) as { detail?: string }).detail;
    } catch {
      // not JSON
    }
    throw new WorkspaceError(res.status, describeStatus(res.status, detail));
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let rest = '';
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    rest += decoder.decode(value, { stream: true });
    let nl = rest.indexOf('\n');
    while (nl !== -1) {
      const parsed = parseFrameLine(rest.slice(0, nl));
      rest = rest.slice(nl + 1);
      if (parsed) onLine(parsed);
      nl = rest.indexOf('\n');
    }
  }
}
