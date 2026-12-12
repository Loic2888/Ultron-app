/**
 * Client for the journal routes (server/journal.py): the action log, the Claude
 * Code memory and the last known plan usage. Everything stays on this machine.
 */
import { WorkspaceError, authedFetch, describeStatus } from './workspaceApi';

export interface LogItem {
  ts: number;
  level: 'info' | 'warn' | 'error';
  category: string;
  message: string;
  repo: string | null;
}

export interface MemoryItem {
  ts: number;
  repo: string;
  chat: string;
  prompt: string;
  files: string[];
  tools: Record<string, number>;
  answer: string;
  ok: boolean;
  seconds: number;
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

/** Periods the pages offer (days). The server keeps logs 180 days and tasks 90 days. */
export const LOG_PERIODS = [
  { days: 7, label: '7 days' },
  { days: 30, label: '1 month' },
  { days: 90, label: '3 months' },
  { days: 180, label: '6 months' },
];
export const TASK_PERIODS = LOG_PERIODS.filter((p) => p.days <= 90);

/** `?days=30&q=text&limit=500`, leaving out what is empty. */
export function journalQuery(opts: { days?: number; q?: string; limit?: number }): string {
  const sp = new URLSearchParams();
  if (opts.days) sp.set('days', String(opts.days));
  if (opts.q && opts.q.trim()) sp.set('q', opts.q.trim());
  if (opts.limit) sp.set('limit', String(opts.limit));
  const s = sp.toString();
  return s ? `?${s}` : '';
}

export const fetchLogs = (opts: { days?: number; q?: string; limit?: number } = {}) =>
  call<{ entries: LogItem[] }>(`/v1/journal/logs${journalQuery({ limit: 1000, ...opts })}`).then((r) => r.entries);

export const clearServerLogs = () => call<{ ok: boolean }>('/v1/journal/logs', { method: 'DELETE' });

export const fetchMemory = (opts: { days?: number; q?: string; limit?: number } = {}) =>
  call<{ entries: MemoryItem[] }>(`/v1/journal/memory${journalQuery({ limit: 500, ...opts })}`).then(
    (r) => r.entries,
  );

/** One message between a Claude Code window and a sub-agent (server/agent_chat.py). */
export interface AgentChatItem {
  ts: number;
  repo: string;
  chat: string;
  agent: string;
  from: string;
  to: string;
  kind: 'delegate' | 'action' | 'report';
  text: string;
  task: string;
  ok: boolean;
}

export const fetchAgentChat = (opts: { days?: number; q?: string; limit?: number } = {}) =>
  call<{ entries: AgentChatItem[] }>(`/v1/journal/agent-chat${journalQuery({ limit: 2000, ...opts })}`).then(
    (r) => r.entries,
  );

export interface RepoMemory {
  slug: string;
  repo: string;
  name: string;
  files: { name: string; size: number; modified: number }[];
}

/** One memory folder per repo (notes, what works, what does not). */
export const fetchRepoMemories = () =>
  call<{ repos: RepoMemory[] }>('/v1/memory/repos').then((r) => r.repos);

export const fetchRepoMemoryFile = (slug: string, name: string) =>
  call<{ text: string }>(
    `/v1/memory/repos/${encodeURIComponent(slug)}/files/${name.split('/').map(encodeURIComponent).join('/')}`,
  ).then((r) => r.text);

export interface SkillInfo {
  name: string;
  description: string;
  created_by: string;
  created_at: string;
  modified: number;
}

export interface SkillCategory {
  category: string;
  skills: SkillInfo[];
}

/** Skills made by the windows and the agents, sorted by category. */
export const fetchSkills = () =>
  call<{ categories: SkillCategory[]; dir: string }>('/v1/memory/skills');

export const fetchSkill = (category: string, skill: string) =>
  call<{ text: string }>(
    `/v1/memory/skills/${encodeURIComponent(category)}/${encodeURIComponent(skill)}`,
  ).then((r) => r.text);

/** Who made a skill, in words: "window", an agent's name, or unknown. */
export const skillAuthor = (by: string) => (by === 'window' ? 'a Claude Code window' : by ? `the ${by} agent` : 'unknown');

/** The rules shared by every repo (put in every Claude Code window's prompt). */
export const fetchGeneralRules = () =>
  call<{ text: string; max_bytes: number }>('/v1/memory/general');

export const saveGeneralRules = (text: string) =>
  call<{ ok: boolean }>('/v1/memory/general', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
  });

export interface JournalInfo {
  journal_dir: string;
  memory_dir: string;
  log_entries: number;
  task_entries: number;
}

export const fetchJournalInfo = () => call<JournalInfo>('/v1/journal/info');

export interface PhoneStatus {
  configured: boolean;
  running: boolean;
  max_per_hour: number | null;
  max_text: number | null;
  turn_seconds: number | null;
  five_hour_stop: number | null;
  week_stop: number | null;
}

export const fetchPhoneStatus = () => call<PhoneStatus>('/v1/phone/status');

/** Fire and forget: a failed log line must never disturb the screen. */
export function logAction(category: string, message: string, repo?: string, level: LogItem['level'] = 'info'): void {
  call('/v1/journal/logs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ category, message, repo: repo ?? null, level }),
  }).catch(() => undefined);
}

export interface ServerUsage {
  seen_at: number;
  windows: unknown;
}

export const fetchUsage = () =>
  call<{ usage: ServerUsage | null }>('/v1/claude/usage').then((r) => r.usage);

/** Asks the server to read fresh usage (one tiny `claude` request, throttled). */
export const refreshUsage = () =>
  call<{ usage: ServerUsage | null }>('/v1/claude/usage/refresh', { method: 'POST' }).then((r) => r.usage);

const pad = (n: number) => String(n).padStart(2, '0');

/** "22/11/2026 à 18h52" */
export function formatStamp(ts: number): string {
  const d = new Date(ts);
  return `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()} à ${pad(d.getHours())}h${pad(d.getMinutes())}`;
}

export const repoName = (path: string) => path.split('/').filter(Boolean).pop() ?? path;
