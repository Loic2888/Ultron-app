import { describe, expect, it } from 'vitest';

import type { Connector } from './integrationsApi';
import { connectorKey, isSafeLink, parsePort, splitConnectors } from './integrationsModel';

const c = (name: string, state: Connector['state']): Connector => ({
  name,
  state,
  source: 'claude.ai',
  enabled: true,
});

describe('integrationsModel', () => {
  it('puts connected connectors first and sorts by name', () => {
    const { connected, other } = splitConnectors([
      c('Slack', 'connected'),
      c('Notion', 'needs_auth'),
      c('Gmail', 'connected'),
      c('Broken', 'failed'),
    ]);
    expect(connected.map((x) => x.name)).toEqual(['Gmail', 'Slack']);
    expect(other.map((x) => x.name)).toEqual(['Broken', 'Notion']);
  });

  it('builds the key the server expects', () => {
    expect(connectorKey('Google Calendar')).toBe('connector:Google Calendar');
  });

  it('accepts only valid ports', () => {
    expect(parsePort('587')).toBe(587);
    expect(parsePort(' 465 ')).toBe(465);
    for (const bad of ['', '0', '65536', 'abc', '58 7', '-1']) expect(parsePort(bad)).toBeNull();
  });

  it('opens https links only', () => {
    expect(isSafeLink('https://claude.ai/settings/connectors')).toBe(true);
    for (const bad of ['http://x.org', 'javascript:alert(1)', 'file:///etc/passwd', '']) {
      expect(isSafeLink(bad)).toBe(false);
    }
  });
});
