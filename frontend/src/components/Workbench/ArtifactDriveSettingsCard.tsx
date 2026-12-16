import { useEffect, useState } from 'react';
import { CloudUpload } from 'lucide-react';

import { type DriveScope, getDriveScope, setDriveScope } from '../../lib/artifactsApi';

const CHOICES: { value: DriveScope; label: string; hint: string }[] = [
  { value: 'private', label: 'Only me', hint: 'The file is private. Nobody else can open it.' },
  {
    value: 'anyone_with_link',
    label: 'Anyone with the link',
    hint: 'A second card asks you before the file is opened to anyone who has the link.',
  },
];

/** Settings → who can open an artifact a window publishes on your Google Drive (private until you change it). */
export function ArtifactDriveSettingsCard() {
  const [scope, setScope] = useState<DriveScope | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    getDriveScope()
      .then(setScope)
      .catch((err) => setError(err instanceof Error ? err.message : 'Could not read this setting.'));
  }, []);

  const choose = async (next: DriveScope) => {
    if (next === scope) return;
    setBusy(true);
    try {
      setScope(await setDriveScope(next));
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
        <CloudUpload size={16} style={{ color: 'var(--color-accent)' }} /> Artifacts on Google Drive
      </h2>
      <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
        When a window publishes an artifact on your Drive (it needs the Google Drive connector turned on), this
        decides who can open it unless you asked for something else in that message. Each publication still asks
        you first.
      </p>
      <div role="radiogroup" aria-label="Who can open a published artifact" className="flex flex-col gap-1.5">
        {CHOICES.map((c) => (
          <label key={c.value} className="flex items-start gap-2 text-xs" style={{ color: 'var(--color-text)' }}>
            <input
              type="radio"
              name="artifact-drive-scope"
              checked={scope === c.value}
              disabled={busy || scope === null}
              onChange={() => void choose(c.value)}
            />
            <span>
              {c.label}
              <span className="block" style={{ color: 'var(--color-text-tertiary)' }}>
                {c.hint}
              </span>
            </span>
          </label>
        ))}
      </div>
      <p className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
        A new version of an artifact is a new file on Drive, with a new link.
      </p>
      {error && (
        <div role="alert" className="text-xs" style={{ color: 'var(--color-error)' }}>
          {error}
        </div>
      )}
    </section>
  );
}
