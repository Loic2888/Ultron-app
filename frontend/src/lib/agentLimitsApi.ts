/** Client for the live sub-agents and their limits (server/agent_limits_routes.py). */
import { WorkspaceError, authedFetch, describeStatus } from './workspaceApi';

export interface AgentLimits {
  total: number;
  per_type: Record<string, number>;
}

export interface RunningAgent {
  id: string;
  /** Claude session (conversation) that started it. */
  session: string;
  type: string;
  description: string;
  cwd: string;
  worktree: boolean;
  last_tool: string;
  seconds: number;
  idle_seconds: number;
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

export const fetchRunningAgents = () =>
  call<{ agents: RunningAgent[]; limits: AgentLimits }>('/v1/agents/running');

export const saveAgentLimits = (limits: AgentLimits) =>
  call<{ limits: AgentLimits }>('/v1/agents/limits', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(limits),
  });

/** "3 min 05 s" style duration. */
export function durationLabel(seconds: number): string {
  if (seconds < 60) return `${seconds} s`;
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  if (m < 60) return `${m} min ${String(s).padStart(2, '0')} s`;
  return `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')} min`;
}
