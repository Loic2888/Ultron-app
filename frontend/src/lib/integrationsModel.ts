import type { Connector } from './integrationsApi';

export const connectorKey = (name: string): string => `connector:${name}`;

export const STATE_LABEL: Record<Connector['state'], string> = {
  connected: 'Connected',
  needs_auth: 'Needs sign-in',
  failed: 'Not reachable',
};

/** Connected first, then the rest; each group sorted by name. */
export function splitConnectors(items: Connector[]): { connected: Connector[]; other: Connector[] } {
  const byName = (a: Connector, b: Connector) => a.name.localeCompare(b.name);
  return {
    connected: items.filter((c) => c.state === 'connected').sort(byName),
    other: items.filter((c) => c.state !== 'connected').sort(byName),
  };
}

/** `https://...` addresses only: the page never opens anything else. */
export const isSafeLink = (url: string): boolean => /^https:\/\/[^\s]+$/.test(url);

/** Port from the form, or null when it is not a valid TCP port. */
export function parsePort(text: string): number | null {
  if (!/^\d{1,5}$/.test(text.trim())) return null;
  const n = Number(text.trim());
  return n >= 1 && n <= 65535 ? n : null;
}
