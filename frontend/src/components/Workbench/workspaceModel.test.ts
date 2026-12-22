import { describe, expect, it } from 'vitest';

import {
  tabLabel,
  addBrowserTab,
  addClaudeTab,
  clearBrowserUrl,
  isBrowserId,
  openBrowserUrl,
  openFileInBrowser,
  opensInBrowser,
  fileUrl,
  setBrowserChat,
  setBrowserId,
  setBrowserTitle,
  addRepo,
  addTerminal,
  basename,
  closeEditorsUnder,
  closeTab,
  renameEditorsUnder,
  editorPathsUnder,
  closeTerminal,
  ensureTerminal,
  fromPersisted,
  initialState,
  openArtifact,
  openArtifactList,
  openEditorPaths,
  openFile,
  removeRepo,
  selectRepo,
  selectTab,
  setTerminalShell,
  toPersisted,
} from './workspaceModel';

const A = { path: '/home/u/a', name: 'a' };
const B = { path: '/home/u/b', name: 'b' };
const two = () => addRepo(addRepo(initialState(), A), B);

describe('repos', () => {
  it('adds and activates', () => {
    const s = two();
    expect(s.repos.map((r) => r.name)).toEqual(['a', 'b']);
    expect(s.activeRepo).toBe(B.path);
    expect(Object.keys(s.sessions)).toEqual([A.path, B.path]);
  });

  it('shows a folder name when the saved name is a path', () => {
    const s = addRepo(initialState(), { path: '/home/u/Projects/erp', name: '/home/u/Projects/erp' });
    expect(s.repos[0].name).toBe('erp');
  });

  it('re-adding only activates', () => {
    const s = addRepo(two(), A);
    expect(s.repos).toHaveLength(2);
    expect(s.activeRepo).toBe(A.path);
  });

  it('selects only known repos', () => {
    expect(selectRepo(two(), A.path).activeRepo).toBe(A.path);
    expect(selectRepo(two(), '/nope').activeRepo).toBe(B.path);
  });

  it('removing the active repo activates a neighbour and drops its session', () => {
    const s = removeRepo(two(), B.path);
    expect(s.activeRepo).toBe(A.path);
    expect(s.sessions[B.path]).toBeUndefined();
    expect(removeRepo(s, A.path).activeRepo).toBeNull();
  });

  it('removing another repo keeps the active one', () => {
    expect(removeRepo(two(), A.path).activeRepo).toBe(B.path);
  });
});

describe('editor and claude tabs are per repo', () => {
  it('opens a file once and re-activates it', () => {
    let s = openFile(two(), A.path, '/home/u/a/x.ts');
    s = openFile(s, A.path, '/home/u/a/y.ts');
    s = openFile(s, A.path, '/home/u/a/x.ts');
    const tabs = s.sessions[A.path].tabs;
    expect(tabs.map((t) => t.title)).toEqual(['x.ts', 'y.ts']);
    expect(s.sessions[A.path].activeTab).toBe(tabs[0].id);
    expect(s.sessions[B.path].tabs).toEqual([]);
  });

  it('the same file in two repos is two tabs', () => {
    let s = openFile(two(), A.path, '/home/u/shared.ts');
    s = openFile(s, B.path, '/home/u/shared.ts');
    expect(openEditorPaths(s)).toEqual(['/home/u/shared.ts', '/home/u/shared.ts']);
  });

  it('numbers Claude tabs per repo', () => {
    let s = addClaudeTab(two(), A.path);
    s = addClaudeTab(s, A.path);
    s = addClaudeTab(s, B.path);
    expect(s.sessions[A.path].tabs.map((t) => t.title)).toEqual(['Claude Code 1', 'Claude Code 2']);
    expect(s.sessions[B.path].tabs.map((t) => t.title)).toEqual(['Claude Code 1']);
  });

  it('ids are unique across everything', () => {
    let s = openFile(two(), A.path, '/home/u/a/x.ts');
    s = addClaudeTab(s, A.path);
    s = addTerminal(s, B.path);
    const ids = [
      ...s.sessions[A.path].tabs.map((t) => t.id),
      ...s.sessions[B.path].terms.map((t) => t.id),
    ];
    expect(new Set(ids).size).toBe(ids.length);
  });

  it('closing the active tab activates its neighbour, closing the last leaves none', () => {
    let s = openFile(openFile(openFile(two(), A.path, '/a/1'), A.path, '/a/2'), A.path, '/a/3');
    const [t1, t2, t3] = s.sessions[A.path].tabs;
    s = selectTab(s, A.path, t2.id);
    s = closeTab(s, A.path, t2.id);
    expect(s.sessions[A.path].activeTab).toBe(t3.id);
    s = closeTab(s, A.path, t3.id);
    expect(s.sessions[A.path].activeTab).toBe(t1.id);
    s = closeTab(s, A.path, t1.id);
    expect(s.sessions[A.path].activeTab).toBeNull();
  });

  it('closing a background tab keeps the active one', () => {
    let s = openFile(openFile(two(), A.path, '/a/1'), A.path, '/a/2');
    const [t1, t2] = s.sessions[A.path].tabs;
    s = closeTab(s, A.path, t1.id);
    expect(s.sessions[A.path].activeTab).toBe(t2.id);
  });

  it('unknown repo or tab changes nothing', () => {
    const s = two();
    expect(openFile(s, '/nope', '/x')).toBe(s);
    expect(addClaudeTab(s, '/nope')).toBe(s);
  });
});

describe('terminals are per repo', () => {
  it('opens the first terminal once only', () => {
    let s = ensureTerminal(two(), A.path);
    expect(s.sessions[A.path].terms.map((t) => t.title)).toEqual(['Terminal 1']);
    s = closeTerminal(s, A.path, s.sessions[A.path].terms[0].id);
    s = ensureTerminal(s, A.path); // user closed it on purpose: do not respawn
    expect(s.sessions[A.path].terms).toEqual([]);
  });

  it('each repo has its own terminals and numbering', () => {
    let s = ensureTerminal(two(), A.path);
    s = addTerminal(s, A.path);
    s = ensureTerminal(s, B.path);
    expect(s.sessions[A.path].terms.map((t) => t.title)).toEqual(['Terminal 1', 'Terminal 2']);
    expect(s.sessions[B.path].terms.map((t) => t.title)).toEqual(['Terminal 1']);
  });
});

const SHELL_1 = 'a'.repeat(32);
const SHELL_2 = '0123456789abcdef'.repeat(2);

describe('terminals survive a reload', () => {
  const withShells = () => {
    let s = addTerminal(addTerminal(two(), A.path), A.path);
    const [t1, t2] = s.sessions[A.path].terms;
    s = setTerminalShell(s, A.path, t1.id, SHELL_1);
    s = setTerminalShell(s, A.path, t2.id, SHELL_2);
    return s;
  };

  it('remembers the shell of each terminal tab and gives it back', () => {
    const s = withShells();
    const back = fromPersisted(JSON.parse(JSON.stringify(toPersisted(s))));
    const terms = back.sessions[A.path].terms;
    expect(terms.map((t) => [t.title, t.shell])).toEqual([
      ['Terminal 1', SHELL_1],
      ['Terminal 2', SHELL_2],
    ]);
    expect(back.sessions[A.path].activeTerm).toBe(s.sessions[A.path].activeTerm);
    // not opened again by itself, numbered after the restored ones, ids never reused
    expect(back.sessions[A.path].termsStarted).toBe(true);
    const next = addTerminal(back, A.path);
    const all = next.sessions[A.path].terms;
    expect(all.map((t) => t.title)).toEqual(['Terminal 1', 'Terminal 2', 'Terminal 3']);
    expect(new Set(all.map((t) => t.id)).size).toBe(3);
  });

  it('never gives a new terminal the title of one that is still open', () => {
    let s = withShells(); // Terminal 1, Terminal 2
    s = addTerminal(s, A.path);
    const third = s.sessions[A.path].terms[2];
    s = setTerminalShell(s, A.path, third.id, '1'.repeat(32));
    s = closeTerminal(s, A.path, s.sessions[A.path].terms[1].id); // Terminal 2 closed: 1 and 3 remain
    const back = fromPersisted(JSON.parse(JSON.stringify(toPersisted(s))));
    expect(back.sessions[A.path].terms.map((t) => t.title)).toEqual(['Terminal 1', 'Terminal 3']);
    const next = addTerminal(back, A.path).sessions[A.path].terms.map((t) => t.title);
    expect(next).toEqual(['Terminal 1', 'Terminal 3', 'Terminal 4']);
  });

  it('a terminal that never got a shell is not remembered', () => {
    const s = addTerminal(two(), A.path);
    const back = fromPersisted(JSON.parse(JSON.stringify(toPersisted(s))));
    expect(back.sessions[A.path].terms).toEqual([]);
    expect(back.sessions[A.path].termsStarted).toBe(false);
  });

  it('only a real shell id is kept', () => {
    const s = addTerminal(two(), A.path);
    const id = s.sessions[A.path].terms[0].id;
    expect(setTerminalShell(s, A.path, id, 'not-a-shell')).toBe(s);
    expect(setTerminalShell(s, A.path, 999, SHELL_1)).toEqual(s);
    const raw = {
      version: 1,
      repos: [A],
      activeRepo: A.path,
      sessions: {
        [A.path]: {
          tabs: [],
          terms: [
            { id: 1, kind: 'terminal', title: 'T', shell: '../../etc' },
            { id: 2, kind: 'terminal', title: 'T', shell: SHELL_1 },
            { id: 3, kind: 'terminal', title: 'dup', shell: SHELL_1 },
            { id: 2, kind: 'terminal', title: 'same id', shell: SHELL_2 },
          ],
        },
      },
    };
    expect(fromPersisted(raw).sessions[A.path].terms.map((t) => t.shell)).toEqual([SHELL_1]);
  });

  it('a closed tab is forgotten, and an old save without terminals still loads', () => {
    let s = withShells();
    s = closeTerminal(s, A.path, s.sessions[A.path].terms[0].id);
    const back = fromPersisted(JSON.parse(JSON.stringify(toPersisted(s))));
    expect(back.sessions[A.path].terms.map((t) => t.shell)).toEqual([SHELL_2]);
    const old = { version: 1, repos: [A], activeRepo: A.path, sessions: { [A.path]: { tabs: [] } } };
    expect(fromPersisted(old).sessions[A.path].terms).toEqual([]);
  });
});

describe('persistence', () => {
  it('keeps repos, open files and Claude chats, and drops terminals without a shell', () => {
    let s = openFile(two(), A.path, '/home/u/a/x.ts');
    s = addClaudeTab(s, A.path, 'chat-1');
    s = ensureTerminal(s, A.path);
    const back = fromPersisted(JSON.parse(JSON.stringify(toPersisted(s))));
    expect(back.repos).toEqual(s.repos);
    expect(back.activeRepo).toBe(s.activeRepo);
    expect(back.sessions[A.path].tabs.map((t) => t.title)).toEqual(['x.ts', 'Claude Code 1']);
    expect(back.sessions[A.path].tabs[1].chat).toBe('chat-1');
    expect(back.sessions[A.path].claudeCounter).toBe(1);
    expect(back.sessions[A.path].terms).toEqual([]);
    expect(back.sessions[A.path].termsStarted).toBe(false);
  });

  it('numbers new Claude tabs after the restored ones and never reuses ids', () => {
    let s = addClaudeTab(addClaudeTab(two(), A.path, 'a'), A.path, 'b');
    const back = fromPersisted(JSON.parse(JSON.stringify(toPersisted(s))));
    s = addClaudeTab(back, A.path, 'c');
    const tabs = s.sessions[A.path].tabs;
    expect(tabs.map((t) => t.title)).toEqual(['Claude Code 1', 'Claude Code 2', 'Claude Code 3']);
    expect(new Set(tabs.map((t) => t.id)).size).toBe(3);
  });

  it('ignores stored Claude tabs without a usable chat key, or duplicated', () => {
    const raw = {
      version: 1,
      repos: [A],
      activeRepo: A.path,
      sessions: {
        [A.path]: {
          tabs: [
            { id: 1, kind: 'claude', title: 'x' },
            { id: 2, kind: 'claude', title: 'y', chat: '' },
            { id: 3, kind: 'claude', title: 'ok', chat: 'k' },
            { id: 4, kind: 'claude', title: 'dup', chat: 'k' },
          ],
          activeTab: 3,
        },
      },
    };
    const back = fromPersisted(raw);
    expect(back.sessions[A.path].tabs.map((t) => t.chat)).toEqual(['k']);
  });

  it('new ids never collide with restored ones', () => {
    const s = openFile(openFile(two(), A.path, '/a/1'), A.path, '/a/2');
    const back = fromPersisted(JSON.parse(JSON.stringify(toPersisted(s))));
    const restoredIds = back.sessions[A.path].tabs.map((t) => t.id);
    const next = addTerminal(back, A.path);
    expect(restoredIds).not.toContain(next.sessions[A.path].terms[0].id);
  });

  it.each([null, 'x', 42, [], {}, { version: 2, repos: [] }, { version: 1, repos: 'no' }])(
    'garbage %j gives an empty state',
    (raw) => {
      expect(fromPersisted(raw)).toEqual(initialState());
    },
  );

  it('skips malformed entries but keeps valid ones', () => {
    const raw = {
      version: 1,
      repos: [{ path: 'relative', name: 'r' }, { path: '/ok', name: 'ok' }, 7],
      activeRepo: '/missing',
      sessions: {
        '/ok': {
          tabs: [
            { id: 1, kind: 'editor', path: '/ok/a.ts' },
            { id: 1, kind: 'editor', path: '/ok/dup-id.ts' },
            { id: 2, kind: 'editor', path: 'relative.ts' },
            { id: 3, kind: 'terminal', path: '/ok/t' },
            { id: 4, kind: 'editor', path: '/ok/b.ts' },
          ],
          activeTab: 999,
        },
      },
    };
    const s = fromPersisted(raw);
    expect(s.repos).toEqual([{ path: '/ok', name: 'ok' }]);
    expect(s.activeRepo).toBe('/ok');
    expect(s.sessions['/ok'].tabs.map((t) => t.path)).toEqual(['/ok/a.ts', '/ok/b.ts']);
    expect(s.sessions['/ok'].activeTab).toBe(4);
  });
});

describe('basename', () => {
  it('handles the usual cases', () => {
    expect(basename('/a/b/c.ts')).toBe('c.ts');
    expect(basename('/a/b/')).toBe('b');
    expect(basename('/')).toBe('/');
  });
});

describe('tabLabel', () => {
  const claude = (id: number, title: string) => ({ id, kind: 'claude' as const, title, chat: `c${id}` });
  const term = { id: 9, kind: 'terminal' as const, title: 'Terminal 3' };

  it('hides the number of a Claude Code window that is alone', () => {
    const tabs = [claude(1, 'Claude Code 2'), term];
    expect(tabLabel(tabs[0], tabs)).toBe('Claude Code');
  });

  it('keeps the numbers when several Claude Code windows are open', () => {
    const tabs = [claude(1, 'Claude Code 2'), claude(2, 'Claude Code 3')];
    expect(tabLabel(tabs[0], tabs)).toBe('Claude Code 2');
    expect(tabLabel(tabs[1], tabs)).toBe('Claude Code 3');
  });

  it('leaves terminals and editors alone', () => {
    expect(tabLabel(term, [term])).toBe('Terminal 3');
  });
});


describe('deleting and renaming files with open tabs', () => {
  const withFiles = () => {
    let s = addRepo(initialState(), A);
    s = openFile(s, A.path, `${A.path}/src/a.ts`);
    s = openFile(s, A.path, `${A.path}/src/b.ts`);
    s = openFile(s, A.path, `${A.path}/other.md`);
    return s;
  };
  const paths = (s: ReturnType<typeof withFiles>) => s.sessions[A.path].tabs.map((t) => t.path);

  it('closes the tabs of a deleted file and of a deleted folder, not of a sibling with the same prefix', () => {
    const s = withFiles();
    expect(paths(closeEditorsUnder(s, `${A.path}/src/a.ts`))).toEqual([`${A.path}/src/b.ts`, `${A.path}/other.md`]);
    expect(paths(closeEditorsUnder(s, `${A.path}/src`))).toEqual([`${A.path}/other.md`]);
    expect(paths(closeEditorsUnder(s, `${A.path}/sr`))).toHaveLength(3);
  });

  it('renames the tab of a file, and of every file in a renamed folder', () => {
    const s = withFiles();
    const one = renameEditorsUnder(s, `${A.path}/other.md`, `${A.path}/notes.md`);
    expect(one.sessions[A.path].tabs.find((t) => t.path === `${A.path}/notes.md`)?.title).toBe('notes.md');
    const dir = renameEditorsUnder(s, `${A.path}/src`, `${A.path}/lib`);
    expect(paths(dir)).toEqual([`${A.path}/lib/a.ts`, `${A.path}/lib/b.ts`, `${A.path}/other.md`]);
    expect(dir.sessions[A.path].tabs[0].title).toBe('a.ts');
  });

  it('lists the open files inside a folder (to warn about unsaved edits)', () => {
    expect(editorPathsUnder(withFiles(), `${A.path}/src`)).toEqual([`${A.path}/src/a.ts`, `${A.path}/src/b.ts`]);
  });

  it('leaves the state untouched when nothing matches', () => {
    const s = withFiles();
    expect(renameEditorsUnder(s, '/nowhere', '/else')).toBe(s);
  });
});

describe('artifact tabs', () => {
  it('opens the list once per repo', () => {
    let s = openArtifactList(two(), B.path);
    const first = s.sessions[B.path].tabs.find((t) => t.kind === 'artifacts');
    expect(first).toBeTruthy();
    s = openArtifactList(addClaudeTab(s, B.path), B.path);
    expect(s.sessions[B.path].tabs.filter((t) => t.kind === 'artifacts')).toHaveLength(1);
    expect(s.sessions[B.path].activeTab).toBe(first?.id);
  });
  it('opens an artifact in its own tab and brings an open one to the front', () => {
    let s = openArtifact(two(), B.path, 'a-0123456789ab', 'Recette CRM');
    const tab = s.sessions[B.path].tabs[0];
    expect(tab).toMatchObject({ kind: 'artifact', artifact: 'a-0123456789ab', title: 'Recette CRM' });
    s = openFile(s, B.path, '/home/u/b/x.ts');
    s = openArtifact(s, B.path, 'a-0123456789ab', 'Recette CRM');
    expect(s.sessions[B.path].tabs.filter((t) => t.kind === 'artifact')).toHaveLength(1);
    expect(s.sessions[B.path].activeTab).toBe(tab.id);
  });
  it('keeps a long title short and does nothing for an unknown repo', () => {
    const s = openArtifact(two(), B.path, 'a-0123456789ab', 'x'.repeat(100));
    expect(s.sessions[B.path].tabs[0].title).toHaveLength(40);
    expect(openArtifact(two(), '/nope', 'a-0123456789ab', 't')).toEqual(two());
  });
  it('does not save artifact tabs for the next start (they are re-opened on demand)', () => {
    const s = openArtifactList(openArtifact(two(), B.path, 'a-0123456789ab', 't'), B.path);
    const back = fromPersisted(toPersisted(s));
    expect(back.sessions[B.path].tabs.filter((t) => t.kind === 'artifact' || t.kind === 'artifacts')).toEqual([]);
  });
});

describe('browser tabs', () => {
  const B1 = 'b-0123456789ab';
  const B2 = 'b-ba9876543210';
  const withTab = () => addBrowserTab(addRepo(initialState(), A), A.path);
  const tabOf = (s: ReturnType<typeof withTab>) => s.sessions[A.path].tabs[0];

  it('adds a tab that is active, and several can be open', () => {
    const s = addBrowserTab(withTab(), A.path);
    expect(s.sessions[A.path].tabs.map((t) => t.kind)).toEqual(['browser', 'browser']);
    expect(s.sessions[A.path].activeTab).toBe(s.sessions[A.path].tabs[1].id);
    expect(new Set(s.sessions[A.path].tabs.map((t) => t.id)).size).toBe(2);
  });

  it('knows a server browser id when it sees one', () => {
    expect(isBrowserId(B1)).toBe(true);
    for (const bad of ['', 'b-xyz', 'b-0123456789abc', 'B-0123456789ab', 'x-0123456789ab', 42, null]) {
      expect(isBrowserId(bad)).toBe(false);
    }
  });

  it('remembers the browser of a tab, and only a valid id', () => {
    const s = withTab();
    const id = tabOf(s).id;
    expect(tabOf(setBrowserId(s, A.path, id, B1)).browser).toBe(B1);
    expect(setBrowserId(s, A.path, id, 'whatever')).toBe(s);
    expect(setBrowserId(s, A.path, 999, B1)).toBe(s);
    const s2 = setBrowserId(s, A.path, id, B1);
    expect(setBrowserId(s2, A.path, id, B1)).toBe(s2); // nothing changes: same state
    expect(tabOf(setBrowserId(s2, A.path, id, B2)).browser).toBe(B2); // the server lost it: a new one
  });

  it('names the tab after the page', () => {
    const s = withTab();
    const id = tabOf(s).id;
    expect(tabOf(setBrowserTitle(s, A.path, id, '  Example  ')).title).toBe('Example');
    expect(tabOf(setBrowserTitle(s, A.path, id, '')).title).toBe('Browser');
    expect(tabOf(setBrowserTitle(s, A.path, id, 'x'.repeat(100))).title).toHaveLength(40);
    const named = setBrowserTitle(s, A.path, id, 'Example');
    expect(setBrowserTitle(named, A.path, id, 'Example')).toBe(named);
  });

  it('survives a reload only with its server browser', () => {
    let s = withTab();
    const id = tabOf(s).id;
    expect(fromPersisted(JSON.parse(JSON.stringify(toPersisted(s)))).sessions[A.path].tabs).toEqual([]);
    s = setBrowserTitle(setBrowserId(s, A.path, id, B1), A.path, id, 'Example');
    const back = fromPersisted(JSON.parse(JSON.stringify(toPersisted(s))));
    expect(back.sessions[A.path].tabs).toEqual([{ id, kind: 'browser', title: 'Example', browser: B1 }]);
    expect(back.sessions[A.path].activeTab).toBe(id);
    expect(back.nextId).toBeGreaterThan(id);
  });

  it('remembers the chat linked to a browser tab, once', () => {
    const s = withTab();
    const id = tabOf(s).id;
    expect(tabOf(setBrowserChat(s, A.path, id, 'chat-1')).chat).toBe('chat-1');
    const linked = setBrowserChat(s, A.path, id, 'chat-1');
    expect(setBrowserChat(linked, A.path, id, 'chat-1')).toBe(linked); // same: nothing changes
    expect(setBrowserChat(s, A.path, 999, 'chat-1')).toBe(s);
    expect(setBrowserChat(s, A.path, id, '')).toBe(s);
    expect(setBrowserChat(s, A.path, id, 'x'.repeat(81))).toBe(s);
  });

  it('keeps the chat of a browser tab across a reload', () => {
    let s = withTab();
    const id = tabOf(s).id;
    s = setBrowserChat(setBrowserId(s, A.path, id, B1), A.path, id, 'chat-1');
    const back = fromPersisted(JSON.parse(JSON.stringify(toPersisted(s))));
    expect(back.sessions[A.path].tabs[0]).toMatchObject({ kind: 'browser', browser: B1, chat: 'chat-1' });
    // a chat key is never shared by two tabs, and a bad one is dropped
    const raw = (tabs: unknown[]) => ({
      version: 1,
      repos: [A],
      activeRepo: A.path,
      sessions: { [A.path]: { tabs, activeTab: null, terms: [], activeTerm: null } },
    });
    const one = { id: 1, kind: 'browser', title: 'T', browser: B1, chat: 'k' };
    const two = { id: 2, kind: 'browser', title: 'T', browser: B2, chat: 'k' };
    const tabs = fromPersisted(raw([one, two])).sessions[A.path].tabs;
    expect(tabs.map((t) => t.chat)).toEqual(['k', undefined]);
    expect(fromPersisted(raw([{ ...one, chat: 42 }])).sessions[A.path].tabs[0].chat).toBeUndefined();
    expect(fromPersisted(raw([{ ...one, chat: 'x'.repeat(200) }])).sessions[A.path].tabs[0].chat).toBeUndefined();
  });

  it('refuses stored browser tabs that are not trustworthy', () => {
    const raw = (tabs: unknown[]) => ({
      version: 1,
      repos: [A],
      activeRepo: A.path,
      sessions: { [A.path]: { tabs, activeTab: null, terms: [], activeTerm: null } },
    });
    const good = { id: 1, kind: 'browser', title: 'T', browser: B1 };
    expect(fromPersisted(raw([good])).sessions[A.path].tabs).toHaveLength(1);
    expect(fromPersisted(raw([{ ...good, browser: 'nope' }])).sessions[A.path].tabs).toEqual([]);
    expect(fromPersisted(raw([{ ...good, id: 0 }])).sessions[A.path].tabs).toEqual([]);
    expect(fromPersisted(raw([{ ...good, title: 5 }])).sessions[A.path].tabs).toEqual([]);
    // the same browser twice: kept once
    expect(fromPersisted(raw([good, { ...good, id: 2 }])).sessions[A.path].tabs).toHaveLength(1);
  });
});

describe('opening an address in the Browser tab', () => {
  const URL1 = 'https://example.com/docs';
  const base = () => addRepo(initialState(), A);
  const tabsOf = (s: ReturnType<typeof base>) => s.sessions[A.path].tabs;

  it('makes a Browser tab when there is none, and brings it to the front', () => {
    const s = openBrowserUrl(base(), A.path, URL1);
    expect(tabsOf(s)).toHaveLength(1);
    expect(tabsOf(s)[0]).toMatchObject({ kind: 'browser', openUrl: URL1 });
    expect(s.sessions[A.path].activeTab).toBe(tabsOf(s)[0].id);
  });

  it('reuses the LAST Browser tab instead of making more', () => {
    let s = addBrowserTab(addBrowserTab(base(), A.path), A.path);
    s = openFile(s, A.path, '/home/u/a/x.ts');
    const [first, second] = tabsOf(s).filter((t) => t.kind === 'browser');
    s = selectTab(s, A.path, first.id); // the user looks at another tab
    s = openBrowserUrl(s, A.path, URL1);
    expect(tabsOf(s).filter((t) => t.kind === 'browser')).toHaveLength(2);
    expect(tabsOf(s).find((t) => t.id === second.id)?.openUrl).toBe(URL1);
    expect(tabsOf(s).find((t) => t.id === first.id)?.openUrl).toBeUndefined();
    expect(s.sessions[A.path].activeTab).toBe(second.id);
  });

  it('a second address replaces the first one that was not taken yet', () => {
    let s = openBrowserUrl(base(), A.path, URL1);
    s = openBrowserUrl(s, A.path, 'https://example.org/');
    expect(tabsOf(s)).toHaveLength(1);
    expect(tabsOf(s)[0].openUrl).toBe('https://example.org/');
  });

  it('only takes web addresses, for a repo that exists', () => {
    const s = base();
    for (const bad of ['javascript:alert(1)', 'file:///etc/passwd', 'data:text/html,x', '/relative', 'example.com', 'https://a b', 'https://' + 'a'.repeat(5000)]) {
      expect(openBrowserUrl(s, A.path, bad)).toBe(s);
    }
    expect(openBrowserUrl(s, '/home/u/none', URL1)).toBe(s);
  });

  it('forgets the address once the tab took it, and nothing else changes', () => {
    let s = openBrowserUrl(base(), A.path, URL1);
    const id = tabsOf(s)[0].id;
    s = setBrowserId(s, A.path, id, 'b-0123456789ab');
    s = clearBrowserUrl(s, A.path, id);
    expect(tabsOf(s)[0]).toEqual({ id, kind: 'browser', title: 'Browser', browser: 'b-0123456789ab' });
    expect(clearBrowserUrl(s, A.path, id)).toBe(s); // nothing to forget: the same state
    expect(clearBrowserUrl(s, A.path, 999)).toBe(s);
  });

  it('never saves an address that is waiting', () => {
    let s = openBrowserUrl(base(), A.path, URL1);
    const id = tabsOf(s)[0].id;
    s = setBrowserId(s, A.path, id, 'b-0123456789ab');
    const back = fromPersisted(JSON.parse(JSON.stringify(toPersisted(s))));
    expect(JSON.stringify(back)).not.toContain('example.com');
    expect(back.sessions[A.path].tabs[0].openUrl).toBeUndefined();
  });
});

describe('files the editor cannot show go to the Browser tab', () => {
  const base = () => addRepo(initialState(), A);
  const tabsOf = (s: ReturnType<typeof base>) => s.sessions[A.path].tabs;

  it('knows which files a browser can show, whatever the case', () => {
    for (const f of ['/h/a/doc.pdf', '/h/a/Photo.PNG', '/h/a/x.jpeg', '/h/a/clip.webm', '/h/a/v.WebP']) {
      expect(opensInBrowser(f)).toBe(true);
    }
    for (const f of ['/h/a/main.ts', '/h/a/page.html', '/h/a/logo.svg', '/h/a/pdf', '/h/a/.pdf', '/h/a/a.pdf.txt', '/h/a/archive.zip']) {
      expect(opensInBrowser(f)).toBe(false);
    }
  });

  it('opening a PDF shows it in a Browser tab instead of the editor', () => {
    const s = openFile(base(), A.path, '/home/u/a/my doc#1.pdf');
    expect(tabsOf(s)).toHaveLength(1);
    expect(tabsOf(s)[0]).toMatchObject({ kind: 'browser', openUrl: 'file:///home/u/a/my%20doc%231.pdf' });
    expect(tabsOf(s).some((t) => t.kind === 'editor')).toBe(false);
  });

  it('reuses the last Browser tab, like a link does', () => {
    let s = addBrowserTab(base(), A.path);
    const id = tabsOf(s)[0].id;
    s = openFile(s, A.path, '/home/u/a/pic.png');
    expect(tabsOf(s)).toHaveLength(1);
    expect(tabsOf(s)[0]).toMatchObject({ id, openUrl: 'file:///home/u/a/pic.png' });
    expect(s.sessions[A.path].activeTab).toBe(id);
  });

  it('text and code still open in the editor', () => {
    const s = openFile(base(), A.path, '/home/u/a/index.html');
    expect(tabsOf(s)[0]).toMatchObject({ kind: 'editor', path: '/home/u/a/index.html' });
  });

  it('only builds file addresses from plain absolute paths', () => {
    expect(fileUrl('/home/u/é à.pdf')).toBe('file:///home/u/%C3%A9%20%C3%A0.pdf');
    for (const bad of ['relative/a.pdf', '', '/home/u/a\n.pdf', '/home/u/a\u0000.pdf', '/' + 'a'.repeat(3100)]) {
      expect(fileUrl(bad)).toBeNull();
    }
    const s = base();
    expect(openFileInBrowser(s, A.path, 'relative/a.pdf')).toBe(s);
    expect(openFileInBrowser(s, '/home/u/none', '/home/u/a/a.pdf')).toBe(s);
  });

  it('a chat link still cannot open a file: address', () => {
    const s = base();
    expect(openBrowserUrl(s, A.path, 'file:///etc/passwd')).toBe(s);
  });
});
