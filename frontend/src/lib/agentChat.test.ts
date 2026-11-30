import { describe, expect, it } from 'vitest';
import { groupThreads } from './agentChat';
import type { AgentChatItem } from './journalApi';

const msg = (o: Partial<AgentChatItem>): AgentChatItem => ({
  ts: 1, repo: '/h/p', chat: 's1', agent: 'cybersecurity', from: 'Claude Code', to: 'cybersecurity',
  kind: 'delegate', text: '', task: 't1', ok: true, ...o,
});

describe('groupThreads', () => {
  it('puts a brief, its actions and its report in one thread, in order', () => {
    const [t] = groupThreads([
      msg({ ts: 3, kind: 'report', from: 'cybersecurity', to: 'Claude Code' }),
      msg({ ts: 1 }),
      msg({ ts: 2, kind: 'action' }),
    ]);
    expect(t.messages.map((m) => m.kind)).toEqual(['delegate', 'action', 'report']);
    expect(t.done).toBe(true);
  });

  it('keeps a thread open until the report arrives and marks a failed report', () => {
    expect(groupThreads([msg({})])[0].done).toBe(false);
    expect(groupThreads([msg({ ts: 2, kind: 'report', ok: false })])[0].ok).toBe(false);
  });

  it('separates tasks and windows, newest first', () => {
    const threads = groupThreads([
      msg({ ts: 1, task: 'a' }),
      msg({ ts: 5, task: 'b' }),
      msg({ ts: 3, task: 'a', chat: 's2' }),
    ]);
    expect(threads.map((t) => t.key)).toEqual(['s1:b', 's2:a', 's1:a']);
  });
});
