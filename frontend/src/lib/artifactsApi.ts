/** Read the artifacts kept by the server (see server/artifacts_routes.py). */
import { WorkspaceError, authedFetch, describeStatus } from './workspaceApi';

export type ArtifactType = 'html' | 'markdown' | 'csv' | 'json' | 'sheets';

export interface ArtifactSummary {
  id: string;
  title: string;
  type: ArtifactType;
  repo: string | null;
  window: string | null;
  created_at: number;
  updated_at: number;
  version: number;
  versions: number[];
  size: number;
}

export interface ArtifactFull extends ArtifactSummary {
  shown_version: number;
  content: string;
}

async function getJson<T>(path: string): Promise<T> {
  const res = await authedFetch(path);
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

export const listArtifacts = () => getJson<{ artifacts: ArtifactSummary[] }>('/v1/artifacts').then((r) => r.artifacts);

export const getArtifact = (id: string, version?: number) =>
  getJson<ArtifactFull>(`/v1/artifacts/${encodeURIComponent(id)}${version ? `?version=${version}` : ''}`);
