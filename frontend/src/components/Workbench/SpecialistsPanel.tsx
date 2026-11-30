import { Bot, Pencil, Play, Plus, ShieldCheck, Trash2 } from 'lucide-react';
import { useCallback, useEffect, useState, type CSSProperties } from 'react';
import { useNavigate } from 'react-router';

import {
  createSpecialist,
  deleteSpecialist,
  fetchSpecialists,
  updateSpecialist,
  type Specialist,
  type SpecialistsData,
} from '../../lib/specialistsApi';
import { agentPrompt, agentSlug, emptySpecialist, specialistProblem } from '../../lib/specialistsModel';
import { useClaude } from './claudeStore';
import { basename } from './workspaceModel';
import { useWorkspace } from './workspaceStore';

const card: CSSProperties = { background: 'var(--color-surface)', border: '1px solid var(--color-border)', borderRadius: 12 };
const muted: CSSProperties = { color: 'var(--color-text-tertiary)' };
const btn: CSSProperties = {
  background: 'var(--color-bg-secondary)',
  color: 'var(--color-text-secondary)',
  border: '1px solid var(--color-border)',
};
const field: CSSProperties = { ...btn, color: 'var(--color-text)' };

/** Small experts that Claude Code windows and Ultron can call (Claude Code subagents). */
export function SpecialistsPanel() {
  const navigate = useNavigate();
  const [data, setData] = useState<SpecialistsData | null>(null);
  const [error, setError] = useState('');
  const [editing, setEditing] = useState<{ agent: Specialist; isNew: boolean } | null>(null);
  const [running, setRunning] = useState<string | null>(null);
  const [task, setTask] = useState('');
  const [busy, setBusy] = useState(false);
  const activeRepo = useWorkspace((s) => s.activeRepo);

  const load = useCallback(async () => {
    try {
      setData(await fetchSpecialists());
      setError('');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Cannot read the specialists.');
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError('');
    try {
      await fn();
      await load();
      return true;
    } catch (e) {
      setError(e instanceof Error ? e.message : 'The action failed.');
      return false;
    } finally {
      setBusy(false);
    }
  };

  const save = async () => {
    if (!editing) return;
    const problem = specialistProblem(editing.agent);
    if (problem) {
      setError(problem);
      return;
    }
    const ok = await act(() => (editing.isNew ? createSpecialist(editing.agent) : updateSpecialist(editing.agent)));
    if (ok) setEditing(null);
  };

  const remove = (a: Specialist) => {
    if (!window.confirm(`Delete the agent "${a.name}"? Its file moves to ~/.jarvis-trash, so it can be recovered.`)) return;
    void act(() => deleteSpecialist(a.name));
  };

  // Opens a Claude Code window in the active repo and asks it to use the agent.
  const run = async (a: Specialist) => {
    const repo = useWorkspace.getState().activeRepo;
    if (!repo || !task.trim()) return;
    setBusy(true);
    setError('');
    try {
      const ws = useWorkspace.getState();
      ws.selectRepo(repo);
      ws.addClaudeTab(repo);
      const tabs = useWorkspace.getState().sessions[repo].tabs;
      const tab = tabs[tabs.length - 1];
      if (!tab || tab.kind !== 'claude' || !tab.chat) throw new Error('The chat could not be created.');
      await useClaude.getState().open(tab.chat, repo);
      const chat = useClaude.getState().chats[tab.chat];
      if (chat?.status !== 'ready') throw new Error(chat?.error || 'The chat did not start.');
      await useClaude.getState().send(tab.chat, agentPrompt(a.name, task));
      setRunning(null);
      setTask('');
      navigate('/workspace');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not start the agent.');
    } finally {
      setBusy(false);
    }
  };

  const toggleTool = (tool: string) =>
    setEditing((cur) =>
      cur
        ? { ...cur, agent: { ...cur.agent, tools: cur.agent.tools.includes(tool) ? cur.agent.tools.filter((t) => t !== tool) : [...cur.agent.tools, tool] } }
        : cur,
    );

  const set = (patch: Partial<Specialist>) => setEditing((cur) => (cur ? { ...cur, agent: { ...cur.agent, ...patch } } : cur));

  if (!data) {
    return (
      <p className="text-sm" style={error ? { color: 'var(--color-error)' } : muted}>
        {error || 'Reading the specialists…'}
      </p>
    );
  }

  const usedNames = new Set(data.agents.map((a) => a.name));

  return (
    <div className="flex flex-col gap-4">
      <p className="max-w-3xl text-sm" style={{ color: 'var(--color-text-secondary)' }}>
        Small experts that Claude Code windows and Ultron can call, for example a security agent. Each one is a Claude Code
        sub-agent saved in <code>{data.dir}</code>, so every Claude Code window sees it, and it asks for your approval as
        usual. Ultron calls one by opening a window in the right project and asking it to use the agent.
      </p>

      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium" style={btn} onClick={() => setEditing({ agent: emptySpecialist(), isNew: true })}>
          <Plus size={13} /> New specialist
        </button>
        {data.templates.map((t) => (
          <button
            key={t.id}
            type="button"
            disabled={usedNames.has(t.name)}
            title={usedNames.has(t.name) ? 'Already created' : t.description}
            className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium disabled:cursor-not-allowed disabled:opacity-40"
            style={btn}
            onClick={() => setEditing({ agent: { name: t.name, description: t.description, tools: t.tools, model: t.model, prompt: t.prompt }, isNew: true })}
          >
            <ShieldCheck size={13} /> From template: {t.name}
          </button>
        ))}
      </div>

      {error && (
        <div role="alert" className="rounded-lg px-3 py-2 text-xs" style={{ ...btn, color: 'var(--color-error)' }}>
          {error}
        </div>
      )}

      {editing && (
        <form
          className="flex flex-col gap-3 p-4"
          style={card}
          onSubmit={(e) => {
            e.preventDefault();
            void save();
          }}
        >
          <h3 className="text-sm font-semibold" style={{ color: 'var(--color-text)' }}>
            {editing.isNew ? 'New specialist' : `Edit ${editing.agent.name}`}
          </h3>
          <label className="text-xs" style={muted}>
            Name
            <input aria-label="Agent name" value={editing.agent.name} disabled={!editing.isNew} onChange={(e) => set({ name: agentSlug(e.target.value) })} placeholder="security (or Jason Bourne → jason-bourne)" spellCheck={false} className="mt-1 w-full rounded-lg px-2 py-1.5 text-xs disabled:opacity-60" style={field} />
          </label>
          <label className="text-xs" style={muted}>
            What is it for? (one sentence: Claude Code reads it to know when to call the agent)
            <input aria-label="Agent description" value={editing.agent.description} onChange={(e) => set({ description: e.target.value })} className="mt-1 w-full rounded-lg px-2 py-1.5 text-xs" style={field} />
          </label>
          <div className="text-xs" style={muted}>
            What it may use {editing.agent.tools.length === 0 && <strong>(nothing ticked = every tool)</strong>}
            <div className="mt-1 flex flex-wrap gap-2">
              {data.tools.map((tool) => (
                <label key={tool} className="inline-flex cursor-pointer items-center gap-1 rounded-lg px-2 py-1" style={btn}>
                  <input type="checkbox" checked={editing.agent.tools.includes(tool)} onChange={() => toggleTool(tool)} />
                  {tool}
                </label>
              ))}
            </div>
          </div>
          <label className="text-xs" style={muted}>
            Model
            <select aria-label="Agent model" value={editing.agent.model} onChange={(e) => set({ model: e.target.value })} className="ml-2 rounded-lg px-2 py-1 text-xs" style={field}>
              {data.models.map((m) => (
                <option key={m} value={m}>
                  {m === 'inherit' ? 'same as the window' : m}
                </option>
              ))}
            </select>
          </label>
          <label className="text-xs" style={muted}>
            Instructions
            <textarea aria-label="Agent instructions" value={editing.agent.prompt} onChange={(e) => set({ prompt: e.target.value })} rows={10} spellCheck={false} className="mt-1 w-full rounded-lg px-2 py-1.5 font-mono text-xs" style={field} />
          </label>
          <div className="flex justify-end gap-2">
            <button type="button" className="cursor-pointer rounded-lg px-3 py-1.5 text-xs" style={btn} onClick={() => { setEditing(null); setError(''); }}>
              Cancel
            </button>
            <button type="submit" disabled={busy} className="cursor-pointer rounded-lg px-3 py-1.5 text-xs font-medium disabled:opacity-40" style={btn}>
              {busy ? 'Saving…' : 'Save'}
            </button>
          </div>
        </form>
      )}

      {data.agents.length === 0 && !editing ? (
        <p className="text-sm" style={muted}>No specialist yet. Start from the cybersecurity template, or create your own.</p>
      ) : (
        <ul className="flex flex-col gap-3">
          {data.agents.map((a) => (
            <li key={a.name} className="p-4" style={card}>
              <div className="flex items-start gap-2">
                <Bot size={16} className="mt-0.5 shrink-0" style={{ color: 'var(--color-accent)' }} />
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-semibold" style={{ color: 'var(--color-text)' }}>{a.name}</div>
                  <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>{a.description}</div>
                  <div className="mt-2 flex flex-wrap gap-1.5 text-[10px]" style={muted}>
                    {a.tools.map((t) => (
                      <span key={t} className="rounded px-1.5 py-0.5" style={btn}>{t}</span>
                    ))}
                    <span className="rounded px-1.5 py-0.5" style={btn}>model: {a.model === 'inherit' ? 'same as the window' : a.model}</span>
                  </div>
                </div>
                <div className="flex shrink-0 gap-1.5">
                  <button type="button" className="inline-flex cursor-pointer items-center gap-1 rounded-lg px-2.5 py-1 text-xs" style={btn} onClick={() => { setRunning(running === a.name ? null : a.name); setTask(''); }}>
                    <Play size={12} /> Use
                  </button>
                  <button type="button" aria-label={`Edit ${a.name}`} className="cursor-pointer rounded-lg px-2 py-1" style={btn} onClick={() => setEditing({ agent: a, isNew: false })}>
                    <Pencil size={12} />
                  </button>
                  <button type="button" aria-label={`Delete ${a.name}`} className="cursor-pointer rounded-lg px-2 py-1" style={btn} onClick={() => remove(a)}>
                    <Trash2 size={12} />
                  </button>
                </div>
              </div>
              {running === a.name && (
                <form
                  className="mt-3 flex flex-col gap-2"
                  onSubmit={(e) => {
                    e.preventDefault();
                    void run(a);
                  }}
                >
                  <label className="text-xs" style={muted}>
                    {activeRepo ? `What should it do in ${basename(activeRepo)}?` : 'Open a repository first.'}
                    <textarea aria-label="Task for the agent" value={task} onChange={(e) => setTask(e.target.value)} rows={3} disabled={!activeRepo} placeholder="Audit this project and fix the security problems on a new branch." className="mt-1 w-full rounded-lg px-2 py-1.5 text-xs" style={field} />
                  </label>
                  <div className="flex items-center gap-2">
                    <span className="text-[10px]" style={muted}>A new Claude Code window opens and asks the agent. You still approve each action there.</span>
                    <button type="submit" disabled={!activeRepo || !task.trim() || busy} className="ml-auto cursor-pointer rounded-lg px-3 py-1.5 text-xs font-medium disabled:cursor-not-allowed disabled:opacity-40" style={btn}>
                      {busy ? 'Starting…' : 'Start'}
                    </button>
                  </div>
                </form>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
