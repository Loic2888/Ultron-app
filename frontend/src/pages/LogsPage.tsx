import { useCallback, useEffect, useRef, useState } from 'react';
import { Copy, Search, Trash2 } from 'lucide-react';

import { LOG_PERIODS, clearServerLogs, fetchLogs, formatStamp, type LogItem } from '../lib/journalApi';

const LEVEL_COLORS: Record<string, string> = {
  info: 'var(--color-text)',
  warn: 'var(--color-warning)',
  error: 'var(--color-error)',
};

/** Everything the workbench did, kept on disk by the server: repos, chats, terminals, files. */
export function LogsPage() {
  const [entries, setEntries] = useState<LogItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [days, setDays] = useState(7);
  const [query, setQuery] = useState('');
  const bottomRef = useRef<HTMLDivElement>(null);

  const load = useCallback(async () => {
    try {
      setEntries(await fetchLogs({ days, q: query }));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [days, query]);

  useEffect(() => {
    void load();
    const t = setInterval(() => void load(), 3000);
    return () => clearInterval(t);
  }, [load]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [entries.length]);

  const handleCopy = async () => {
    await navigator.clipboard.writeText(entries.map((e) => `${formatStamp(e.ts)} ${e.message}`).join('\n'));
  };

  const handleClear = async () => {
    if (!window.confirm('Delete the whole log history?')) return;
    await clearServerLogs();
    await load();
  };

  const btn = {
    background: 'var(--color-bg-secondary)',
    color: 'var(--color-text-secondary)',
    border: '1px solid var(--color-border)',
  };

  return (
    <div className="flex-1 flex flex-col overflow-hidden px-6 py-10">
      <div className="max-w-4xl mx-auto w-full flex flex-col flex-1 overflow-hidden">
        <header className="mb-6 shrink-0">
          <div className="flex items-center justify-between gap-3">
            <h1 className="text-lg font-semibold" style={{ color: 'var(--color-text)' }}>
              Logs
            </h1>
            <div className="flex items-center gap-2">
              <span className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
                {entries.length} entries
              </span>
              <button onClick={handleCopy} className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium cursor-pointer" style={btn}>
                <Copy size={12} /> Copy All
              </button>
              <button onClick={handleClear} className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium cursor-pointer" style={btn}>
                <Trash2 size={12} /> Clear
              </button>
            </div>
          </div>
          <p className="text-sm mt-2 max-w-2xl" style={{ color: 'var(--color-text-secondary)' }}>
            Every action of the workbench, saved on this machine: repos opened, Claude Code messages and answers,
            approvals, terminals, files saved, Ultron actions. The last 7 days are shown; search or pick a longer
            period to go back up to 6 months. Older logs are deleted automatically.
          </p>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <label className="flex items-center gap-1.5 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
              Period
              <select
                aria-label="Period"
                value={days}
                onChange={(e) => setDays(Number(e.target.value))}
                className="rounded-lg px-2 py-1 text-xs"
                style={btn}
              >
                {LOG_PERIODS.map((p) => (
                  <option key={p.days} value={p.days}>
                    {p.label}
                  </option>
                ))}
              </select>
            </label>
            <label
              className="flex min-w-0 flex-1 items-center gap-1.5 rounded-lg px-2 py-1 text-xs"
              style={btn}
            >
              <Search size={12} />
              <input
                aria-label="Search the logs"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search (text, category, repo)…"
                className="min-w-0 flex-1 bg-transparent outline-none"
                style={{ color: 'var(--color-text)' }}
              />
            </label>
          </div>
        </header>

        <div
          className="flex-1 overflow-y-auto rounded-xl p-4 font-mono text-xs leading-relaxed"
          style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
        >
          {error ? (
            <div className="text-center py-12" style={{ color: 'var(--color-error)' }}>
              {error}
            </div>
          ) : entries.length === 0 ? (
            <div className="text-center py-12" style={{ color: 'var(--color-text-tertiary)' }}>
              {query.trim() || days > 7 ? 'No log matches this search or period.' : 'No log entries in the last 7 days. Open a repo or talk to Claude Code and it will appear here.'}
            </div>
          ) : (
            entries.map((entry, i) => (
              <div key={`${entry.ts}-${i}`} className="py-0.5">
                <span style={{ color: 'var(--color-text-tertiary)' }}>{formatStamp(entry.ts)}</span>{' '}
                <span style={{ color: LEVEL_COLORS[entry.level] || 'var(--color-text)' }}>{entry.message}</span>
              </div>
            ))
          )}
          <div ref={bottomRef} />
        </div>
      </div>
    </div>
  );
}
