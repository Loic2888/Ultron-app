import { useEffect, useState } from 'react';
import { GitBranch } from 'lucide-react';

import {
  type AgentLimits,
  type RunningAgent,
  durationLabel,
  fetchRunningAgents,
  saveAgentLimits,
} from '../../lib/agentLimitsApi';

const REFRESH_MS = 3000;

/** Agents tab → Running: sub-agents working now, in every window, and their limits. */
export function RunningAgentsPanel() {
  const [agents, setAgents] = useState<RunningAgent[]>([]);
  const [limits, setLimits] = useState<AgentLimits | null>(null);
  const [draft, setDraft] = useState<string>('');
  const [error, setError] = useState('');

  useEffect(() => {
    let stop = false;
    const load = async () => {
      try {
        const data = await fetchRunningAgents();
        if (stop) return;
        setAgents(data.agents);
        setLimits((cur) => cur ?? data.limits);
        setError('');
      } catch (err) {
        if (!stop) setError(err instanceof Error ? err.message : 'Could not read the running agents.');
      }
    };
    void load();
    const t = setInterval(load, REFRESH_MS);
    return () => {
      stop = true;
      clearInterval(t);
    };
  }, []);

  const total = limits?.total ?? 0;
  const save = async (next: AgentLimits) => {
    try {
      const res = await saveAgentLimits(next);
      setLimits(res.limits);
      setError('');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save the limits.');
    }
  };

  return (
    <div className="flex flex-col gap-4">
      <section
        className="rounded-xl p-4 flex flex-wrap items-center gap-4"
        style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
      >
        <div className="text-sm" style={{ color: 'var(--color-text)' }}>
          <strong>{agents.length}</strong> / {total} sub-agents running (all windows)
        </div>
        {limits && (
          <>
            <label className="text-xs flex items-center gap-2" style={{ color: 'var(--color-text-secondary)' }}>
              Maximum at once
              <input
                type="number"
                min={0}
                max={20}
                value={limits.total}
                onChange={(e) => void save({ ...limits, total: Math.max(0, Math.min(20, Number(e.target.value) || 0)) })}
                className="w-16 rounded px-2 py-1 text-sm"
                style={{ background: 'var(--color-bg)', border: '1px solid var(--color-border)', color: 'var(--color-text)' }}
              />
            </label>
            {Object.entries(limits.per_type).map(([name, n]) => (
              <label key={name} className="text-xs flex items-center gap-2" style={{ color: 'var(--color-text-secondary)' }}>
                {name}
                <input
                  type="number"
                  min={0}
                  max={20}
                  value={n}
                  onChange={(e) =>
                    void save({ ...limits, per_type: { ...limits.per_type, [name]: Math.max(0, Math.min(20, Number(e.target.value) || 0)) } })
                  }
                  className="w-14 rounded px-2 py-1 text-sm"
                  style={{ background: 'var(--color-bg)', border: '1px solid var(--color-border)', color: 'var(--color-text)' }}
                />
              </label>
            ))}
            <span className="flex items-center gap-1">
              <input
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                placeholder="agent name"
                className="w-32 rounded px-2 py-1 text-xs"
                style={{ background: 'var(--color-bg)', border: '1px solid var(--color-border)', color: 'var(--color-text)' }}
              />
              <button
                type="button"
                className="cursor-pointer text-xs px-2 py-1 rounded"
                style={{ border: '1px solid var(--color-border)', color: 'var(--color-text-secondary)' }}
                onClick={() => {
                  const name = draft.trim().toLowerCase();
                  if (!name) return;
                  setDraft('');
                  void save({ ...limits, per_type: { ...limits.per_type, [name]: 1 } });
                }}
              >
                Limit this agent to 1
              </button>
            </span>
          </>
        )}
      </section>

      {error && (
        <div className="text-sm" style={{ color: 'var(--color-error)' }}>
          {error}
        </div>
      )}

      {agents.length === 0 ? (
        <p className="text-sm" style={{ color: 'var(--color-text-tertiary)' }}>
          No sub-agent is working right now. When a Claude Code window starts one, it shows here with its
          worktree and what it is doing. Beyond the limits, a new one is refused and the window waits.
        </p>
      ) : (
        agents.map((a) => (
          <article
            key={a.id || `${a.type}-${a.seconds}`}
            className="rounded-xl p-4 flex flex-col gap-1"
            style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
          >
            <div className="flex items-center gap-2 text-sm" style={{ color: 'var(--color-text)' }}>
              <strong>{a.type}</strong>
              <span style={{ color: 'var(--color-text-tertiary)' }}>
                running for {durationLabel(a.seconds)}
                {a.idle_seconds > 60 ? ` · quiet for ${durationLabel(a.idle_seconds)}` : ''}
              </span>
            </div>
            {a.description && (
              <div className="text-sm" style={{ color: 'var(--color-text-secondary)' }}>
                {a.description}
              </div>
            )}
            <div className="text-xs flex items-center gap-1 break-all" style={{ color: 'var(--color-text-tertiary)' }}>
              {a.worktree && <GitBranch size={12} />}
              {a.cwd || 'unknown folder'}
            </div>
            {a.last_tool && (
              <div className="text-xs font-mono break-all" style={{ color: 'var(--color-text-secondary)' }}>
                {a.last_tool}
              </div>
            )}
          </article>
        ))
      )}
    </div>
  );
}
