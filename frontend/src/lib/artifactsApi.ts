/** Read the artifacts kept by the server (see server/artifacts_routes.py). */
import type { DrivePublication } from '../components/Workbench/artifactModel';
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
  drive?: DrivePublication[];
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

/** Download an artifact as a file: the server makes it, the browser saves it. */
export async function downloadArtifact(
  id: string,
  format: string,
  options: { version?: number; sheet?: number } = {},
  fileNameOf: (disposition: string | null) => string = () => `artifact.${format}`,
): Promise<string> {
  const params = new URLSearchParams({ format });
  if (options.version) params.set('version', String(options.version));
  if (options.sheet !== undefined) params.set('sheet', String(options.sheet));
  const res = await authedFetch(`/v1/artifacts/${encodeURIComponent(id)}/export?${params}`);
  if (!res.ok) {
    let detail: string | undefined;
    try {
      detail = ((await res.json()) as { detail?: string }).detail;
    } catch {
      // not JSON
    }
    throw new WorkspaceError(res.status, describeStatus(res.status, detail));
  }
  const name = fileNameOf(res.headers.get('Content-Disposition'));
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
  return name;
}

export type DriveScope = 'private' | 'anyone_with_link';

export interface DriveSettings {
  scope: DriveScope;
  folder: boolean;
  folder_name: string;
}

export const getDriveSettings = () => getJson<DriveSettings>('/v1/artifact-drive/settings');

export async function forgetDriveFolder(): Promise<void> {
  const res = await authedFetch('/v1/artifact-drive/folder', { method: 'DELETE' });
  if (!res.ok) throw new WorkspaceError(res.status, describeStatus(res.status));
}

export async function setDriveScope(scope: DriveScope): Promise<DriveScope> {
  const res = await authedFetch('/v1/artifact-drive/settings', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ scope }),
  });
  if (!res.ok) {
    let detail: string | undefined;
    try {
      detail = ((await res.json()) as { detail?: string }).detail;
    } catch {
      // not JSON
    }
    throw new WorkspaceError(res.status, describeStatus(res.status, detail));
  }
  return ((await res.json()) as { scope: DriveScope }).scope;
}
