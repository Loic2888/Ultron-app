import { useEffect, useState } from 'react';
import { Globe } from 'lucide-react';

import {
  type BrowserStatus,
  clearProfile,
  fetchBrowserStatus,
  prepareClearProfile,
  setBrowserEnabled,
  setProfilePersistent,
} from '../../lib/browserApi';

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

  const run = async (job: () => Promise<BrowserStatus | null>) => {
    setBusy(true);
    try {
      const next = await job();
      if (next) setStatus(next);
      setError('');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save.');
    } finally {
      setBusy(false);
    }
  };

  const toggle = () => status && void run(() => setBrowserEnabled(!status.enabled));
  const toggleProfile = () => {
    if (!status) return;
    if (
      !status.persistent_profile &&
      !window.confirm(
        'Keep the sign-ins of the Browser tab?\n\nA Claude Code window linked to a Browser tab can see every site you are signed in to there. Do not sign in to your main Google account or to anything that can send mail or spend money.',
      )
    ) {
      return;
    }
    void run(() => setProfilePersistent(!status.persistent_profile));
  };
  const clear = () =>
    void run(async () => {
      const plan = await prepareClearProfile();
      const ok = window.confirm(
        `Clear the kept profile?\n\n${plan.summary.files} files (${plan.summary.mb} MB) of sign-ins and cookies move to ~/.jarvis-trash, where you can get them back. You will be signed out of every site.`,
      );
      if (!ok) return null;
      return (await clearProfile(plan.token)).settings;
    });

  return (
    <section className="metal-panel rounded-lg p-5 max-w-2xl flex flex-col gap-2.5">
      <h2 className="flex items-center gap-2 text-sm font-semibold" style={{ color: 'var(--color-text)' }}>
        <Globe size={16} style={{ color: 'var(--color-accent)' }} /> Browser
      </h2>
      <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
        Lets a Claude Code window open pages, read them and take screenshots, to test what it builds, and gives you
        the Browser tab (the globe button next to the tabs) to see and use a page yourself. It is a headless
        Chromium with its own empty profile: none of your sign-ins or cookies (unless you choose to keep sign-ins for the Browser tab, below).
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
          onClick={toggle}
        >
          {status?.enabled ? 'Turn off' : 'Turn on'}
        </button>
        <span className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
          {!status ? '…' : status.enabled ? (status.available ? 'On' : 'On, but not available') : 'Off'}
        </span>
      </div>
      <div className="flex flex-col gap-1.5 pt-2" style={{ borderTop: '1px solid #000' }}>
        <h3 className="text-xs font-semibold" style={{ color: 'var(--color-text)' }}>
          Sign-ins of the Browser tab
        </h3>
        <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
          By default every Browser tab starts with an empty profile and forgets everything when it closes. You can keep
          one dedicated profile (never your own Chrome) and sign in to sites yourself.
        </p>
        <p className="text-xs" style={{ color: 'var(--color-warning, #f59e0b)' }}>
          A Claude Code window linked to a Browser tab sees every site you are signed in to. Keep your main Google
          account out of it: it would let the window read your mail or Drive without the usual Accept / Refuse cards.
          One Browser tab at a time while sign-ins are kept.
        </p>
        <div className="flex items-center gap-3 pt-1">
          <button
            type="button"
            className="metal-btn text-xs"
            aria-pressed={status?.persistent_profile ?? false}
            disabled={busy || !status}
            onClick={toggleProfile}
          >
            {status?.persistent_profile ? 'Stop keeping sign-ins' : 'Keep sign-ins'}
          </button>
          <button
            type="button"
            className="metal-btn text-xs"
            disabled={busy || !status?.profile.exists}
            title="Moves the profile to ~/.jarvis-trash (nothing is deleted)"
            onClick={clear}
          >
            Clear the profile…
          </button>
          <span className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
            {!status
              ? '…'
              : status.persistent_profile
                ? 'Kept'
                : 'Throwaway'}
            {status?.profile.exists ? ` · ${status.profile.files} files, ${status.profile.mb} MB` : ''}
          </span>
        </div>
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
