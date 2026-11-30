import type { AgentChatItem } from './journalApi';

/** One brief to a sub-agent, what it did, and its report: a conversation. */
export interface AgentThread {
  key: string;
  agent: string;
  repo: string;
  startedAt: number;
  messages: AgentChatItem[];
  /** False while the agent has not handed its report back yet. */
  done: boolean;
  ok: boolean;
}

/** Group messages by the brief they belong to, newest conversation first. */
export function groupThreads(items: AgentChatItem[]): AgentThread[] {
  const byTask = new Map<string, AgentThread>();
  for (const it of items) {
    const key = `${it.chat}:${it.task}`;
    let t = byTask.get(key);
    if (!t) {
      t = { key, agent: it.agent, repo: it.repo, startedAt: it.ts, messages: [], done: false, ok: true };
      byTask.set(key, t);
    }
    t.messages.push(it);
    t.startedAt = Math.min(t.startedAt, it.ts);
    if (it.kind === 'report') {
      t.done = true;
      t.ok = it.ok;
    }
  }
  for (const t of byTask.values()) t.messages.sort((a, b) => a.ts - b.ts);
  return [...byTask.values()].sort((a, b) => b.startedAt - a.startedAt);
}
