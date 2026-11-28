import { Check, Copy, ExternalLink, GitBranch, Loader2, Mail, RefreshCw, Smartphone, SquareTerminal } from 'lucide-react';
import { useCallback, useEffect, useState, type CSSProperties, type ReactNode } from 'react';
import { useNavigate } from 'react-router';

import {
  CONNECTORS_SETTINGS_URL,
  fetchIntegrationsStatus,
  removeMailAccount,
  saveMailAccount,
  setIntegrationEnabled,
  switchGithubAccount,
  testMailAccount,
  type IntegrationsStatus,
} from '../../lib/integrationsApi';
import { STATE_LABEL, connectorKey, isSafeLink, parsePort, splitConnectors } from '../../lib/integrationsModel';
import { fetchPhoneStatus, type PhoneStatus } from '../../lib/journalApi';
import { useWorkspace } from './workspaceStore';

const card: CSSProperties = {
  background: 'var(--color-surface)',
  border: '1px solid var(--color-border)',
  borderRadius: 12,
};
const muted: CSSProperties = { color: 'var(--color-text-tertiary)' };
const btn: CSSProperties = {
  background: 'var(--color-bg-secondary)',
  color: 'var(--color-text-secondary)',
  border: '1px solid var(--color-border)',
};
const input: CSSProperties = { ...btn, color: 'var(--color-text)' };

function Switch({ on, label, onChange, disabled }: { on: boolean; label: string; onChange: (v: boolean) => void; disabled?: boolean }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      title={label}
      disabled={disabled}
      onClick={() => onChange(!on)}
      className="relative h-5 w-9 shrink-0 cursor-pointer rounded-full disabled:cursor-not-allowed disabled:opacity-40"
      style={{ background: on ? 'var(--color-accent)' : 'var(--color-border)' }}
    >
      <span
        className="absolute top-0.5 h-4 w-4 rounded-full"
        style={{ left: on ? 18 : 2, background: 'var(--color-bg)', transition: 'left 120ms' }}
      />
    </button>
  );
}

function Section({ icon, title, hint, children, right }: { icon: ReactNode; title: string; hint?: string; children: ReactNode; right?: ReactNode }) {
  return (
    <section className="p-4" style={card}>
      <div className="mb-2 flex items-center gap-2">
        {icon}
        <h2 className="text-sm font-semibold" style={{ color: 'var(--color-text)' }}>
          {title}
        </h2>
        <div className="ml-auto flex items-center gap-2">{right}</div>
      </div>
      {hint && (
        <p className="mb-3 text-xs" style={muted}>
          {hint}
        </p>
      )}
      {children}
    </section>
  );
}

function Dot({ color }: { color: string }) {
  return <span className="inline-block h-2 w-2 shrink-0 rounded-full" style={{ background: color }} />;
}

/** Everything Ultron can reach: GitHub, mail, the phone bot and the Claude connectors. */
export function IntegrationsPanel() {
  const navigate = useNavigate();
  const [status, setStatus] = useState<IntegrationsStatus | null>(null);
  const [phone, setPhone] = useState<PhoneStatus | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const [note, setNote] = useState('');
  const [copied, setCopied] = useState(false);
  const [mailOpen, setMailOpen] = useState(false);
  const [form, setForm] = useState({ host: 'smtp.gmail.com', port: '587', user: '', password: '', sender: '' });
  const activeRepo = useWorkspace((s) => s.activeRepo);

  const load = useCallback(async (refresh = false) => {
    try {
      setStatus(await fetchIntegrationsStatus(refresh));
      setError('');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Cannot read the integrations.');
    }
  }, []);

  useEffect(() => {
    void load();
    fetchPhoneStatus().then(setPhone).catch(() => setPhone(null));
  }, [load]);

  // The connector list is read in the background by the server (about 10 s).
  const refreshing = status?.connectors.refreshing ?? false;
  const empty = (status?.connectors.items.length ?? 0) === 0;
  useEffect(() => {
    if (!refreshing && !(status && empty && status.connectors.claude_installed)) return;
    const t = window.setTimeout(() => void load(), 3000);
    return () => window.clearTimeout(t);
  }, [refreshing, empty, status, load]);

  const run = async (name: string, fn: () => Promise<unknown>, done?: string) => {
    setBusy(name);
    setNote('');
    setError('');
    try {
      await fn();
      if (done) setNote(done);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'The action failed.');
    } finally {
      setBusy('');
    }
  };

  const toggle = (key: string, on: boolean) => run(`toggle:${key}`, () => setIntegrationEnabled(key, on));

  const copyLogin = async () => {
    try {
      await navigator.clipboard.writeText('gh auth login');
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // clipboard refused: the command is shown anyway
    }
  };

  const openTerminal = () => {
    const st = useWorkspace.getState();
    if (!st.activeRepo) return;
    st.addTerminal(st.activeRepo);
    navigate('/workspace');
  };

  const saveMail = () => {
    const port = parsePort(form.port);
    if (port === null) {
      setError('The port must be a number between 1 and 65535.');
      return;
    }
    void run(
      'mail-save',
      async () => {
        await saveMailAccount({ host: form.host.trim(), port, user: form.user.trim(), password: form.password, sender: form.sender.trim() });
        setForm((f) => ({ ...f, password: '' }));
        setMailOpen(false);
      },
      'Mail account saved. Use "Test login" to check it.',
    );
  };

  if (!status) {
    return (
      <div className="flex items-center gap-3 p-4 text-sm" style={{ color: 'var(--color-text-secondary)' }}>
        {error ? <span style={{ color: 'var(--color-error)' }}>{error}</span> : <><Loader2 size={16} className="animate-spin" /> Reading your integrations…</>}
      </div>
    );
  }

  const gh = status.github;
  const mail = status.mail_send;
  const { connected, other } = splitConnectors(status.connectors.items);
  const sourceLabel = mail.source === 'app' ? 'saved in this app' : mail.source === 'env' ? 'from .env.local' : '';

  return (
    <div className="flex flex-col gap-4">
      {(error || note) && (
        <div role={error ? 'alert' : 'status'} className="rounded-lg px-3 py-2 text-xs" style={{ ...btn, color: error ? 'var(--color-error)' : 'var(--color-text)' }}>
          {error || note}
        </div>
      )}

      <Section
        icon={<GitBranch size={16} style={{ color: 'var(--color-accent)' }} />}
        title="GitHub"
        hint="Through the gh program you are logged in with. Ultron never sees the token."
        right={
          <>
            <span className="text-xs" style={muted}>Ultron can use</span>
            <Switch on={gh.enabled} label="Let Ultron use GitHub" disabled={busy === 'toggle:github'} onChange={(v) => void toggle('github', v)} />
          </>
        }
      >
        {!gh.installed ? (
          <p className="text-xs" style={{ color: 'var(--color-warning)' }}>gh is not installed.</p>
        ) : gh.accounts.length === 0 ? (
          <p className="text-xs" style={{ color: 'var(--color-warning)' }}>Not logged in. Run <code>gh auth login</code> in a terminal.</p>
        ) : (
          <ul className="flex flex-col gap-1.5">
            {gh.accounts.map((a) => (
              <li key={`${a.host}/${a.user}`} className="flex items-center gap-2 text-sm">
                <Dot color={a.active ? '#22c55e' : 'var(--color-border)'} />
                <span style={{ color: 'var(--color-text)' }}>{a.user}</span>
                <span className="text-xs" style={muted}>{a.host}</span>
                {a.active ? (
                  <span className="text-xs" style={{ color: '#22c55e' }}>active</span>
                ) : (
                  <button
                    type="button"
                    className="ml-auto cursor-pointer rounded-lg px-2.5 py-1 text-xs"
                    style={btn}
                    disabled={busy === `gh:${a.user}`}
                    onClick={() => void run(`gh:${a.user}`, () => switchGithubAccount(a.user), `Active account: ${a.user}`)}
                  >
                    Use this account
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
        <div className="mt-3 flex flex-wrap items-center gap-2 text-xs" style={muted}>
          Add another account:
          <code className="rounded px-1.5 py-0.5" style={btn}>gh auth login</code>
          <button type="button" className="inline-flex cursor-pointer items-center gap-1 rounded-lg px-2 py-1" style={btn} onClick={copyLogin}>
            {copied ? <Check size={12} /> : <Copy size={12} />} Copy
          </button>
          <button
            type="button"
            className="inline-flex cursor-pointer items-center gap-1 rounded-lg px-2 py-1 disabled:opacity-40"
            style={btn}
            disabled={!activeRepo}
            title={activeRepo ? undefined : 'Open a repository first'}
            onClick={openTerminal}
          >
            <SquareTerminal size={12} /> Open a terminal
          </button>
        </div>
      </Section>

      <Section
        icon={<Mail size={16} style={{ color: 'var(--color-accent)' }} />}
        title="Sending mail"
        hint="The address Ultron sends from, after you approve each mail. Reading mail goes through the Gmail connector below."
        right={
          <>
            <span className="text-xs" style={muted}>Ultron can use</span>
            <Switch on={mail.enabled} label="Let Ultron send mail" disabled={busy === 'toggle:mail'} onChange={(v) => void toggle('mail', v)} />
          </>
        }
      >
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <Dot color={mail.configured ? '#22c55e' : 'var(--color-border)'} />
          {mail.configured ? (
            <>
              <span style={{ color: 'var(--color-text)' }}>{mail.user}</span>
              <span className="text-xs" style={muted}>{mail.host}:{mail.port} · {sourceLabel}</span>
            </>
          ) : (
            <span style={muted}>No account set up.</span>
          )}
          <div className="ml-auto flex gap-2">
            {mail.configured && (
              <button type="button" className="cursor-pointer rounded-lg px-2.5 py-1 text-xs" style={btn} disabled={busy === 'mail-test'} onClick={() => void run('mail-test', async () => { const r = await testMailAccount(); setNote(`Login works for ${r.user}. Nothing was sent.`); })}>
                {busy === 'mail-test' ? 'Testing…' : 'Test login'}
              </button>
            )}
            <button type="button" className="cursor-pointer rounded-lg px-2.5 py-1 text-xs" style={btn} onClick={() => setMailOpen((o) => !o)}>
              {mail.configured ? 'Change account' : 'Set up'}
            </button>
            {mail.source === 'app' && (
              <button type="button" className="cursor-pointer rounded-lg px-2.5 py-1 text-xs" style={btn} disabled={busy === 'mail-remove'} onClick={() => { if (window.confirm('Forget the mail account saved in this app?')) void run('mail-remove', removeMailAccount, 'Mail account removed.'); }}>
                Remove
              </button>
            )}
          </div>
        </div>
        {mailOpen && (
          <form
            className="mt-3 grid gap-2 sm:grid-cols-2"
            onSubmit={(e) => {
              e.preventDefault();
              saveMail();
            }}
          >
            {([
              ['host', 'Mail server', 'smtp.gmail.com', 'text'],
              ['port', 'Port', '587', 'text'],
              ['user', 'Account (address)', 'you@gmail.com', 'text'],
              ['password', 'App password', '16 characters from your Google account', 'password'],
              ['sender', 'Send as (optional)', 'same as the account', 'text'],
            ] as const).map(([key, label, ph, type]) => (
              <label key={key} className="text-xs" style={muted}>
                {label}
                <input
                  type={type}
                  value={form[key]}
                  onChange={(e) => setForm((f) => ({ ...f, [key]: e.target.value }))}
                  placeholder={ph}
                  autoComplete={type === 'password' ? 'new-password' : 'off'}
                  spellCheck={false}
                  aria-label={label}
                  className="mt-1 w-full rounded-lg px-2 py-1.5 text-xs"
                  style={input}
                />
              </label>
            ))}
            <div className="flex items-end justify-end gap-2 sm:col-span-2">
              <span className="mr-auto text-xs" style={muted}>The password stays on this machine (private file, never shown again).</span>
              <button type="submit" className="cursor-pointer rounded-lg px-3 py-1.5 text-xs font-medium disabled:opacity-40" style={btn} disabled={!form.host || !form.user || !form.password || busy === 'mail-save'}>
                Save
              </button>
            </div>
          </form>
        )}
      </Section>

      <Section
        icon={<Smartphone size={16} style={{ color: 'var(--color-accent)' }} />}
        title="Phone (Telegram bot)"
        hint="Set with OPENULTRON_PHONE_BOT_TOKEN and OPENULTRON_PHONE_OWNER_ID in .env.local, then restart."
      >
        <div className="flex items-center gap-2 text-sm">
          <Dot color={phone?.running ? '#22c55e' : 'var(--color-border)'} />
          <span style={{ color: 'var(--color-text)' }}>
            {!phone ? '…' : !phone.configured ? 'Off (no bot configured)' : phone.running ? 'On' : 'Configured: restart the server to start it'}
          </span>
        </div>
      </Section>

      <Section
        icon={<ExternalLink size={16} style={{ color: 'var(--color-accent)' }} />}
        title="Claude connectors"
        hint="Linked to your Claude account. Claude Code windows see all the connected ones. The switch only decides whether Ultron may read through it."
        right={
          <>
            <span className="text-xs" style={muted}>
              {connected.length} connected · {other.length} to sign in
            </span>
            <button type="button" className="inline-flex cursor-pointer items-center gap-1 rounded-lg px-2.5 py-1 text-xs" style={btn} disabled={refreshing} onClick={() => void load(true)}>
              <RefreshCw size={12} className={refreshing ? 'animate-spin' : undefined} /> Refresh
            </button>
          </>
        }
      >
        {!status.connectors.claude_installed ? (
          <p className="text-xs" style={{ color: 'var(--color-warning)' }}>The claude program was not found.</p>
        ) : empty ? (
          <p className="flex items-center gap-2 text-xs" style={muted}><Loader2 size={12} className="animate-spin" /> Reading the connector list (about 10 seconds)…</p>
        ) : (
          <>
            <ul className="flex flex-col">
              {connected.map((c) => (
                <li key={c.name} className="flex items-center gap-2 py-1.5 text-sm" style={{ borderBottom: '1px solid var(--color-border)' }}>
                  <Dot color="#22c55e" />
                  <span style={{ color: 'var(--color-text)' }}>{c.name}</span>
                  <span className="text-xs" style={muted}>{c.source === 'local' ? 'local' : STATE_LABEL[c.state]}</span>
                  <span className="ml-auto flex items-center gap-2">
                    <span className="text-xs" style={muted}>Ultron</span>
                    <Switch on={c.enabled} label={`Let Ultron read through ${c.name}`} disabled={busy === `toggle:${connectorKey(c.name)}`} onChange={(v) => void toggle(connectorKey(c.name), v)} />
                  </span>
                </li>
              ))}
            </ul>
            {other.length > 0 && (
              <details className="mt-3">
                <summary className="cursor-pointer text-xs" style={muted}>{other.length} not connected yet</summary>
                <ul className="mt-2 flex flex-col">
                  {other.map((c) => (
                    <li key={c.name} className="flex items-center gap-2 py-1.5 text-sm" style={{ borderBottom: '1px solid var(--color-border)' }}>
                      <Dot color={c.state === 'failed' ? 'var(--color-error)' : 'var(--color-warning)'} />
                      <span style={{ color: 'var(--color-text-secondary)' }}>{c.name}</span>
                      <span className="text-xs" style={muted}>{STATE_LABEL[c.state]}</span>
                      {isSafeLink(CONNECTORS_SETTINGS_URL) && (
                        <a href={CONNECTORS_SETTINGS_URL} target="_blank" rel="noopener noreferrer" className="ml-auto inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-xs" style={btn}>
                          Connect <ExternalLink size={11} />
                        </a>
                      )}
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </>
        )}
      </Section>
    </div>
  );
}
