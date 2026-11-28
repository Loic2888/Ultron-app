/**
 * Client for the Integrations page (server/jarvis_routes.py + integration_settings.py).
 * No secret ever comes back: the mail password is sent once and kept by the server.
 */
import { WorkspaceError, authedFetch, describeStatus } from './workspaceApi';

export interface GithubAccount {
  host: string;
  user: string;
  active: boolean;
}

export interface Connector {
  name: string;
  source: 'claude.ai' | 'local';
  state: 'connected' | 'needs_auth' | 'failed';
  enabled: boolean;
}

export interface MailAccount {
  configured: boolean;
  source: 'app' | 'env' | null;
  user: string | null;
  host: string | null;
  port: string | null;
  enabled?: boolean;
}

export interface IntegrationsStatus {
  github: { installed: boolean; logged_in: boolean; accounts: GithubAccount[]; enabled: boolean };
  connectors: {
    claude_installed: boolean;
    read_only_tools: number;
    items: Connector[];
    checked_at: number | null;
    refreshing: boolean;
  };
  mail_send: MailAccount & { enabled: boolean };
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

export const fetchIntegrationsStatus = (refresh = false) =>
  call<IntegrationsStatus>(`/v1/integrations/status${refresh ? '?refresh=true' : ''}`);

export const setIntegrationEnabled = (key: string, enabled: boolean) =>
  call<{ ok: boolean }>('/v1/integrations/enabled', json('POST', { key, enabled }));

export const switchGithubAccount = (user: string) =>
  call<{ active: string }>('/v1/integrations/github/switch', json('POST', { user }));

export interface MailForm {
  host: string;
  port: number;
  user: string;
  password: string;
  sender?: string;
}

export const saveMailAccount = (form: MailForm) => call<MailAccount>('/v1/integrations/mail', json('PUT', form));

export const removeMailAccount = () => call<MailAccount>('/v1/integrations/mail', json('DELETE'));

export const testMailAccount = () => call<{ ok: boolean; user: string }>('/v1/integrations/mail/test', json('POST'));

export const CONNECTORS_SETTINGS_URL = 'https://claude.ai/settings/connectors';
