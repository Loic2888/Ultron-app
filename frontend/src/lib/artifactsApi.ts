/** Read the artifacts kept by the server (see server/artifacts_routes.py). */
import type { ArtifactFolder, DrivePublication } from '../components/Workbench/artifactModel';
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
  folder?: string | null;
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

async function send<T>(path: string, method: string, body?: unknown): Promise<T> {
  const res = await authedFetch(path, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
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
  return (await res.json()) as T;
}

export const listFolders = () => getJson<{ folders: ArtifactFolder[] }>('/v1/artifact-folders').then((r) => r.folders);
export const createFolder = (name: string) => send<ArtifactFolder>('/v1/artifact-folders', 'POST', { name });
export const renameFolder = (id: string, name: string) =>
  send<ArtifactFolder>(`/v1/artifact-folders/${encodeURIComponent(id)}`, 'PUT', { name });
export const deleteFolder = (id: string) =>
  send<{ moved: number }>(`/v1/artifact-folders/${encodeURIComponent(id)}`, 'DELETE');
export const moveArtifact = (id: string, folder: string | null) =>
  send<ArtifactSummary>(`/v1/artifacts/${encodeURIComponent(id)}/folder`, 'PUT', { folder });

export interface DeletePlan {
  token: string;
  summary: { title: string; type: string; versions: number; published: number };
}

/** Deleting takes two steps, like the files: what it does, then the one-shot token. */
export const prepareDelete = (id: string) =>
  send<DeletePlan>(`/v1/artifacts/${encodeURIComponent(id)}/prepare-delete`, 'POST');
export const deleteArtifact = (id: string, token: string) =>
  send<{ moved_to: string }>(`/v1/artifacts/${encodeURIComponent(id)}/delete`, 'POST', { token });

/** The file of an artifact as a blob (for a drag out of the app), with its name. */
export async function artifactFile(id: string, format: string): Promise<{ blob: Blob; name: string }> {
  const res = await authedFetch(`/v1/artifacts/${encodeURIComponent(id)}/export?format=${format}`);
  if (!res.ok) throw new WorkspaceError(res.status, describeStatus(res.status));
  const disposition = res.headers.get('Content-Disposition');
  const star = disposition ? /filename\*=UTF-8''([^;]+)/i.exec(disposition) : null;
  let name = `artifact.${format}`;
  if (star) {
    try {
      name = decodeURIComponent(star[1].trim());
    } catch {
      // keep the default
    }
  }
  return { blob: await res.blob(), name };
}
