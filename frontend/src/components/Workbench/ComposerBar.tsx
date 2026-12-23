import { DictationButton } from './DictationButton';
import { Bot, ChevronDown, Clock, Paperclip, Plus, Settings2, Shield, Slash } from 'lucide-react';
import { type ReactNode, useEffect, useRef, useState } from 'react';

import type { Effort, PermissionMode } from '../../lib/claudeApi';
import { type AgentRun, type ChatModel, agentRuns, elapsedLabel, prettyModel, runningAgents } from './claudeModel';
import { fetchRunningAgents } from '../../lib/agentLimitsApi';
import { activeRuleCount } from './customRules';
import RulesDialog from './RulesDialog';
import { useClaude } from './claudeStore';

export const MODES: { value: PermissionMode; label: string; hint: string }[] = [
  { value: 'auto', label: 'Auto', hint: "Claude's own safety check approves routine actions; anything it is unsure about still asks you." },
  { value: 'default', label: 'Ask first', hint: 'Claude asks before it edits a file or runs a command.' },
  { value: 'acceptEdits', label: 'Accept edits', hint: 'File edits go through; commands still ask.' },
  { value: 'custom', label: 'Custom', hint: 'Like Accept edits, plus the rules you choose (commands, deletions, pull requests…).' },
];

const MODELS: { value: string | null; label: string }[] = [
  { value: null, label: 'Default' },
  { value: 'opus', label: 'Opus' },
  { value: 'sonnet', label: 'Sonnet' },
  { value: 'haiku', label: 'Haiku' },
  { value: 'fable', label: 'Fable' },
  // Pinned versions (ids seen in real sessions / announced for this account).
  { value: 'claude-fable-5-2', label: 'Fable 5.2' },
  { value: 'claude-opus-5-6', label: 'Opus 5.6' },
  { value: 'claude-opus-5-5', label: 'Opus 5.5' },
  { value: 'claude-sonnet-5-6', label: 'Sonnet 5.6' },
  { value: 'claude-sonnet-5-5', label: 'Sonnet 5.5' },
  { value: 'claude-haiku-5-5', label: 'Haiku 5.5' },
  { value: 'claude-opus-4-8', label: 'Opus 4.8' },
];

const EFFORTS: { value: Effort | null; label: string }[] = [
  { value: null, label: 'Default' },
  { value: 'low', label: 'Low' },
  { value: 'medium', label: 'Medium' },
  { value: 'high', label: 'High' },
  { value: 'xhigh', label: 'Extra high' },
  { value: 'max', label: 'Max' },
];

const QUICK_ACTIONS: { command: string; label: string; hint: string }[] = [
  { command: '/clear', label: 'Clear the conversation', hint: 'Start a fresh conversation.' },
  { command: '/compact', label: 'Compact the conversation', hint: 'Summarise it to free context.' },
  { command: '/context', label: 'Show context usage', hint: 'How full the context is.' },
  { command: '/usage', label: 'Show plan usage', hint: 'Your subscription limits.' },
  { command: '/init', label: 'Create a CLAUDE.md', hint: 'Let Claude describe this repo.' },
];

const effortLabel = (e: Effort | null) => EFFORTS.find((x) => x.value === e)?.label ?? '';

/** A button that opens a small panel above it; closes on outside click or Escape. */
function Menu({
  label,
  title,
  children,
  disabled,
  align = 'left',
  active,
}: {
  label: ReactNode;
  title: string;
  children: (close: () => void) => ReactNode;
  disabled?: boolean;
  align?: 'left' | 'right';
  active?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => box.current && !box.current.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false);
    document.addEventListener('mousedown', away);
    document.addEventListener('keydown', esc);
    return () => {
      document.removeEventListener('mousedown', away);
      document.removeEventListener('keydown', esc);
    };
  }, [open]);
  return (
    <div ref={box} className="relative">
      <button
        type="button"
        className="metal-btn inline-flex items-center gap-1.5 text-xs"
        style={{ padding: '0.2rem 0.55rem', ...(active ? { color: 'var(--color-text)' } : {}) }}
        title={title}
        aria-label={title}
        aria-expanded={open}
        disabled={disabled}
        onClick={() => setOpen((o) => !o)}
      >
        {label}
      </button>
      {open && (
        <div
          className="metal-panel absolute bottom-full z-50 mb-1.5 flex max-h-80 min-w-[14rem] flex-col overflow-y-auto rounded-md p-1 text-xs"
          style={align === 'right' ? { right: 0 } : { left: 0 }}
          role="menu"
        >
          {children(() => setOpen(false))}
        </div>
      )}
    </div>
  );
}

function Item({
  children,
  hint,
  selected,
  onClick,
}: {
  children: ReactNode;
  hint?: string;
  selected?: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      role="menuitem"
      className="flex flex-col items-start rounded px-2 py-1.5 text-left hover:bg-white/5"
      style={{ color: selected ? 'var(--color-accent)' : 'var(--color-text)' }}
      onClick={onClick}
    >
      <span>
        {selected ? '● ' : ''}
        {children}
      </span>
      {hint && (
        <span className="text-[11px]" style={{ color: 'var(--color-text-tertiary)' }}>
          {hint}
        </span>
      )}
    </button>
  );
}

const Heading = ({ children }: { children: ReactNode }) => (
  <div className="px-2 pb-0.5 pt-1.5 text-[10px] uppercase tracking-wide" style={{ color: 'var(--color-text-tertiary)' }}>
    {children}
  </div>
);

const AGENT_COLORS = { running: '#22c55e', done: '#6b7280', error: '#ef4444' } as const;

/** Diagram: this window, one node per sub-agent call, and under a working one what it is doing. */
export function AgentDiagram({ runs, busy }: { runs: AgentRun[]; busy: boolean }) {
  const shown = runs.slice(-8);
  const gap = 8;
  let next = 6;
  const nodes = shown.map((r) => {
    const top = next;
    next += (r.status === 'running' ? 60 : 26) + gap;
    return { r, top };
  });
  const h = Math.max(70, next - gap + 6);
  // The window box stays at the top: the list can be taller than the menu.
  const midY = 35;
  return (
    <svg width={300} height={h} className="mx-1 my-1 shrink-0" role="img" aria-label="Sub-agents diagram">
      <rect x={4} y={midY - 18} width={78} height={36} rx={6} fill="#0a0c0e" stroke={busy ? '#22c55e' : '#6b7280'} strokeWidth={1.5} />
      <text x={43} y={midY + 4} textAnchor="middle" fontSize={11} fill="#d4d4d4">
        This window
      </text>
      {shown.length === 0 && (
        <text x={96} y={midY + 4} fontSize={11} fill="#6b7280">
          no sub-agent yet
        </text>
      )}
      {nodes.map(({ r, top }) => {
        const y = top + 13;
        const color = AGENT_COLORS[r.status];
        const action = r.action || 'Starting…';
        return (
          <g key={r.id}>
            <path d={`M82 ${midY} C 110 ${midY}, 100 ${y}, 128 ${y}`} fill="none" stroke={color} strokeWidth={1.5} />
            <rect x={128} y={top} width={168} height={26} rx={5} fill="#0a0c0e" stroke={color} strokeWidth={1.5} />
            <circle cx={138} cy={y} r={3.5} fill={color}>
              {r.status === 'running' && <animate attributeName="opacity" values="1;0.3;1" dur="1.2s" repeatCount="indefinite" />}
            </circle>
            <text x={148} y={y - 1} fontSize={10.5} fill="#e5e5e5">
              {r.type.slice(0, 24)}
            </text>
            <text x={148} y={y + 9} fontSize={8.5} fill="#8a8a8a">
              {(r.description || r.status).slice(0, 30)}
            </text>
            {r.status === 'running' && (
              <>
                <path d={`M212 ${top + 26} V ${top + 35} m -3.5 -4 l 3.5 4 l 3.5 -4`} fill="none" stroke={color} strokeWidth={1.5} />
                <rect x={128} y={top + 36} width={168} height={24} rx={5} fill="#052e16" stroke={color} strokeWidth={1} />
                <text x={136} y={top + 51} fontSize={9.5} fill="#e5e5e5">
                  <title>{action}</title>
                  {action.length > 31 ? `${action.slice(0, 30)}…` : action}
                </text>
              </>
            )}
          </g>
        );
      })}
    </svg>
  );
}

/** Slash commands announced by Claude Code, with a filter. */
function CommandList({ commands, onPick }: { commands: string[]; onPick: (c: string) => void }) {
  const [q, setQ] = useState('');
  const shown = commands.filter((c) => c.toLowerCase().includes(q.trim().toLowerCase()));
  return (
    <>
      <input
        autoFocus
        className="metal-well mb-1 rounded px-2 py-1 text-xs"
        style={{ color: 'var(--color-text)' }}
        placeholder="Filter commands…"
        aria-label="Filter commands"
        value={q}
        onChange={(e) => setQ(e.target.value)}
      />
      {shown.length === 0 && (
        <div className="px-2 py-1.5" style={{ color: 'var(--color-text-tertiary)' }}>
          {commands.length === 0 ? 'Send a first message: Claude Code then lists its commands.' : 'No match.'}
        </div>
      )}
      {shown.map((c) => (
        <Item key={c} onClick={() => onPick(c)}>
          /{c}
        </Item>
      ))}
    </>
  );
}

/**
 * The bar under the message box: quick actions, slash commands, session time,
 * sub-agents, model + effort, permission mode, and the send / stop button.
 */
export default function ComposerBar({
  chatKey,
  model,
  mode,
  modelChoice,
  effort,
  startedAt,
  ready,
  busy,
  locked,
  canSend,
  onInsert,
  onDictate,
  onAttach,
  onQuick,
  onStop,
}: {
  chatKey: string;
  model: ChatModel;
  mode: PermissionMode;
  modelChoice: string | null;
  effort: Effort | null;
  startedAt: number | null;
  ready: boolean;
  busy: boolean;
  /** Something is waiting for an answer: settings cannot change now. */
  locked: boolean;
  canSend: boolean;
  onInsert: (text: string) => void;
  /** The words the microphone button heard (put in the message box, not sent). */
  onDictate: (text: string) => void;
  /** Opens the file picker (pictures, text and code files). */
  onAttach?: () => void;
  onQuick: (command: string) => void;
  onStop: () => void;
}) {
  const changeMode = useClaude((s) => s.changeMode);
  const changeSettings = useClaude((s) => s.changeSettings);
  const rules = useClaude((s) => s.rules);
  const setRules = useClaude((s) => s.setRules);
  const [editing, setEditing] = useState(false);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 15000);
    return () => clearInterval(t);
  }, []);

  const frozen = busy || locked;
  // Hooks know every sub-agent of this conversation, even ones started in the background.
  const [hookAgents, setHookAgents] = useState(0);
  const sessionId = model.claudeSessionId;
  useEffect(() => {
    if (!sessionId) {
      setHookAgents(0);
      return;
    }
    let alive = true;
    const load = () =>
      fetchRunningAgents()
        .then((r) => alive && setHookAgents(r.agents.filter((a) => a.session === sessionId).length))
        .catch(() => undefined);
    void load();
    const t = setInterval(() => void load(), 3000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [sessionId]);
  const agents = Math.max(runningAgents(model), hookAgents);
  const modeInfo = MODES.find((m) => m.value === mode);
  const modelLabel = prettyModel(model.model) || MODELS.find((m) => m.value === modelChoice)?.label || 'Model';
  const ruleCount = activeRuleCount(rules);

  const pickMode = (value: PermissionMode, close: () => void) => {
    close();
    void changeMode(chatKey, value);
  };

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {onAttach && (
        <button type="button" className="metal-btn" title="Attach a picture, a text or a code file" aria-label="Attach a file" disabled={!ready} onClick={onAttach}>
          <Paperclip size={14} />
        </button>
      )}
      <DictationButton onText={onDictate} disabled={!ready} />
      <Menu label={<Plus size={14} />} title="Quick actions" disabled={!ready}>
        {(close) =>
          QUICK_ACTIONS.map((a) => (
            <Item
              key={a.command}
              hint={`${a.command} · ${a.hint}`}
              onClick={() => {
                close();
                onQuick(a.command);
              }}
            >
              {a.label}
            </Item>
          ))
        }
      </Menu>

      <Menu label={<Slash size={14} />} title="Slash commands" disabled={!ready}>
        {(close) => (
          <CommandList
            commands={model.commands}
            onPick={(c) => {
              close();
              onInsert(`/${c} `);
            }}
          />
        )}
      </Menu>

      {startedAt !== null && (
        <span
          className="inline-flex items-center gap-1 px-1.5 text-xs"
          style={{ color: 'var(--color-text-tertiary)' }}
          title="Time since this window started"
        >
          <Clock size={12} />
          {elapsedLabel(startedAt, now)}
        </span>
      )}

      <Menu
        title="Sub-agents"
        label={
          <>
            <span
              className="inline-block h-1.5 w-1.5 rounded-full"
              style={{ background: agents > 0 ? '#22c55e' : '#6b7280' }}
              aria-hidden
            />
            <Bot size={12} />
            {agents > 0 ? `${agents} agent${agents > 1 ? 's' : ''}` : 'agents'}
          </>
        }
      >
        {(close) => (
          <>
            <Heading>{agents > 0 ? `${agents} working now` : 'Sub-agents'}</Heading>
            <AgentDiagram runs={agentRuns(model)} busy={model.busy} />
            {model.agentTypes.length > 0 && <Heading>Ask Claude to use an agent</Heading>}
            {model.agentTypes.map((a) => (
              <Item
                key={a}
                onClick={() => {
                  close();
                  onInsert(`Use the ${a} agent to `);
                }}
              >
                {a}
              </Item>
            ))}
          </>
        )}
      </Menu>

      <Menu
        title="Model and effort"
        disabled={!ready || frozen}
        label={
          <>
            {modelLabel}
            {effort && <span style={{ color: 'var(--color-text-tertiary)' }}>{effortLabel(effort)}</span>}
            <ChevronDown size={11} />
          </>
        }
      >
        {(close) => (
          <>
            <Heading>Model</Heading>
            {MODELS.map((m) => (
              <Item
                key={m.label}
                selected={modelChoice === m.value}
                onClick={() => {
                  close();
                  void changeSettings(chatKey, m.value, effort);
                }}
              >
                {m.label}
              </Item>
            ))}
            <Heading>Effort</Heading>
            {EFFORTS.map((e) => (
              <Item
                key={e.label}
                selected={effort === e.value}
                onClick={() => {
                  close();
                  void changeSettings(chatKey, modelChoice, e.value);
                }}
              >
                {e.label}
              </Item>
            ))}
          </>
        )}
      </Menu>

      <div className="ml-auto flex items-center gap-1.5">
        <Menu
          align="right"
          title="Permission mode"
          disabled={frozen}
          active={mode === 'custom'}
          label={
            <>
              <Shield size={12} />
              {modeInfo?.label ?? mode}
              {mode === 'custom' && ruleCount > 0 && (
                <span className="rounded-full px-1 text-[10px]" style={{ background: 'var(--color-accent)', color: 'var(--color-bg)' }}>
                  {ruleCount}
                </span>
              )}
              <ChevronDown size={11} />
            </>
          }
        >
          {(close) => (
            <>
              {MODES.map((m) => (
                <Item key={m.value} selected={mode === m.value} hint={m.hint} onClick={() => pickMode(m.value, close)}>
                  {m.label}
                </Item>
              ))}
              <div className="my-1 border-t" style={{ borderColor: 'var(--color-border)' }} />
              <Item
                hint={ruleCount > 0 ? `${ruleCount} rule${ruleCount > 1 ? 's' : ''} on` : 'No rule yet: everything still asks'}
                onClick={() => {
                  close();
                  setEditing(true);
                }}
              >
                <Settings2 size={11} className="mr-1 inline" />
                Edit Custom rules…
              </Item>
            </>
          )}
        </Menu>

        {busy ? (
          <button type="button" className="metal-btn" onClick={onStop} title="Stop Claude" aria-label="Stop">
            ■
          </button>
        ) : (
          <button type="submit" className="metal-btn" disabled={!canSend} title="Send (Enter)" aria-label="Send">
            ↑
          </button>
        )}
      </div>

      {editing && (
        <RulesDialog
          rules={rules}
          onClose={() => setEditing(false)}
          onSave={(r) => {
            void setRules(r);
            setEditing(false);
          }}
        />
      )}
    </div>
  );
}
