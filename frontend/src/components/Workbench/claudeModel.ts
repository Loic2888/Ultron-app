/**
 * Turns the event stream of one Claude Code chat into what the screen shows:
 * messages, tool calls with their results, pending approvals and a "busy"
 * flag. Pure functions (no React, no network): `reduceEvent` returns a new
 * model and never mutates its input.
 */
import type { PendingApproval, ServerEvent } from '../../lib/claudeApi';

export type Block =
  | { kind: 'text'; text: string }
  | { kind: 'thinking'; text: string }
  | {
      kind: 'tool';
      id: string;
      name: string;
      input: unknown;
      /** Raw JSON still arriving while the model writes the tool call. */
      partial?: string;
      result?: { text: string; isError: boolean };
    };

export type Item =
  | { kind: 'user'; id: string; text: string; images?: string[]; files?: { name: string; size: number }[] }
  | { kind: 'assistant'; id: string; blocks: Block[]; streaming: boolean }
  | { kind: 'notice'; id: string; level: 'info' | 'error'; text: string };

export interface ChatModel {
  items: Item[];
  approvals: PendingApproval[];
  busy: boolean;
  /** Sub-agents and background commands still running after the turn ended (reported by `claude`). */
  bgTasks: number;
  claudeSessionId: string | null;
  model: string | null;
  /** Slash commands and sub-agent types announced by Claude Code at start. */
  commands: string[];
  agentTypes: string[];
  /** What `claude` last reported about each sub-agent, by the id of the call that started it. */
  agentTasks: Record<string, { running: boolean; failed: boolean; action: string }>;
  /** Next prompt predicted by Claude Code after a turn (shown greyed in the composer). */
  suggestion: string;
  /** Last event number applied: where to resume the stream after a drop. */
  lastSeq: number;
  /** Messages already built from partial events (their final copy is skipped). */
  streamed: Record<string, true>;
  /** Message currently being streamed, and block index -> position in it. */
  current: string | null;
  slots: Record<number, number>;
}

export const emptyChat = (): ChatModel => ({
  items: [],
  approvals: [],
  busy: false,
  bgTasks: 0,
  claudeSessionId: null,
  model: null,
  commands: [],
  agentTypes: [],
  agentTasks: {},
  suggestion: '',
  lastSeq: -1,
  streamed: {},
  current: null,
  slots: {},
});

type Json = Record<string, unknown>;
const isObj = (v: unknown): v is Json => typeof v === 'object' && v !== null && !Array.isArray(v);
const str = (v: unknown): string => (typeof v === 'string' ? v : '');

/** Text of a tool result, which Claude sends as a string or a list of blocks. */
export function resultText(content: unknown): string {
  if (typeof content === 'string') return content;
  if (Array.isArray(content)) {
    return content
      .map((b) => (isObj(b) && b.type === 'text' ? str(b.text) : isObj(b) && b.type === 'image' ? '[image]' : ''))
      .filter(Boolean)
      .join('\n');
  }
  return '';
}

const parseJson = (raw: string): unknown => {
  try {
    return raw.trim() ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
};

function updateAssistant(m: ChatModel, id: string, fn: (blocks: Block[]) => Block[], streaming?: boolean): ChatModel {
  const items = m.items.map((it) =>
    it.kind === 'assistant' && it.id === id
      ? { ...it, blocks: fn(it.blocks), streaming: streaming ?? it.streaming }
      : it,
  );
  return { ...m, items };
}

function patchBlock(blocks: Block[], pos: number, fn: (b: Block) => Block): Block[] {
  if (pos < 0 || pos >= blocks.length) return blocks;
  return blocks.map((b, i) => (i === pos ? fn(b) : b));
}

function onStream(m: ChatModel, ev: Json): ChatModel {
  const type = str(ev.type);
  if (type === 'message_start' && isObj(ev.message)) {
    const id = str(ev.message.id) || `m${m.items.length}`;
    return {
      ...m,
      items: [...m.items, { kind: 'assistant', id, blocks: [], streaming: true }],
      streamed: { ...m.streamed, [id]: true },
      current: id,
      slots: {},
    };
  }
  const cur = m.current;
  if (!cur) return m;
  const index = typeof ev.index === 'number' ? ev.index : -1;
  if (type === 'content_block_start' && isObj(ev.content_block)) {
    const cb = ev.content_block;
    const kind = str(cb.type);
    let block: Block;
    if (kind === 'tool_use' || kind === 'server_tool_use') {
      block = { kind: 'tool', id: str(cb.id), name: str(cb.name), input: {}, partial: '' };
    } else if (kind === 'thinking') {
      block = { kind: 'thinking', text: str(cb.thinking) };
    } else {
      block = { kind: 'text', text: str(cb.text) };
    }
    const item = m.items.find((i) => i.kind === 'assistant' && i.id === cur);
    const pos = item && item.kind === 'assistant' ? item.blocks.length : 0;
    const next = updateAssistant(m, cur, (bs) => [...bs, block]);
    return { ...next, slots: { ...m.slots, [index]: pos } };
  }
  if (type === 'content_block_delta' && isObj(ev.delta)) {
    const d = ev.delta;
    const pos = m.slots[index];
    if (pos === undefined) return m;
    const kind = str(d.type);
    return updateAssistant(m, cur, (bs) =>
      patchBlock(bs, pos, (b) => {
        if (kind === 'text_delta' && b.kind === 'text') return { ...b, text: b.text + str(d.text) };
        if (kind === 'thinking_delta' && b.kind === 'thinking') return { ...b, text: b.text + str(d.thinking) };
        if (kind === 'input_json_delta' && b.kind === 'tool') return { ...b, partial: (b.partial ?? '') + str(d.partial_json) };
        return b;
      }),
    );
  }
  if (type === 'content_block_stop') {
    const pos = m.slots[index];
    if (pos === undefined) return m;
    return updateAssistant(m, cur, (bs) =>
      patchBlock(bs, pos, (b) =>
        b.kind === 'tool' && b.partial !== undefined ? { ...b, input: parseJson(b.partial), partial: undefined } : b,
      ),
    );
  }
  if (type === 'message_stop') {
    return { ...updateAssistant(m, cur, (bs) => bs, false), current: null, slots: {} };
  }
  return m;
}

function blocksFromContent(content: unknown): Block[] {
  if (typeof content === 'string') return content ? [{ kind: 'text', text: content }] : [];
  if (!Array.isArray(content)) return [];
  const out: Block[] = [];
  for (const b of content) {
    if (!isObj(b)) continue;
    if (b.type === 'text') out.push({ kind: 'text', text: str(b.text) });
    else if (b.type === 'thinking') out.push({ kind: 'thinking', text: str(b.thinking) });
    else if (b.type === 'tool_use' || b.type === 'server_tool_use') {
      out.push({ kind: 'tool', id: str(b.id), name: str(b.name), input: b.input ?? {} });
    }
  }
  return out;
}

function attachResults(m: ChatModel, content: unknown[]): ChatModel {
  let items = m.items;
  for (const b of content) {
    if (!isObj(b) || b.type !== 'tool_result') continue;
    const id = str(b.tool_use_id);
    const result = { text: resultText(b.content), isError: b.is_error === true };
    items = items.map((it) =>
      it.kind === 'assistant' && it.blocks.some((x) => x.kind === 'tool' && x.id === id)
        ? { ...it, blocks: it.blocks.map((x) => (x.kind === 'tool' && x.id === id ? { ...x, result } : x)) }
        : it,
    );
  }
  return items === m.items ? m : { ...m, items };
}

let noticeCounter = 0;
const notice = (level: 'info' | 'error', text: string): Item => ({
  kind: 'notice',
  id: `n${++noticeCounter}`,
  level,
  text,
});

/** Data URLs of the pictures attached to a message (empty when none). */
function imageUrls(raw: unknown): string[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  const urls = raw.flatMap((i) => (isObj(i) && str(i.data) ? [`data:${str(i.media_type)};base64,${str(i.data)}`] : []));
  return urls.length ? urls : undefined;
}

/** Names and sizes of the text files attached to a message (empty when none). */
function fileNames(raw: unknown): { name: string; size: number }[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  const files = raw.flatMap((f) =>
    isObj(f) && str(f.name) ? [{ name: str(f.name), size: typeof f.size === 'number' ? f.size : 0 }] : [],
  );
  return files.length ? files : undefined;
}

/** `task_started` / `task_progress` / `task_notification`: live state of one sub-agent. */
function onTask(m: ChatModel, event: ServerEvent): ChatModel {
  const id = str(event.tool_use_id);
  const sub = str(event.subtype);
  if (!id) return m;
  const prev = m.agentTasks[id] ?? { running: true, failed: false, action: '' };
  const next =
    sub === 'task_notification'
      ? { running: false, failed: str(event.status) !== 'completed', action: '' }
      : // In `task_started` the description is the mission; only progress says what is being done.
        { running: true, failed: false, action: sub === 'task_progress' ? str(event.description) : prev.action };
  return { ...m, agentTasks: { ...m.agentTasks, [id]: next } };
}

/** The process is gone: none of its sub-agents is working any more. */
function stopAgents(tasks: ChatModel['agentTasks']): ChatModel['agentTasks'] {
  return Object.fromEntries(
    Object.entries(tasks).map(([id, t]) => [id, t.running ? { running: false, failed: true, action: '' } : t]),
  );
}

/** Applies one server event. Unknown events are ignored (but advance `lastSeq`). */
export function reduceEvent(model: ChatModel, event: ServerEvent): ChatModel {
  let m: ChatModel = { ...model, lastSeq: Math.max(model.lastSeq, event.seq) };
  const type = event.type;

  if (type === 'jarvis') {
    switch (str(event.kind)) {
      case 'user_message':
        return {
          ...m,
          busy: true,
          suggestion: '',
          items: [...m.items, { kind: 'user', id: `u${event.seq}`, text: str(event.text), images: imageUrls(event.images), files: fileNames(event.files) }],
        };
      case 'approval': {
        const approval: PendingApproval = {
          request_id: str(event.request_id),
          tool_name: str(event.tool_name),
          display_name: str(event.display_name),
          description: str(event.description),
          input: isObj(event.input) ? event.input : null,
          reason: typeof event.reason === 'string' && event.reason ? event.reason : null,
        };
        if (m.approvals.some((a) => a.request_id === approval.request_id)) return m;
        return { ...m, approvals: [...m.approvals, approval] };
      }
      case 'approval_resolved':
        return { ...m, approvals: m.approvals.filter((a) => a.request_id !== str(event.request_id)) };
      case 'process_exit': {
        const code = typeof event.code === 'number' ? event.code : null;
        const during = event.during_turn === true;
        m = { ...m, agentTasks: stopAgents(m.agentTasks) };
        const next = { ...m, busy: false, bgTasks: 0, approvals: [] };
        if (!during && (code === 0 || code === null)) return next;
        const detail = str(event.stderr).trim();
        return {
          ...next,
          items: [
            ...m.items,
            notice('error', `Claude stopped${code !== null ? ` (code ${code})` : ''}.${detail ? ` ${detail}` : ''}`),
          ],
        };
      }
      case 'idle_stopped': {
        m = { ...m, agentTasks: stopAgents(m.agentTasks) };
        // Stopped for inactivity. Only worth a line when work was cut short;
        // otherwise the next message quietly resumes the conversation.
        const cut = Array.isArray(event.interrupted) ? event.interrupted.map((x) => str(x)).filter(Boolean) : [];
        if (cut.length === 0) return { ...m, bgTasks: 0 };
        return {
          ...m,
          bgTasks: 0,
          items: [
            ...m.items,
            notice('error', `Stopped after a long silence; unfinished background work was interrupted: ${cut.join('; ')}. Send a message to resume the conversation.`),
          ],
        };
      }
      case 'browser_gone':
        return { ...m, items: [...m.items, notice('error', 'The browser this chat shared is gone, so it works without it now.')] };
      case 'browser_limit':
        return {
          ...m,
          items: [
            ...m.items,
            notice('error', `Stopped on the shared page: ${str(event.detail) || 'a limit was reached'}. Send a message to go on.`),
          ],
        };
      case 'closed':
        return { ...m, agentTasks: stopAgents(m.agentTasks), busy: false, bgTasks: 0, approvals: [], items: [...m.items, notice('info', 'This chat was closed.')] };
      default:
        return m;
    }
  }

  if (type === 'prompt_suggestion') {
    return { ...m, suggestion: str(event.suggestion).trim() };
  }

  if (type === 'system') {
    if (event.subtype === 'task_started' || event.subtype === 'task_progress' || event.subtype === 'task_notification') {
      return onTask(m, event);
    }
    if (event.subtype === 'background_tasks_changed') {
      // `ambient` tasks (watchers, transcript-less tasks) are not activity: `claude` asks hosts to leave them out.
      const live = Array.isArray(event.tasks)
        ? event.tasks.filter((t) => !!t && typeof t === 'object' && (t as { ambient?: unknown }).ambient !== true)
        : [];
      return { ...m, bgTasks: live.length };
    }
    if (event.subtype === 'init') {
      const names = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : []);
      return {
        ...m,
        claudeSessionId: str(event.session_id) || m.claudeSessionId,
        model: str(event.model) || m.model,
        commands: names(event.slash_commands).length ? names(event.slash_commands) : m.commands,
        agentTypes: names(event.agents).length ? names(event.agents) : m.agentTypes,
      };
    }
    return m;
  }

  // Messages written by sub-agents are not shown (only the main conversation).
  if (event.parent_tool_use_id) return m;

  if (type === 'stream_event' && isObj(event.event)) return onStream(m, event.event);

  if (type === 'assistant' && isObj(event.message)) {
    const id = str(event.message.id) || `a${event.seq}`;
    if (m.streamed[id]) return m;
    const blocks = blocksFromContent(event.message.content);
    if (blocks.length === 0) return m;
    return { ...m, items: [...m.items, { kind: 'assistant', id: `${id}#${event.seq}`, blocks, streaming: false }] };
  }

  if (type === 'user' && isObj(event.message)) {
    const content = event.message.content;
    if (Array.isArray(content)) {
      m = attachResults(m, content);
      if (event.replayed === true) {
        const text = content
          .map((b) => (isObj(b) && b.type === 'text' ? str(b.text) : ''))
          .filter(Boolean)
          .join('\n');
        if (text) return { ...m, items: [...m.items, { kind: 'user', id: `u${event.seq}`, text }] };
      }
      return m;
    }
    if (typeof content === 'string' && content.trim() && event.replayed === true) {
      return { ...m, items: [...m.items, { kind: 'user', id: `u${event.seq}`, text: content }] };
    }
    return m;
  }

  if (type === 'result') {
    const failed = event.is_error === true || (typeof event.subtype === 'string' && event.subtype !== 'success');
    const next = { ...m, busy: false, current: null, slots: {} };
    if (!failed) return next;
    // An interruption (the Stop button) ends with this subtype and no text.
    if (event.subtype === 'error_during_execution' && !str(event.result)) {
      return { ...next, items: [...m.items, notice('info', 'Stopped.')] };
    }
    const why = str(event.result) || str(event.subtype) || 'The request failed.';
    return { ...next, items: [...m.items, notice('error', why)] };
  }

  return m;
}

export const reduceEvents = (model: ChatModel, events: ServerEvent[]): ChatModel =>
  events.reduce(reduceEvent, model);

/** One short line describing a tool call (the command, the file, the pattern…). */
export function toolSummary(name: string, input: unknown): string {
  if (!isObj(input)) return '';
  const pick = (...keys: string[]) => {
    for (const k of keys) if (typeof input[k] === 'string' && input[k]) return input[k] as string;
    return '';
  };
  switch (name) {
    case 'Bash':
      return pick('command');
    case 'Read':
    case 'Write':
    case 'Edit':
    case 'MultiEdit':
    case 'NotebookEdit':
      return pick('file_path', 'notebook_path');
    case 'Glob':
    case 'Grep':
      return pick('pattern');
    case 'WebFetch':
      return pick('url');
    case 'WebSearch':
      return pick('query');
    case 'mcp__jarvis__mail_send': {
      const to = Array.isArray(input.to) ? input.to.join(', ') : pick('to');
      return `To: ${to} | ${pick('subject')} | ${pick('body').slice(0, 400)}`;
    }
    case 'mcp__jarvis__github_comment':
      return `${pick('repo')} #${String(input.number ?? '')}: ${pick('body').slice(0, 400)}`;
    case 'mcp__jarvis__calendar_create_event': {
      const guests = Array.isArray(input.attendees) && input.attendees.length ? ` | invites ${input.attendees.join(', ')}` : '';
      return `${pick('title')} | ${pick('start')} -> ${pick('end')}${guests}`;
    }
    case 'mcp__jarvis__clone_repo':
      return `${pick('url')} -> ${pick('path')}/${pick('name')}`.replace(/\/$/, '');
    case 'mcp__jarvis__git_push':
      return `${pick('branch')} (${pick('path').split('/').pop() ?? ''})`;
    case 'mcp__jarvis__github_create_pr':
      return pick('title');
    default:
      return pick('description', 'command', 'file_path', 'path', 'query', 'prompt');
  }
}

const JARVIS_PREFIX = 'mcp__jarvis__';

/** What the owner is asked to allow, for the two Ultron tools that need an approval. */
const JARVIS_ASKS: Record<string, string> = {
  create_repo: 'create a new repository',
  clone_repo: 'clone this repository',
  delete_path: 'move to the trash',
  github_comment: 'post this comment on GitHub',
  git_push: 'push this branch to GitHub',
  github_create_pr: 'open this pull request',
  mail_send: 'send this mail',
  calendar_create_event: 'add this event to your calendar',
};

/** `mcp__jarvis__open_repo` -> `open_repo`; other names unchanged. */
export const shortToolName = (name: string): string =>
  name.startsWith(JARVIS_PREFIX) ? name.slice(JARVIS_PREFIX.length) : name;

/** The sentence of an approval card for an Ultron tool, or null for other tools. */
export const jarvisAsk = (name: string): string | null =>
  name.startsWith(JARVIS_PREFIX) ? (JARVIS_ASKS[shortToolName(name)] ?? shortToolName(name)) : null;


/** The chat is doing something: answering, or a sub-agent / background command still runs. */
export const isWorking = (m: ChatModel): boolean => m.busy || m.bgTasks > 0;

/** Sub-agents working right now: `Task`/`Agent` tool calls that have no result yet. */
export function runningAgents(m: ChatModel): number {
  let n = 0;
  for (const it of m.items) {
    if (it.kind !== 'assistant') continue;
    for (const b of it.blocks) {
      if (b.kind === 'tool' && (b.name === 'Task' || b.name === 'Agent') && !b.result) n += 1;
    }
  }
  return m.busy ? n : 0;
}

export interface AgentRun {
  id: string;
  type: string;
  description: string;
  status: 'running' | 'done' | 'error';
  /** What it is doing right now; empty when not running or not reported yet. */
  action: string;
}

/** Every sub-agent call of the conversation, oldest first (for the agents diagram). */
export function agentRuns(m: ChatModel): AgentRun[] {
  const runs: AgentRun[] = [];
  for (const it of m.items) {
    if (it.kind !== 'assistant') continue;
    for (const b of it.blocks) {
      if (b.kind !== 'tool' || (b.name !== 'Task' && b.name !== 'Agent')) continue;
      const input = isObj(b.input) ? b.input : {};
      // A background agent has its tool result at once: `claude`'s task events are what tell.
      const task = m.agentTasks[b.id];
      const fromResult = !b.result ? (m.busy ? 'running' : 'done') : b.result.isError ? 'error' : 'done';
      runs.push({
        id: b.id,
        type: str(input.subagent_type) || 'general-purpose',
        description: str(input.description) || str(input.prompt).slice(0, 80),
        status: !task ? fromResult : task.running ? 'running' : task.failed ? 'error' : 'done',
        action: task?.running ? task.action : '',
      });
    }
  }
  return runs;
}

/** `claude-opus-5-5` -> `Opus 5.5`; anything else is shown as it is. */
export function prettyModel(id: string | null | undefined): string {
  if (!id) return '';
  const m = /^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?(?:\[.*\])?$/.exec(id);
  if (!m) return id;
  const name = m[1][0].toUpperCase() + m[1].slice(1);
  return m[3] ? `${name} ${m[2]}.${m[3]}` : `${name} ${m[2]}`;
}

/** Time since `startedAt` (ms): `45s`, `59m`, `1h 05m`. */
export function elapsedLabel(startedAt: number, now: number): string {
  const secs = Math.max(0, Math.floor((now - startedAt) / 1000));
  if (secs < 60) return `${secs}s`;
  const mins = Math.floor(secs / 60);
  if (mins < 60) return `${mins}m`;
  return `${Math.floor(mins / 60)}h ${String(mins % 60).padStart(2, '0')}m`;
}

// ---- the questions Claude asks (AskUserQuestion), answered by clicking ----

export const ASK_TOOL = 'AskUserQuestion';

export interface AskOption {
  label: string;
  description: string;
}

export interface AskQuestion {
  question: string;
  header: string;
  multiSelect: boolean;
  options: AskOption[];
}

/** What the owner chose for one question: listed options, and/or their own words ("Other"). */
export interface AskChoice {
  picked: string[];
  otherOn: boolean;
  other: string;
}

export const emptyChoice = (): AskChoice => ({ picked: [], otherOn: false, other: '' });

/**
 * The questions of an AskUserQuestion request, or null when the request is not
 * one or is malformed (the generic approval card is shown then: nothing is lost).
 */
export function parseQuestions(name: string | null | undefined, input: unknown): AskQuestion[] | null {
  if (name !== ASK_TOOL || !isObj(input) || !Array.isArray(input.questions)) return null;
  if (input.questions.length === 0 || input.questions.length > 8) return null;
  const out: AskQuestion[] = [];
  for (const raw of input.questions) {
    if (!isObj(raw) || typeof raw.question !== 'string' || !raw.question.trim()) return null;
    if (!Array.isArray(raw.options) || raw.options.length > 12) return null;
    const options: AskOption[] = [];
    for (const o of raw.options) {
      if (!isObj(o) || typeof o.label !== 'string' || !o.label.trim()) return null;
      options.push({ label: o.label, description: typeof o.description === 'string' ? o.description : '' });
    }
    out.push({
      question: raw.question,
      header: typeof raw.header === 'string' ? raw.header.slice(0, 40) : '',
      multiSelect: raw.multiSelect === true,
      options,
    });
  }
  // The answers are keyed by the question text: two equal texts would be one answer.
  if (new Set(out.map((q) => q.question)).size !== out.length) return null;
  return out;
}

/** The answer text of one question ('' when nothing is chosen yet): options in their order, then the owner's words. */
export function answerOf(q: AskQuestion, c: AskChoice): string {
  const own = c.otherOn ? c.other.trim() : '';
  if (!q.multiSelect) return own || (c.otherOn ? '' : (q.options.find((o) => c.picked.includes(o.label))?.label ?? ''));
  const labels = q.options.filter((o) => c.picked.includes(o.label)).map((o) => o.label);
  return [...labels, ...(own ? [own] : [])].join(', ');
}

export const allAnswered = (qs: AskQuestion[], choices: AskChoice[]): boolean =>
  qs.every((q, i) => answerOf(q, choices[i] ?? emptyChoice()) !== '');

/** `{question text: answer}`, as the server and `claude` expect it. */
export function buildAnswers(qs: AskQuestion[], choices: AskChoice[]): Record<string, string> {
  return Object.fromEntries(qs.map((q, i) => [q.question, answerOf(q, choices[i] ?? emptyChoice())]));
}

const RECOMMENDED = /\s*\(recommended\)\s*$/i;

/**
 * Claude marks the option it recommends by ending its label with "(Recommended)"
 * (that is what the tool asks it to do). The card shows that as a badge; the answer
 * sent back stays the full label, exactly as Claude wrote it.
 */
export function splitRecommended(label: string): { text: string; recommended: boolean } {
  const text = label.replace(RECOMMENDED, '');
  return text !== label && text.trim() !== '' ? { text, recommended: true } : { text: label, recommended: false };
}
