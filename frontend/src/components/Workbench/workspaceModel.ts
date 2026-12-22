/**
 * Pure state of the workbench: which repos are open and, for each repo, its
 * editor/Claude tabs and its terminals. No React, no network, so it is easy
 * to test. Every function returns a new state and never mutates its input.
 */

export type TabKind = 'claude' | 'editor' | 'terminal' | 'artifact' | 'artifacts' | 'browser';

export interface Tab {
  id: number;
  kind: TabKind;
  title: string;
  /** Absolute file path (editor tabs only). */
  path?: string;
  /** Stable key linking a Claude tab to its conversation (Claude tabs, and browser tabs once their chat is opened). */
  chat?: string;
  /** Id of the shell on the server (terminal tabs only): lets a reloaded page re-attach to it. */
  shell?: string;
  /** Artifact id (viewer tabs only). */
  artifact?: string;
  /** Id of the browser on the server (browser tabs only): lets a reloaded page find it again. */
  browser?: string;
  /** Browser tabs: an address the tab must open as soon as its browser is ready (never saved). */
  openUrl?: string;
}

/** A shell id as the server makes it (uuid4 hex): anything else is not trusted. */
export const isShellId = (v: unknown): v is string => typeof v === 'string' && /^[0-9a-f]{32}$/.test(v);

/** A browser id as the server makes it (`b-` and 12 hex digits): anything else is not trusted. */
export const isBrowserId = (v: unknown): v is string => typeof v === 'string' && /^b-[0-9a-f]{12}$/.test(v);

export interface RepoRef {
  path: string;
  name: string;
}

export interface RepoSession {
  tabs: Tab[];
  activeTab: number | null;
  terms: Tab[];
  activeTerm: number | null;
  termCounter: number;
  claudeCounter: number;
  /** The first terminal is opened automatically once per repo and per run. */
  termsStarted: boolean;
}

export interface WorkspaceState {
  repos: RepoRef[];
  activeRepo: string | null;
  sessions: Record<string, RepoSession>;
  nextId: number;
}

export const emptySession = (): RepoSession => ({
  tabs: [],
  activeTab: null,
  terms: [],
  activeTerm: null,
  termCounter: 0,
  claudeCounter: 0,
  termsStarted: false,
});

export const initialState = (): WorkspaceState => ({
  repos: [],
  activeRepo: null,
  sessions: {},
  nextId: 1,
});

export const basename = (path: string): string => {
  const trimmed = path.replace(/\/+$/, '');
  return trimmed.slice(trimmed.lastIndexOf('/') + 1) || trimmed || '/';
};

/** Replace one repo's session; unknown repo → state unchanged. */
function withSession(
  s: WorkspaceState,
  repo: string,
  update: (session: RepoSession) => RepoSession,
): WorkspaceState {
  const current = s.sessions[repo];
  if (!current) return s;
  return { ...s, sessions: { ...s.sessions, [repo]: update(current) } };
}

/** After removing a tab, which one becomes active. */
function neighbourAfterRemoval(tabs: Tab[], removedId: number, activeId: number | null): number | null {
  const index = tabs.findIndex((t) => t.id === removedId);
  const rest = tabs.filter((t) => t.id !== removedId);
  if (activeId !== removedId) return activeId;
  if (rest.length === 0) return null;
  return rest[Math.min(index, rest.length - 1)].id;
}

// ---- repositories ---------------------------------------------------------

export function addRepo(s: WorkspaceState, input: RepoRef): WorkspaceState {
  if (s.repos.some((r) => r.path === input.path)) return { ...s, activeRepo: input.path };
  // Always show a folder name, never a path (also for names saved by older versions).
  const repo: RepoRef = { ...input, name: basename(input.name || input.path) };
  return {
    ...s,
    repos: [...s.repos, repo],
    activeRepo: repo.path,
    sessions: { ...s.sessions, [repo.path]: emptySession() },
  };
}

export function selectRepo(s: WorkspaceState, path: string): WorkspaceState {
  return s.repos.some((r) => r.path === path) ? { ...s, activeRepo: path } : s;
}

export function removeRepo(s: WorkspaceState, path: string): WorkspaceState {
  const index = s.repos.findIndex((r) => r.path === path);
  if (index === -1) return s;
  const repos = s.repos.filter((r) => r.path !== path);
  const { [path]: _gone, ...sessions } = s.sessions;
  void _gone;
  let activeRepo = s.activeRepo;
  if (activeRepo === path) {
    activeRepo = repos.length ? repos[Math.min(index, repos.length - 1)].path : null;
  }
  return { ...s, repos, activeRepo, sessions };
}

// ---- editor / claude tabs -------------------------------------------------

export function openFile(s: WorkspaceState, repo: string, filePath: string): WorkspaceState {
  const session = s.sessions[repo];
  if (!session) return s;
  // A PDF, an image… cannot be shown by the code editor: Chromium's own viewers can.
  if (opensInBrowser(filePath)) return openFileInBrowser(s, repo, filePath);
  const existing = session.tabs.find((t) => t.kind === 'editor' && t.path === filePath);
  if (existing) return withSession(s, repo, (x) => ({ ...x, activeTab: existing.id }));
  const tab: Tab = { id: s.nextId, kind: 'editor', title: basename(filePath), path: filePath };
  const next = withSession(s, repo, (x) => ({ ...x, tabs: [...x.tabs, tab], activeTab: tab.id }));
  return { ...next, nextId: s.nextId + 1 };
}

/** The list of artifacts: one such tab per repo. */
export function openArtifactList(s: WorkspaceState, repo: string): WorkspaceState {
  const session = s.sessions[repo];
  if (!session) return s;
  const existing = session.tabs.find((t) => t.kind === 'artifacts');
  if (existing) return withSession(s, repo, (x) => ({ ...x, activeTab: existing.id }));
  const tab: Tab = { id: s.nextId, kind: 'artifacts', title: 'Artifacts' };
  const next = withSession(s, repo, (x) => ({ ...x, tabs: [...x.tabs, tab], activeTab: tab.id }));
  return { ...next, nextId: s.nextId + 1 };
}

/** One artifact in its own tab (an already open one is just brought to the front). */
export function openArtifact(s: WorkspaceState, repo: string, artifactId: string, title: string): WorkspaceState {
  const session = s.sessions[repo];
  if (!session) return s;
  const existing = session.tabs.find((t) => t.kind === 'artifact' && t.artifact === artifactId);
  if (existing) return withSession(s, repo, (x) => ({ ...x, activeTab: existing.id }));
  const tab: Tab = { id: s.nextId, kind: 'artifact', title: title.slice(0, 40) || 'Artifact', artifact: artifactId };
  const next = withSession(s, repo, (x) => ({ ...x, tabs: [...x.tabs, tab], activeTab: tab.id }));
  return { ...next, nextId: s.nextId + 1 };
}

/** A new browser tab (several can be open); its server browser is started by the tab itself. */
export function addBrowserTab(s: WorkspaceState, repo: string): WorkspaceState {
  const session = s.sessions[repo];
  if (!session) return s;
  const tab: Tab = { id: s.nextId, kind: 'browser', title: 'Browser' };
  const next = withSession(s, repo, (x) => ({ ...x, tabs: [...x.tabs, tab], activeTab: tab.id }));
  return { ...next, nextId: s.nextId + 1 };
}

/** Remembers which server browser a tab shows (also replaces one the server no longer has). */
export function setBrowserId(s: WorkspaceState, repo: string, id: number, browser: string): WorkspaceState {
  if (!isBrowserId(browser)) return s;
  const tab = s.sessions[repo]?.tabs.find((t) => t.id === id && t.kind === 'browser');
  if (!tab || tab.browser === browser) return s; // nothing to change: the same state, no re-render
  return withSession(s, repo, (x) => ({ ...x, tabs: x.tabs.map((t) => (t.id === id ? { ...t, browser } : t)) }));
}

/**
 * Opens an address in the repo's Browser tab: the last one that exists (it is brought
 * to the front and told to go there), or a new one. Only web addresses.
 */
export function openBrowserUrl(s: WorkspaceState, repo: string, url: string): WorkspaceState {
  if (!/^https?:\/\/[^\s]+$/i.test(url)) return s;
  return openBrowserAt(s, repo, url);
}

/** Files the code editor cannot show (it opens UTF-8 text only) but a browser can. */
const BROWSER_EXTENSIONS = new Set([
  'pdf', 'png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'ico', 'avif', 'mp4', 'webm',
]);

export const opensInBrowser = (path: string): boolean => {
  const name = basename(path);
  const dot = name.lastIndexOf('.');
  return dot > 0 && BROWSER_EXTENSIONS.has(name.slice(dot + 1).toLowerCase());
};

/**
 * `file://` address of a file of the tree (an absolute path the user clicked, never
 * text from a page or a chat), or null when the path is not a plain absolute path.
 */
export function fileUrl(path: string): string | null {
  // eslint-disable-next-line no-control-regex
  if (!path.startsWith('/') || path.length > 3000 || /[\u0000-\u001f]/.test(path)) return null;
  return 'file://' + path.split('/').map(encodeURIComponent).join('/');
}

/** Shows a file of the tree in the repo's last Browser tab (or a new one). */
export function openFileInBrowser(s: WorkspaceState, repo: string, path: string): WorkspaceState {
  const url = fileUrl(path);
  return url ? openBrowserAt(s, repo, url) : s;
}

function openBrowserAt(s: WorkspaceState, repo: string, url: string): WorkspaceState {
  const session = s.sessions[repo];
  if (!session || url.length > 4096) return s;
  const last = [...session.tabs].reverse().find((t) => t.kind === 'browser');
  if (last) {
    return withSession(s, repo, (x) => ({
      ...x,
      tabs: x.tabs.map((t) => (t.id === last.id ? { ...t, openUrl: url } : t)),
      activeTab: last.id,
    }));
  }
  const tab: Tab = { id: s.nextId, kind: 'browser', title: 'Browser', openUrl: url };
  const next = withSession(s, repo, (x) => ({ ...x, tabs: [...x.tabs, tab], activeTab: tab.id }));
  return { ...next, nextId: s.nextId + 1 };
}

/** The tab took the address: forget it. */
export function clearBrowserUrl(s: WorkspaceState, repo: string, id: number): WorkspaceState {
  const tab = s.sessions[repo]?.tabs.find((t) => t.id === id && t.kind === 'browser');
  if (!tab || tab.openUrl === undefined) return s;
  return withSession(s, repo, (x) => ({
    ...x,
    tabs: x.tabs.map((t) => {
      if (t.id !== id) return t;
      const { openUrl: _gone, ...rest } = t;
      void _gone;
      return rest;
    }),
  }));
}

/** The Claude Code chat linked to a browser tab (created when the user opens the chat panel). */
export function setBrowserChat(s: WorkspaceState, repo: string, id: number, chat: string): WorkspaceState {
  if (!chat || chat.length > 80) return s;
  const tab = s.sessions[repo]?.tabs.find((t) => t.id === id && t.kind === 'browser');
  if (!tab || tab.chat === chat) return s;
  return withSession(s, repo, (x) => ({ ...x, tabs: x.tabs.map((t) => (t.id === id ? { ...t, chat } : t)) }));
}

/** The tab is named after the page ("Browser" while there is no title). */
export function setBrowserTitle(s: WorkspaceState, repo: string, id: number, title: string): WorkspaceState {
  const label = title.trim().slice(0, 40) || 'Browser';
  const tab = s.sessions[repo]?.tabs.find((t) => t.id === id && t.kind === 'browser');
  if (!tab || tab.title === label) return s;
  return withSession(s, repo, (x) => ({ ...x, tabs: x.tabs.map((t) => (t.id === id ? { ...t, title: label } : t)) }));
}

export const newChatKey = (): string =>
  typeof crypto !== 'undefined' && 'randomUUID' in crypto
    ? crypto.randomUUID()
    : `c-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

export function addClaudeTab(
  s: WorkspaceState,
  repo: string,
  chat: string = newChatKey(),
): WorkspaceState {
  const session = s.sessions[repo];
  if (!session) return s;
  const n = session.claudeCounter + 1;
  const tab: Tab = { id: s.nextId, kind: 'claude', title: `Claude Code ${n}`, chat };
  const next = withSession(s, repo, (x) => ({
    ...x,
    tabs: [...x.tabs, tab],
    activeTab: tab.id,
    claudeCounter: n,
  }));
  return { ...next, nextId: s.nextId + 1 };
}

/**
 * Label shown on a tab. A Claude Code window that is alone in its strip is shown
 * without its number ("Claude Code", not "Claude Code 2"): the number is only
 * there to tell several windows apart. The stored title and the counter are
 * untouched.
 */
export function tabLabel(tab: Tab, tabs: Tab[]): string {
  if (tab.kind !== 'claude') return tab.title;
  if (tabs.filter((t) => t.kind === 'claude').length > 1) return tab.title;
  return tab.title.replace(/ \d+$/, '');
}

export function selectTab(s: WorkspaceState, repo: string, id: number): WorkspaceState {
  return withSession(s, repo, (x) => (x.tabs.some((t) => t.id === id) ? { ...x, activeTab: id } : x));
}

export function closeTab(s: WorkspaceState, repo: string, id: number): WorkspaceState {
  return withSession(s, repo, (x) => ({
    ...x,
    tabs: x.tabs.filter((t) => t.id !== id),
    activeTab: neighbourAfterRemoval(x.tabs, id, x.activeTab),
  }));
}

// ---- terminals ------------------------------------------------------------

export function addTerminal(s: WorkspaceState, repo: string): WorkspaceState {
  const session = s.sessions[repo];
  if (!session) return s;
  const n = session.termCounter + 1;
  const tab: Tab = { id: s.nextId, kind: 'terminal', title: `Terminal ${n}` };
  const next = withSession(s, repo, (x) => ({
    ...x,
    terms: [...x.terms, tab],
    activeTerm: tab.id,
    termCounter: n,
    termsStarted: true,
  }));
  return { ...next, nextId: s.nextId + 1 };
}

/** Opens the repo's first terminal, once. Later calls do nothing. */
export function ensureTerminal(s: WorkspaceState, repo: string): WorkspaceState {
  const session = s.sessions[repo];
  if (!session || session.termsStarted) return s;
  return addTerminal(s, repo);
}

/** Remembers which server shell a terminal tab is attached to (so a reload can find it again). */
export function setTerminalShell(s: WorkspaceState, repo: string, id: number, shell: string): WorkspaceState {
  if (!isShellId(shell)) return s;
  return withSession(s, repo, (x) =>
    x.terms.some((t) => t.id === id && t.shell !== shell)
      ? { ...x, terms: x.terms.map((t) => (t.id === id ? { ...t, shell } : t)) }
      : x,
  );
}

export function selectTerminal(s: WorkspaceState, repo: string, id: number): WorkspaceState {
  return withSession(s, repo, (x) => (x.terms.some((t) => t.id === id) ? { ...x, activeTerm: id } : x));
}

export function closeTerminal(s: WorkspaceState, repo: string, id: number): WorkspaceState {
  return withSession(s, repo, (x) => ({
    ...x,
    terms: x.terms.filter((t) => t.id !== id),
    activeTerm: neighbourAfterRemoval(x.terms, id, x.activeTerm),
  }));
}

// ---- queries --------------------------------------------------------------

/** Every file path open in an editor tab, across all repos. */
const isUnder = (path: string, root: string): boolean => path === root || path.startsWith(`${root}/`);

/** Editor tabs of a deleted file (or of every file inside a deleted folder) are closed. */
export function closeEditorsUnder(s: WorkspaceState, root: string): WorkspaceState {
  let next = s;
  for (const [repo, session] of Object.entries(s.sessions)) {
    for (const tab of session.tabs) {
      if (tab.kind === 'editor' && tab.path && isUnder(tab.path, root)) next = closeTab(next, repo, tab.id);
    }
  }
  return next;
}

/** After a rename, editor tabs follow the file (or the folder their file is in). */
export function renameEditorsUnder(s: WorkspaceState, from: string, to: string): WorkspaceState {
  let changed = false;
  const sessions: Record<string, RepoSession> = {};
  for (const [repo, session] of Object.entries(s.sessions)) {
    sessions[repo] = {
      ...session,
      tabs: session.tabs.map((tab) => {
        if (tab.kind !== 'editor' || !tab.path || !isUnder(tab.path, from)) return tab;
        changed = true;
        const path = to + tab.path.slice(from.length);
        return { ...tab, path, title: tab.path === from ? basename(to) : tab.title };
      }),
    };
  }
  return changed ? { ...s, sessions } : s;
}

/** Paths of the editor tabs that are inside `root` (to find their unsaved buffers). */
export function editorPathsUnder(s: WorkspaceState, root: string): string[] {
  return openEditorPaths(s).filter((p) => isUnder(p, root));
}

export function openEditorPaths(s: WorkspaceState): string[] {
  const out: string[] = [];
  for (const session of Object.values(s.sessions)) {
    for (const t of session.tabs) if (t.kind === 'editor' && t.path) out.push(t.path);
  }
  return out;
}

// ---- persistence ----------------------------------------------------------

/** What survives a page reload: repos, open files, chats and the terminals that have a shell. */
export function toPersisted(s: WorkspaceState): unknown {
  const sessions: Record<
    string,
    { tabs: Tab[]; activeTab: number | null; terms: Tab[]; activeTerm: number | null }
  > = {};
  for (const [repo, x] of Object.entries(s.sessions)) {
    const tabs = x.tabs.filter(
      (t) => t.kind === 'editor' || (t.kind === 'claude' && t.chat) || (t.kind === 'browser' && isBrowserId(t.browser)),
    );
    const terms = x.terms
      .filter((t) => isShellId(t.shell))
      .map((t): Tab => ({ id: t.id, kind: 'terminal', title: t.title, shell: t.shell }));
    sessions[repo] = {
      tabs,
      activeTab: tabs.some((t) => t.id === x.activeTab) ? x.activeTab : (tabs[tabs.length - 1]?.id ?? null),
      terms,
      activeTerm: terms.some((t) => t.id === x.activeTerm) ? x.activeTerm : (terms[terms.length - 1]?.id ?? null),
    };
  }
  return { version: 1, repos: s.repos, activeRepo: s.activeRepo, sessions };
}

const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v);

/** Rebuilds a valid state from whatever was stored; garbage gives an empty state. */
export function fromPersisted(raw: unknown): WorkspaceState {
  if (!isRecord(raw) || raw.version !== 1 || !Array.isArray(raw.repos)) return initialState();
  let state = initialState();
  for (const r of raw.repos) {
    if (isRecord(r) && typeof r.path === 'string' && r.path.startsWith('/') && typeof r.name === 'string') {
      state = addRepo(state, { path: r.path, name: r.name });
    }
  }
  const savedSessions = isRecord(raw.sessions) ? raw.sessions : {};
  let maxId = 0;
  for (const repo of state.repos) {
    const saved = savedSessions[repo.path];
    if (!isRecord(saved) || !Array.isArray(saved.tabs)) continue;
    const tabs: Tab[] = [];
    let claudeCount = 0;
    for (const t of saved.tabs) {
      if (
        isRecord(t) &&
        t.kind === 'claude' &&
        typeof t.id === 'number' &&
        Number.isInteger(t.id) &&
        t.id > 0 &&
        typeof t.chat === 'string' &&
        t.chat.length > 0 &&
        t.chat.length <= 80 &&
        typeof t.title === 'string' &&
        !tabs.some((x) => x.id === t.id || (x.kind === 'claude' && x.chat === t.chat))
      ) {
        tabs.push({ id: t.id, kind: 'claude', title: t.title.slice(0, 40), chat: t.chat });
        claudeCount += 1;
        maxId = Math.max(maxId, t.id);
        continue;
      }
      if (
        isRecord(t) &&
        t.kind === 'editor' &&
        typeof t.id === 'number' &&
        Number.isInteger(t.id) &&
        t.id > 0 &&
        typeof t.path === 'string' &&
        t.path.startsWith('/') &&
        !tabs.some((x) => x.id === t.id || (x.kind === 'editor' && x.path === t.path))
      ) {
        tabs.push({ id: t.id, kind: 'editor', title: basename(t.path), path: t.path });
        maxId = Math.max(maxId, t.id);
        continue;
      }
      if (
        isRecord(t) &&
        t.kind === 'browser' &&
        typeof t.id === 'number' &&
        Number.isInteger(t.id) &&
        t.id > 0 &&
        isBrowserId(t.browser) &&
        typeof t.title === 'string' &&
        !tabs.some((x) => x.id === t.id || (x.kind === 'browser' && x.browser === t.browser))
      ) {
        const chat = typeof t.chat === 'string' && t.chat.length > 0 && t.chat.length <= 80 ? t.chat : undefined;
        tabs.push({
          id: t.id,
          kind: 'browser',
          title: t.title.slice(0, 40) || 'Browser',
          browser: t.browser,
          ...(chat && !tabs.some((x) => x.chat === chat) ? { chat } : {}),
        });
        maxId = Math.max(maxId, t.id);
      }
    }
    const terms: Tab[] = [];
    for (const t of Array.isArray(saved.terms) ? saved.terms : []) {
      if (
        isRecord(t) &&
        typeof t.id === 'number' &&
        Number.isInteger(t.id) &&
        t.id > 0 &&
        isShellId(t.shell) &&
        typeof t.title === 'string' &&
        !tabs.some((x) => x.id === t.id) &&
        !terms.some((x) => x.id === t.id || x.shell === t.shell)
      ) {
        terms.push({ id: t.id, kind: 'terminal', title: t.title.slice(0, 40), shell: t.shell });
        maxId = Math.max(maxId, t.id);
      }
    }
    const activeTerm = terms.some((t) => t.id === saved.activeTerm)
      ? (saved.activeTerm as number)
      : (terms[terms.length - 1]?.id ?? null);
    const activeTab = tabs.some((t) => t.id === saved.activeTab)
      ? (saved.activeTab as number)
      : (tabs[tabs.length - 1]?.id ?? null);
    state = { ...state, sessions: { ...state.sessions, [repo.path]: {
          ...emptySession(),
          tabs,
          activeTab,
          terms,
          activeTerm,
          claudeCounter: claudeCount,
          // numbered after the highest restored one ("Terminal 1" and "Terminal 3" -> next is 4)
          termCounter: terms.reduce((n, t) => Math.max(n, Number(/^Terminal (\d+)$/.exec(t.title)?.[1] ?? 0)), terms.length),
          // With terminals back, do not open one more by itself.
          termsStarted: terms.length > 0,
        },
      },
    };
  }
  const active =
    typeof raw.activeRepo === 'string' && state.repos.some((r) => r.path === raw.activeRepo)
      ? raw.activeRepo
      : (state.repos[0]?.path ?? null);
  return { ...state, activeRepo: active, nextId: maxId + 1 };
}
