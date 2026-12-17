import { describe, expect, it, vi } from 'vitest';

import { publishOnDrive, type PublishDeps } from './publishOnDrive';
import { publishPrompt } from './artifactModel';
import type { Tab } from './workspaceModel';

const ID = 'a-0123456789ab';

function deps(over: Partial<PublishDeps> = {}) {
  const tab = { id: 7, kind: 'claude', title: 'Claude Code 2', chat: 'chat-2' } as unknown as Tab;
  const calls: string[] = [];
  const d: PublishDeps = {
    repo: '/r',
    activeTabId: () => 3,
    addClaudeTab: () => void calls.push('add'),
    lastTab: () => tab,
    openChat: async () => void calls.push('open'),
    chatState: () => ({ status: 'ready' }),
    send: async (_k, text) => void calls.push(`send:${text}`),
    closeChat: async () => void calls.push('closeChat'),
    closeTab: (_r, id) => void calls.push(`closeTab:${id}`),
    selectTab: (_r, id) => void calls.push(`select:${id}`),
    ...over,
  };
  return { d, calls };
}

describe('publishOnDrive', () => {
  it('opens a window and sends the fixed request once, leaving the new window in place', async () => {
    const { d, calls } = deps();
    expect(await publishOnDrive(ID, d)).toBeNull();
    expect(calls).toEqual(['add', 'open', `send:${publishPrompt(ID)}`]);
  });

  it('refuses a bad id before opening anything', async () => {
    const { d, calls } = deps();
    expect(await publishOnDrive('../x', d)).toMatch(/not an artifact id/i);
    expect(calls).toEqual([]);
  });

  it('closes the new window and goes back to the list when the chat does not start', async () => {
    const { d, calls } = deps({ chatState: () => ({ status: 'error', error: 'The `claude` program was not found.' }) });
    expect(await publishOnDrive(ID, d)).toBe('The `claude` program was not found.');
    expect(calls).toEqual(['add', 'open', 'closeChat', 'closeTab:7', 'select:3']);
  });

  it('does the same when sending fails, and when the chat cannot even be opened', async () => {
    const sendFails = deps({ send: vi.fn().mockRejectedValue(new Error('server down')) });
    expect(await publishOnDrive(ID, sendFails.d)).toBe('server down');
    expect(sendFails.calls).toContain('closeTab:7');
    const openFails = deps({ openChat: vi.fn().mockRejectedValue(new Error('no session')) });
    expect(await publishOnDrive(ID, openFails.d)).toBe('no session');
    expect(openFails.calls.slice(-2)).toEqual(['closeTab:7', 'select:3']);
  });

  it('survives a window that fails to close, and a missing previous tab', async () => {
    const { d, calls } = deps({
      chatState: () => undefined,
      closeChat: () => Promise.reject(new Error('already gone')),
      activeTabId: () => undefined,
    });
    expect(await publishOnDrive(ID, d)).toMatch(/did not start/);
    expect(calls).toEqual(['add', 'open', 'closeTab:7']); // no select: there was nothing to go back to
  });

  it('reports a tab that is not a chat', async () => {
    const { d } = deps({ lastTab: () => ({ id: 1, kind: 'terminal' }) as unknown as Tab });
    expect(await publishOnDrive(ID, d)).toMatch(/could not be opened/);
  });
});
