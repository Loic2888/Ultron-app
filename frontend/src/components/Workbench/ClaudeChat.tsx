import { memo, useEffect, useLayoutEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Check, Cloud, FileText, Layers, Loader2, Send, Square, TerminalSquare, X } from 'lucide-react';

import type { ChatKind, FileAttachment, ImageAttachment, PendingApproval } from '../../lib/claudeApi';
import { MAX_ATTACHMENTS, classify, textOrNull } from '../../lib/attachments';
import { useArtifactDrive } from '../../lib/artifactLinks';
import { artifactFromResult, isArtifactTool, latestDriveLink } from './artifactModel';
import AskQuestionCard from './AskQuestionCard';
import { chatMarkdownComponents } from './ChatLink';
import { DictationButton } from './DictationButton';
import { appendDictation } from './dictation';
import { jarvisAsk, parseQuestions, shortToolName, toolSummary, type Block, type Item } from './claudeModel';
import { useClaude } from './claudeStore';
import { useWorkspace } from './workspaceStore';
import { rememberFor, withRemembered } from './customRules';
import ComposerBar from './ComposerBar';
import FileChanges from './FileChanges';

const pretty = (v: unknown): string => {
  try {
    return JSON.stringify(v, null, 2);
  } catch {
    return String(v);
  }
};

/** One Claude Code conversation, for the repo it was opened in. */
export default function ClaudeChat({
  chatKey,
  cwd,
  kind = 'code',
}: {
  chatKey: string;
  cwd: string;
  kind?: ChatKind;
}) {
  const jarvis = kind === 'jarvis';
  const chat = useClaude((s) => s.chats[chatKey]);
  const open = useClaude((s) => s.open);
  const send = useClaude((s) => s.send);
  const decide = useClaude((s) => s.decide);
  const interrupt = useClaude((s) => s.interrupt);
  const reconnect = useClaude((s) => s.reconnect);

  const [draft, setDraft] = useState('');
  const scroller = useRef<HTMLDivElement | null>(null);
  const input = useRef<HTMLTextAreaElement | null>(null);
  const [images, setImages] = useState<ImageAttachment[]>([]);
  const [files, setFiles] = useState<FileAttachment[]>([]);
  const [attachError, setAttachError] = useState('');
  const [dragging, setDragging] = useState(false);
  const picker = useRef<HTMLInputElement | null>(null);
  const stick = useRef(true);

  useEffect(() => {
    void open(chatKey, cwd, kind);
  }, [open, chatKey, cwd, kind]);

  const model = chat?.model;
  const lastItem = model?.items[model.items.length - 1];
  // Keep the newest text in view, unless the user scrolled up to read.
  useLayoutEffect(() => {
    const el = scroller.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [model?.items.length, lastItem, model?.approvals.length]);

  if (!chat || !model) {
    return <Banner text="Starting Claude Code…" />;
  }
  if (chat.status === 'error') {
    return <Banner text={chat.error} error action={{ label: 'Try again', run: () => void open(chatKey, cwd, kind) }} />;
  }

  const ready = chat.status === 'ready';
  const busy = model.busy;
  // Greyed prediction of the next prompt: Tab fills it in (the user still presses Enter).
  const suggestion = !jarvis && ready && !busy && model.approvals.length === 0 ? model.suggestion : '';
  const canSend = ready && !busy && !chat.sending && (draft.trim().length > 0 || images.length > 0 || files.length > 0);

  const submit = async () => {
    const text = draft.trim();
    if (!canSend) return;
    const pics = images;
    const docs = files;
    stick.current = true;
    setDraft('');
    setImages([]);
    setFiles([]);
    setAttachError('');
    try {
      await send(chatKey, text, pics, docs);
    } catch {
      setDraft(text); // give the text, pictures and files back so nothing is lost
      setImages(pics);
      setFiles(docs);
    }
  };

  /** Adds pictures and text files (picker, drop, paste); what is refused is explained. */
  const attach = async (list: File[]) => {
    const problems: string[] = [];
    let room = MAX_ATTACHMENTS - images.length - files.length;
    for (const f of list) {
      if (room <= 0) {
        problems.push(`Only ${MAX_ATTACHMENTS} attachments per message.`);
        break;
      }
      const verdict = classify(f);
      if (verdict.kind === 'refused') {
        problems.push(verdict.reason);
        continue;
      }
      if (verdict.kind === 'image') {
        const url = await new Promise<string>((resolve) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result));
          reader.onerror = () => resolve('');
          reader.readAsDataURL(f);
        });
        if (!url) {
          problems.push(`${f.name}: could not be read`);
          continue;
        }
        setImages((cur) => [...cur, { media_type: f.type, data: url.slice(url.indexOf(',') + 1) }]);
      } else {
        const text = textOrNull(await f.text().catch(() => ''));
        if (text === null || text === '') {
          problems.push(`${f.name}: ${text === '' ? 'is empty' : 'is not a text file'}`);
          continue;
        }
        setFiles((cur) => [...cur, { name: f.name, text }]);
      }
      room -= 1;
    }
    setAttachError(problems.join(' '));
  };

  /** Ctrl+V of a screenshot / image: attach it instead of pasting nothing. */
  const onPaste = (e: React.ClipboardEvent) => {
    const pasted = Array.from(e.clipboardData.files);
    if (!pasted.length) return;
    e.preventDefault();
    void attach(pasted);
  };

  // Words from the microphone: into the box, which gets the focus (nothing is sent).
  const dictated = (text: string) => {
    setDraft((d) => appendDictation(d, text));
    input.current?.focus();
  };

  const insert = (text: string) => {
    setDraft((d) => (d && !d.endsWith(' ') && !d.endsWith('\n') ? `${d} ${text}` : d + text));
    input.current?.focus();
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div
        className="flex shrink-0 items-center gap-2 px-3 py-1 text-xs"
        // right padding keeps the controls clear of the floating Ultron orb and gauges
        style={{ background: '#0a0c0e', borderBottom: '1px solid #000', color: 'var(--color-text-tertiary)', paddingRight: jarvis ? 12 : 116 }}
      >
        <span
          className="inline-block h-2 w-2 rounded-full"
          style={{ background: !ready ? '#6b7280' : busy ? 'var(--color-warning, #f59e0b)' : '#22c55e' }}
          aria-hidden
        />
        <span>{!ready ? 'Connecting…' : busy ? (model.approvals.length > 0 ? 'Waiting for your answer ↓' : 'Working…') : 'Ready'}</span>
        {model.model && <span className="truncate opacity-70">{model.model}</span>}
      </div>

      <div
        ref={scroller}
        className="min-h-0 flex-1 overflow-y-auto px-4 py-3"
        onScroll={(e) => {
          const el = e.currentTarget;
          stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
        }}
      >
        {model.items.length === 0 && (
          <p className="mt-10 text-center text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
            {jarvis ? (
              <>
                Tell Ultron what to do: open a project, start a Claude Code chat in it, send it
                instructions, check on its progress. Ultron asks you before it creates or deletes anything.
              </>
            ) : (
              <>
                Ask Claude anything about this repository. It works in <code>{cwd}</code>.
              </>
            )}
          </p>
        )}
        <div className="mx-auto flex max-w-3xl flex-col gap-3">
          {model.items.map((item) => (
            <ItemView key={item.id} item={item} />
          ))}
          {busy && model.approvals.length === 0 && (
            <div className="flex items-center gap-2 text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
              <Loader2 size={13} className="animate-spin" /> Claude is working…
            </div>
          )}
        </div>
      </div>

      {model.approvals.map((a) => {
        const questions = parseQuestions(a.tool_name, a.input);
        if (questions) {
          return (
            <AskQuestionCard
              key={a.request_id}
              questions={questions}
              onSubmit={(answers) => decide(chatKey, a.request_id, true, answers)}
              onSkip={() => decide(chatKey, a.request_id, false, undefined, 'The user chose not to answer this question.')}
            />
          );
        }
        return (
        <ApprovalCard
          key={a.request_id}
          approval={a}
          onAnswer={(allow) => decide(chatKey, a.request_id, allow)}
          onAlways={
            !jarvis && chat?.mode === 'custom' && rememberFor(a.tool_name, a.input)
              ? async () => {
                  const add = rememberFor(a.tool_name, a.input);
                  if (add) {
                    const st = useClaude.getState();
                    await st.setRules(withRemembered(st.rules, add));
                  }
                  return decide(chatKey, a.request_id, true);
                }
              : undefined
          }
        />
        );
      })}

      {chat.error && (
        <div role="alert" className="shrink-0 px-4 py-1.5 text-xs" style={{ color: 'var(--color-error)', background: '#0a0c0e' }}>
          {chat.error}
          {chat.status === 'offline' && (
            <button type="button" className="metal-btn ml-2 text-xs" onClick={() => void reconnect(chatKey)}>
              Reconnect
            </button>
          )}
        </div>
      )}

      <form
        className="flex shrink-0 flex-col gap-1.5 p-2"
        style={{
          background: '#0a0c0e',
          borderTop: '1px solid #000',
          ...(dragging ? { outline: '2px dashed var(--color-accent)', outlineOffset: -4 } : {}),
        }}
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
        onDragOver={(e) => {
          if (!ready || !e.dataTransfer.types.includes('Files')) return;
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          setDragging(false);
          if (!ready || e.dataTransfer.files.length === 0) return;
          e.preventDefault();
          void attach(Array.from(e.dataTransfer.files));
        }}
      >
        {(files.length > 0 || attachError) && (
          <div className="flex flex-wrap items-center gap-2 text-[11px]">
            {files.map((f, i) => (
              <span
                key={`${f.name}-${i}`}
                className="metal-well inline-flex items-center gap-1 rounded-md px-2 py-1"
                style={{ color: 'var(--color-text-secondary)' }}
                title={`${f.text.length} characters`}
              >
                <FileText size={11} /> {f.name}
                <button
                  type="button"
                  className="cursor-pointer"
                  aria-label={`Remove ${f.name}`}
                  onClick={() => setFiles((cur) => cur.filter((_, j) => j !== i))}
                >
                  <X size={10} />
                </button>
              </span>
            ))}
            {attachError && (
              <span role="alert" style={{ color: 'var(--color-error)' }}>
                {attachError}
              </span>
            )}
          </div>
        )}
        {images.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {images.map((img, i) => (
              <div key={i} className="relative">
                <img
                  src={`data:${img.media_type};base64,${img.data}`}
                  alt={`Attachment ${i + 1}`}
                  className="h-16 rounded-md"
                  style={{ border: '1px solid #000' }}
                />
                <button
                  type="button"
                  className="metal-btn absolute -right-1 -top-1 !p-0.5"
                  aria-label="Remove image"
                  onClick={() => setImages((cur) => cur.filter((_, j) => j !== i))}
                >
                  <X size={10} />
                </button>
              </div>
            ))}
          </div>
        )}
        <input
          ref={picker}
          type="file"
          multiple
          hidden
          data-testid="attach-input"
          accept="image/png,image/jpeg,image/gif,image/webp,text/*,.md,.json,.yml,.yaml,.toml,.ts,.tsx,.js,.jsx,.py,.rs,.go,.java,.sh,.sql,.csv,.log,.diff,.patch,.xml,.html,.css"
          onChange={(e) => {
            void attach(Array.from(e.target.files ?? []));
            e.target.value = '';
          }}
        />
        <textarea
          ref={input}
          className="metal-well w-full resize-none rounded-md px-3 py-2 text-sm"
          style={{ color: 'var(--color-text)', minHeight: 40, maxHeight: 200 }}
          rows={Math.min(8, Math.max(1, draft.split('\n').length))}
          placeholder={suggestion ? `${suggestion}   (Tab to use)` : ready ? `${jarvis ? 'Ask Ultron' : 'Message Claude Code'}…  (Enter to send, Shift+Enter for a new line)` : 'Connecting…'}
          aria-label={jarvis ? 'Message to Ultron' : 'Message to Claude Code'}
          value={draft}
          disabled={!ready}
          onChange={(e) => setDraft(e.target.value)}
          onPaste={onPaste}
          onKeyDown={(e) => {
            if (e.key === 'Tab' && !e.shiftKey && suggestion && draft === '') {
              e.preventDefault();
              setDraft(suggestion);
              return;
            }
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              void submit();
            }
          }}
        />
        {jarvis ? (
          <div className="flex items-center justify-end gap-1.5">
            <DictationButton onText={dictated} disabled={!ready} />
            {busy ? (
              <button type="button" className="metal-btn" onClick={() => void interrupt(chatKey)} title="Stop Claude" aria-label="Stop">
                <Square size={14} /> Stop
              </button>
            ) : (
              <button type="submit" className="metal-btn" disabled={!canSend} title="Send (Enter)" aria-label="Send">
                <Send size={14} /> Send
              </button>
            )}
          </div>
        ) : (
          <ComposerBar
            chatKey={chatKey}
            model={model}
            mode={chat.mode}
            modelChoice={chat.modelChoice}
            effort={chat.effort}
            startedAt={chat.startedAt}
            ready={ready}
            busy={busy}
            locked={model.approvals.length > 0}
            canSend={canSend}
            onInsert={insert}
            onDictate={dictated}
            onAttach={() => picker.current?.click()}
            onQuick={(command) => void send(chatKey, command)}
            onStop={() => void interrupt(chatKey)}
          />
        )}
      </form>
    </div>
  );
}

const ItemView = memo(function ItemView({ item }: { item: Item }) {
  if (item.kind === 'user') {
    return (
      <div className="flex justify-end">
        <div
          className="max-w-[85%] whitespace-pre-wrap rounded-lg px-3 py-2 text-sm"
          style={{
            background: 'linear-gradient(180deg, #2a2d33, #1a1c20)',
            border: '1px solid #000',
            boxShadow: 'inset 0 1px 0 rgba(255,255,255,0.08)',
            color: 'var(--color-text)',
          }}
        >
          {item.images?.map((src, i) => (
            <img key={i} src={src} alt="Attached" className="mb-2 max-h-60 rounded-md" />
          ))}
          {item.files?.map((f, i) => (
            <div key={i} className="mb-2 inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs" style={{ background: '#0a0c0e', color: 'var(--color-text-secondary)' }}>
              <FileText size={12} /> {f.name}
            </div>
          ))}
          {item.text}
        </div>
      </div>
    );
  }
  if (item.kind === 'notice') {
    return (
      <div
        role={item.level === 'error' ? 'alert' : 'status'}
        className="rounded-md px-3 py-2 text-xs"
        style={{
          color: item.level === 'error' ? 'var(--color-error)' : 'var(--color-text-tertiary)',
          border: `1px solid ${item.level === 'error' ? 'var(--color-error)' : '#000'}`,
          background: '#0a0c0e',
        }}
      >
        {item.text}
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-2">
      {item.blocks.map((b, i) => (
        <BlockView key={i} block={b} />
      ))}
    </div>
  );
});

function BlockView({ block }: { block: Block }) {
  if (block.kind === 'text') {
    if (!block.text) return null;
    return (
      <div className="chat-md text-sm leading-relaxed" style={{ color: 'var(--color-text)' }}>
        <ReactMarkdown remarkPlugins={[remarkGfm]} components={chatMarkdownComponents}>
          {block.text}
        </ReactMarkdown>
      </div>
    );
  }
  if (block.kind === 'thinking') {
    if (!block.text.trim()) return null;
    return (
      <details className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
        <summary className="cursor-pointer select-none">Thinking</summary>
        <div className="mt-1 whitespace-pre-wrap">{block.text}</div>
      </details>
    );
  }
  return <ToolBlockView block={block} />;
}

function ToolBlockView({ block }: { block: Extract<Block, { kind: 'tool' }> }) {
  const summary = toolSummary(block.name, block.input);
  const running = !block.result;
  // A page or a table made by the window: a button opens it in a tab.
  const artifact =
    isArtifactTool(block.name) && block.result && !block.result.isError ? artifactFromResult(block.result.text) : null;
  // The Drive link of that artifact, once a window has published it.
  const drive = latestDriveLink(useArtifactDrive(artifact?.id ?? null));
  const [copied, setCopied] = useState(false);
  // The diff (Monaco) is only built once the card is opened.
  const [opened, setOpened] = useState(false);
  return (
    <details
      className="metal-well rounded-md text-xs"
      style={{ borderColor: block.result?.isError ? 'var(--color-error)' : undefined }}
      onToggle={(e) => setOpened((e.currentTarget as HTMLDetailsElement).open)}
    >
      <summary className="flex cursor-pointer select-none items-center gap-2 px-2.5 py-1.5">
        <TerminalSquare size={13} style={{ color: 'var(--color-accent)' }} />
        <span className="font-semibold" style={{ color: 'var(--color-text)' }}>
          {shortToolName(block.name)}
        </span>
        <span className="min-w-0 flex-1 truncate font-mono" style={{ color: 'var(--color-text-tertiary)' }} title={summary}>
          {summary}
        </span>
        {artifact && (
          <button
            type="button"
            className="metal-btn shrink-0 flex items-center gap-1"
            style={{ padding: '0.1rem 0.45rem' }}
            title={`Open "${artifact.title}" in a tab`}
            onClick={(e) => {
              // The card is a <details>: do not fold it when the button is pressed.
              e.preventDefault();
              e.stopPropagation();
              const repo = useWorkspace.getState().activeRepo;
              if (repo) useWorkspace.getState().openArtifact(repo, artifact.id, artifact.title);
            }}
          >
            <Layers size={12} /> Open
          </button>
        )}
        {artifact && drive && (
          <>
            <button
              type="button"
              className="metal-btn shrink-0 flex items-center gap-1"
              style={{ padding: '0.1rem 0.45rem' }}
              title={drive.public ? 'Copy the Drive link: anyone with it can read the file' : 'Copy the Drive link: only you can open it'}
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                navigator.clipboard
                  .writeText(drive.url)
                  .then(() => {
                    setCopied(true);
                    setTimeout(() => setCopied(false), 1500);
                  })
                  .catch(() => undefined);
              }}
            >
              <Cloud size={12} /> {copied ? 'Copied' : 'Copy link'}
            </button>
            <a
              className="metal-btn shrink-0"
              style={{ padding: '0.1rem 0.45rem' }}
              href={drive.url}
              target="_blank"
              rel="noopener noreferrer"
              title="Open the file on Google Drive"
              onClick={(e) => e.stopPropagation()}
            >
              Drive
            </a>
          </>
        )}
        {running ? (
          <Loader2 size={12} className="animate-spin" aria-label="Running" />
        ) : block.result?.isError ? (
          <X size={13} style={{ color: 'var(--color-error)' }} aria-label="Failed" />
        ) : (
          <Check size={13} style={{ color: 'var(--color-accent)' }} aria-label="Done" />
        )}
      </summary>
      <div className="flex flex-col gap-2 px-2.5 pb-2">
        {opened && !running && <FileChanges name={block.name} input={block.input} />}
        <pre className="overflow-x-auto whitespace-pre-wrap font-mono text-[11px]" style={{ color: 'var(--color-text-secondary)' }}>
          {pretty(block.input)}
        </pre>
        {block.result && (
          <pre
            className="max-h-64 overflow-auto whitespace-pre-wrap border-t pt-2 font-mono text-[11px]"
            style={{ borderColor: '#000', color: block.result.isError ? 'var(--color-error)' : 'var(--color-text-secondary)' }}
          >
            {block.result.text.length > 6000 ? `${block.result.text.slice(0, 6000)}\n… (cut)` : block.result.text || '(no output)'}
          </pre>
        )}
      </div>
    </details>
  );
}

function ApprovalCard({
  approval,
  onAnswer,
  onAlways,
}: {
  approval: PendingApproval;
  onAnswer: (allow: boolean) => Promise<boolean>;
  onAlways?: () => Promise<boolean>;
}) {
  const name = shortToolName(approval.display_name || approval.tool_name || 'a tool');
  const ask = jarvisAsk(approval.tool_name ?? '');
  const summary = toolSummary(approval.tool_name ?? '', approval.input);
  const [busy, setBusy] = useState(false);
  const answer = (allow: boolean) => {
    if (busy) return;
    setBusy(true);
    // If the answer did not reach the server, let the user try again.
    void onAnswer(allow).then((sent) => {
      if (!sent) setBusy(false);
    });
  };
  const always = () => {
    if (busy || !onAlways) return;
    setBusy(true);
    void onAlways().then((sent) => {
      if (!sent) setBusy(false);
    });
  };
  return (
    <div
      role="alertdialog"
      aria-label={ask ? `Ultron asks to ${ask}` : `Claude asks to use ${name}`}
      className="metal-panel mx-3 mb-2 shrink-0 rounded-md p-3 text-xs"
      style={{ border: '1px solid var(--color-accent)', boxShadow: '0 0 14px -4px var(--color-accent-glow)' }}
    >
      <div className="mb-1 font-semibold" style={{ color: 'var(--color-text)' }}>
        {ask ? (
          <>
            Ultron asks your permission to <span style={{ color: 'var(--color-accent)' }}>{ask}</span>
          </>
        ) : (
          <>
            Claude wants to use <span style={{ color: 'var(--color-accent)' }}>{name}</span>
          </>
        )}
      </div>
      {approval.description && approval.description !== summary && (
        <div className="mb-1" style={{ color: 'var(--color-text-secondary)' }}>
          {approval.description}
        </div>
      )}
      {approval.reason && (
        <pre
          className="mb-2 max-h-48 overflow-auto whitespace-pre-wrap rounded px-2 py-1 text-[11px]"
          style={{ background: '#0b0d10', color: 'var(--color-text)', border: '1px solid var(--color-accent)' }}
          aria-label="Why this is asked"
        >
          {approval.reason}
        </pre>
      )}
      {summary && (
        <pre
          className="mb-2 max-h-40 overflow-auto whitespace-pre-wrap rounded px-2 py-1 font-mono text-[11px]"
          style={{ background: '#050607', color: 'var(--color-text)' }}
        >
          {summary}
        </pre>
      )}
      <div className="mb-2 max-h-[360px] overflow-y-auto">
        <FileChanges name={approval.tool_name ?? ''} input={approval.input} current />
      </div>
      <div className="flex gap-2">
        <button type="button" className="metal-btn" disabled={busy} onClick={() => answer(true)}>
          <Check size={13} /> Accept
        </button>
        <button type="button" className="metal-btn" disabled={busy} onClick={() => answer(false)}>
          <X size={13} /> Refuse
        </button>
        {onAlways && (
          <button
            type="button"
            className="metal-btn ml-auto"
            disabled={busy}
            onClick={always}
            title="Accept, and add this to your Custom rules so Claude never asks again"
          >
            <Check size={13} /> Always accept
          </button>
        )}
      </div>
    </div>
  );
}

function Banner({
  text,
  error,
  action,
}: {
  text: string;
  error?: boolean;
  action?: { label: string; run: () => void };
}) {
  return (
    <div
      className="flex h-full flex-col items-center justify-center gap-2 px-6 text-center text-xs"
      style={{ color: error ? 'var(--color-error)' : 'var(--color-text-tertiary)' }}
      role={error ? 'alert' : 'status'}
    >
      <span>{text}</span>
      {action && (
        <button type="button" className="metal-btn text-xs" onClick={action.run}>
          {action.label}
        </button>
      )}
    </div>
  );
}
