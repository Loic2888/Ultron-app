/** Settings of the headless browser of the Claude Code windows (server/browser_routes.py). */
import { WorkspaceError, authedFetch, describeStatus } from './workspaceApi';

export interface BrowserStatus {
  enabled: boolean;
  available: boolean;
  problem: string;
  chromium: string | null;
  package: string;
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

export const fetchBrowserStatus = () => call<BrowserStatus>('/v1/browser/settings');

export const setBrowserEnabled = (enabled: boolean) =>
  call<BrowserStatus>('/v1/browser/settings', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  });
