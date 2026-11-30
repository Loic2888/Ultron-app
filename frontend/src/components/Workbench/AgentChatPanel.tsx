import { useEffect, useMemo, useState } from 'react';
import { Check, Hourglass, TriangleAlert, Wrench } from 'lucide-react';

import { groupThreads, type AgentThread } from '../../lib/agentChat';
import { TASK_PERIODS, fetchAgentChat, formatStamp, repoName, type AgentChatItem } from '../../lib/journalApi';

const WINDOW = 'Claude Code';

function Bubble({ m, agent }: { m: AgentChatItem; agent: string }) {
  const fromWindow = m.from === WINDOW;
  return (
    <div className={`flex flex-col ${fromWindow ? 'items-start' : 'items-end'}`}>
      <div className="text-xs mb-0.5" style={{ color: 'var(--color-text-tertiary)' }}>
        {fromWindow ? `${WINDOW} → ${agent}` : `${agent} → ${WINDOW}`} · {formatStamp(m.ts)}
      </div>
      <div
        className="rounded-xl px-3 py-2 text-sm whitespace-pre-wrap break-words max-w-[85%]"
        style={{
          background: fromWindow ? 'var(--color-bg-secondary)' : 'var(--color-surface)',
          border: `1px solid ${m.ok ? 'var(--color-border)' : 'var(--color-error)'}`,
          color: 'var(--color-text)',
        }}
      >
        {m.text || '(empty)'}
      </div>
    </div>
  );
}

function Thread({ t }: { t: AgentThread }) {
  return (
    <article
      className="rounded-xl p-4 flex flex-col gap-2"
      style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
    >
      <div className="flex items-center gap-2 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
        {!t.done ? (
          <Hourglass size={12} />
        ) : t.ok ? (
          <Check size={12} color="#22c55e" />
        ) : (
          <TriangleAlert size={12} color="var(--color-warning)" />
        )}
        <strong className="text-sm" style={{ color: 'var(--color-text)' }}>
          {t.agent}
        </strong>
        <span title={t.repo}>{repoName(t.repo)}</span>
        <span>{formatStamp(t.startedAt)}</span>
        {!t.done && <span>· working…</span>}
      </div>
      {t.messages.map((m, i) =>
        m.kind === 'action' ? (
          <div
            key={`${m.ts}-${i}`}
            className="flex items-center gap-1.5 text-xs font-mono self-center max-w-full"
            style={{ color: 'var(--color-text-tertiary)' }}
          >
            <Wrench size={11} className="shrink-0" />
            <span className="truncate" title={m.text}>
              {m.text}
            </span>
          </div>
        ) : (
          <Bubble key={`${m.ts}-${i}`} m={m} agent={t.agent} />
        ),
      )}
    </article>
  );
}

/** Everything a Claude Code window and its sub-agents said to each other (not the talk with Ultron). */
export function AgentChatPanel() {
  const [items, setItems] = useState<AgentChatItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [days, setDays] = useState(7);
  const [repo, setRepo] = useState('');

  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const got = await fetchAgentChat({ days });
        if (alive) {
          setItems(got);
          setError(null);
        }
      } catch (e) {
        if (alive) setError(e instanceof Error ? e.message : String(e));
      }
    };
    void load();
    const t = setInterval(() => void load(), 5000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [days]);

  const repos = useMemo(() => [...new Set(items.map((i) => i.repo))], [items]);
  const threads = useMemo(() => groupThreads(items.filter((i) => !repo || i.repo === repo)), [items, repo]);

  const chip = (active: boolean) => ({
    background: active ? 'var(--color-accent)' : 'var(--color-bg-secondary)',
    color: active ? 'var(--color-bg)' : 'var(--color-text-secondary)',
    border: '1px solid var(--color-border)',
  });

  return (
    <div>
      <div className="mb-4 flex flex-wrap items-center gap-2 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
        <label className="flex items-center gap-1.5">
          Period
          <select
            aria-label="Period"
            value={days}
            onChange={(e) => setDays(Number(e.target.value))}
            className="rounded-lg px-2 py-1 text-xs"
            style={{
              background: 'var(--color-bg-secondary)',
              color: 'var(--color-text-secondary)',
              border: '1px solid var(--color-border)',
            }}
          >
            {TASK_PERIODS.map((p) => (
              <option key={p.days} value={p.days}>
                {p.label}
              </option>
            ))}
          </select>
        </label>
        <button className="px-3 py-1 rounded-full cursor-pointer" style={chip(!repo)} onClick={() => setRepo('')}>
          All repos
        </button>
        {repos.map((r) => (
          <button
            key={r}
            title={r}
            className="px-3 py-1 rounded-full cursor-pointer"
            style={chip(repo === r)}
            onClick={() => setRepo(r)}
          >
            {repoName(r)}
          </button>
        ))}
      </div>

      {error ? (
        <div className="text-center py-12" style={{ color: 'var(--color-error)' }}>
          {error}
        </div>
      ) : threads.length === 0 ? (
        <div className="text-center py-12 text-sm" style={{ color: 'var(--color-text-tertiary)' }}>
          No exchange yet. When a Claude Code window briefs an agent, the brief, the agent's tool and skill calls and its
          report appear here. Your talk with Ultron is not shown.
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          {threads.map((t) => (
            <Thread key={t.key} t={t} />
          ))}
        </div>
      )}
    </div>
  );
}
