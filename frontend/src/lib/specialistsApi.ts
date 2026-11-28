/** Client for the specialist agents (server/specialist_routes.py). */
import { WorkspaceError, authedFetch, describeStatus } from './workspaceApi';

export interface Specialist {
  name: string;
  description: string;
  tools: string[];
  model: string;
  prompt: string;
}

export interface SpecialistTemplate extends Specialist {
  id: string;
}

export interface SpecialistsData {
  agents: Specialist[];
  templates: SpecialistTemplate[];
  tools: string[];
  models: string[];
  dir: string;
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

const json = (method: string, body?: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: body === undefined ? undefined : JSON.stringify(body),
});

export const fetchSpecialists = () => call<SpecialistsData>('/v1/specialists');
export const createSpecialist = (agent: Specialist) => call<Specialist>('/v1/specialists', json('POST', agent));
export const updateSpecialist = (agent: Specialist) =>
  call<Specialist>(`/v1/specialists/${encodeURIComponent(agent.name)}`, json('PUT', agent));
export const deleteSpecialist = (name: string) =>
  call<{ ok: boolean }>(`/v1/specialists/${encodeURIComponent(name)}`, json('DELETE'));
