import { useEffect, useState } from 'react';
import { Globe } from 'lucide-react';

import { type BrowserStatus, fetchBrowserStatus, setBrowserEnabled } from '../../lib/browserApi';

/** Settings → headless browser for the Claude Code windows (off until you turn it on). */
export function BrowserSettingsCard() {
  const [status, setStatus] = useState<BrowserStatus | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    fetchBrowserStatus()
      .then(setStatus)
      .catch((err) => setError(err instanceof Error ? err.message : 'Could not read the browser settings.'));
  }, []);

  const toggle = async () => {
    if (!status) return;
    setBusy(true);
    try {
      setStatus(await setBrowserEnabled(!status.enabled));
      setError('');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="metal-panel rounded-lg p-5 max-w-2xl flex flex-col gap-2.5">
      <h2 className="flex items-center gap-2 text-sm font-semibold" style={{ color: 'var(--color-text)' }}>
        <Globe size={16} style={{ color: 'var(--color-accent)' }} /> Browser
      </h2>
      <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
        Lets a Claude Code window open pages, read them and take screenshots, to test what it builds, and gives you
        the Browser tab (the globe button next to the tabs) to see and use a page yourself. It is a headless
        Chromium with its own empty profile: none of your sign-ins or cookies.
      </p>
      <ul className="text-xs list-disc pl-5" style={{ color: 'var(--color-text-secondary)' }}>
        <li>
          Any address opens without asking, localhost and file: included (your choice: a web page may hold
          instructions meant for the AI).
        </li>
        <li>A Browser tab can share its page with a Claude Code window: it only looks until you let it act, and you can take the browser back at any time.</li>
        <li>Running free code in the page is allowed too. Sending your files to a page is refused.</li>
        <li>Applies to windows opened after you change it. A Browser tab stops after 30 minutes without use.</li>
      </ul>
      <div className="flex items-center gap-3 pt-1">
        <button
          type="button"
          className="metal-btn text-xs"
          aria-pressed={status?.enabled ?? false}
          disabled={busy || !status || (!status.available && !status.enabled)}
          onClick={() => void toggle()}
        >
          {status?.enabled ? 'Turn off' : 'Turn on'}
        </button>
        <span className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
          {!status ? '…' : status.enabled ? (status.available ? 'On' : 'On, but not available') : 'Off'}
        </span>
      </div>
      {status && status.problem && (
        <div role="alert" className="text-xs" style={{ color: 'var(--color-warning, #f59e0b)' }}>
          {status.problem}
        </div>
      )}
      {error && (
        <div role="alert" className="text-xs" style={{ color: 'var(--color-error)' }}>
          {error}
        </div>
      )}
    </section>
  );
}
