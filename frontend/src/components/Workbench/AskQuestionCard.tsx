import { useId, useState } from 'react';
import { MessageCircleQuestion } from 'lucide-react';

import {
  allAnswered,
  buildAnswers,
  emptyChoice,
  splitRecommended,
  type AskChoice,
  type AskQuestion,
} from './claudeModel';

/**
 * The questions Claude asks with AskUserQuestion, answered by clicking: one block per
 * question, a choice among its options (one, or several), or the owner's own words.
 * Sending the answers accepts the call with them; "Skip" refuses it.
 */
export default function AskQuestionCard({
  questions,
  onSubmit,
  onSkip,
}: {
  questions: AskQuestion[];
  onSubmit: (answers: Record<string, string>) => Promise<boolean>;
  onSkip: () => Promise<boolean>;
}) {
  const [choices, setChoices] = useState<AskChoice[]>(() => questions.map(() => emptyChoice()));
  const [busy, setBusy] = useState(false);
  const uid = useId(); // radio groups are named per card: two open cards must not share one

  const change = (i: number, next: (c: AskChoice) => AskChoice) =>
    setChoices((cur) => cur.map((c, j) => (j === i ? next(c) : c)));

  const finish = (job: () => Promise<boolean>) => {
    if (busy) return;
    setBusy(true);
    // If the answer did not reach the server, let the owner try again.
    void job().then((sent) => {
      if (!sent) setBusy(false);
    });
  };

  const ready = allAnswered(questions, choices);

  return (
    <div
      role="alertdialog"
      aria-label="Claude asks you a question"
      className="metal-panel mx-3 mb-2 shrink-0 rounded-md p-3 text-xs"
      style={{ border: '1px solid var(--color-accent)', boxShadow: '0 0 14px -4px var(--color-accent-glow)' }}
    >
      <div className="mb-2 flex items-center gap-1.5 font-semibold" style={{ color: 'var(--color-text)' }}>
        <MessageCircleQuestion size={14} style={{ color: 'var(--color-accent)' }} />
        Claude asks you {questions.length > 1 ? `${questions.length} questions` : 'a question'}
      </div>
      <div className="mb-2 flex max-h-[360px] flex-col gap-3 overflow-y-auto pr-1">
        {questions.map((q, i) => {
          const c = choices[i];
          const group = `${uid}-ask-${i}`;
          const Input = q.multiSelect ? 'checkbox' : 'radio';
          return (
            <fieldset key={q.question} className="flex flex-col gap-1" disabled={busy}>
              <legend className="mb-1" style={{ color: 'var(--color-text)' }}>
                {q.header && (
                  <span
                    className="mr-1.5 rounded px-1.5 py-0.5 text-[10px] uppercase"
                    style={{ background: '#0b0d10', border: '1px solid var(--color-accent)', color: 'var(--color-accent)' }}
                  >
                    {q.header}
                  </span>
                )}
                <span className="font-semibold">{q.question}</span>
                {q.multiSelect && <span style={{ color: 'var(--color-text-tertiary)' }}> (several possible)</span>}
              </legend>
              {q.options.map((o) => {
                const shown = splitRecommended(o.label);
                return (
                <label key={o.label} className="flex cursor-pointer items-start gap-2 rounded px-1 py-0.5 hover:bg-white/5">
                  <input
                    type={Input}
                    name={group}
                    className="mt-0.5"
                    checked={c.picked.includes(o.label)}
                    onChange={(e) =>
                      change(i, (cur) => {
                        if (q.multiSelect) {
                          return {
                            ...cur,
                            picked: e.target.checked ? [...cur.picked, o.label] : cur.picked.filter((x) => x !== o.label),
                          };
                        }
                        return { ...cur, picked: [o.label], otherOn: false };
                      })
                    }
                  />
                  <span style={{ color: 'var(--color-text)' }}>
                    {shown.text}
                    {shown.recommended && (
                      <span
                        className="ml-1.5 rounded px-1.5 py-0.5 text-[10px] uppercase"
                        style={{ background: 'var(--color-accent)', color: '#050607', fontWeight: 700 }}
                      >
                        Recommended
                      </span>
                    )}
                    {o.description && (
                      <span className="block" style={{ color: 'var(--color-text-secondary)' }}>{o.description}</span>
                    )}
                  </span>
                </label>
                );
              })}
              <label className="flex cursor-pointer items-start gap-2 rounded px-1 py-0.5 hover:bg-white/5">
                <input
                  type={Input}
                  name={group}
                  className="mt-0.5"
                  checked={c.otherOn}
                  onChange={(e) =>
                    change(i, (cur) => ({
                      ...cur,
                      otherOn: q.multiSelect ? e.target.checked : true,
                      picked: q.multiSelect ? cur.picked : [],
                    }))
                  }
                />
                <span style={{ color: 'var(--color-text)' }}>Other…</span>
              </label>
              {c.otherOn && (
                <input
                  type="text"
                  aria-label={`Your answer to: ${q.question}`}
                  className="ml-6 rounded px-1.5 py-0.5 text-xs"
                  style={{ background: '#050607', color: 'var(--color-text)', border: '1px solid var(--color-accent)' }}
                  value={c.other}
                  maxLength={2000}
                  placeholder="Your own answer"
                  autoFocus
                  onChange={(e) => change(i, (cur) => ({ ...cur, other: e.target.value }))}
                />
              )}
            </fieldset>
          );
        })}
      </div>
      <div className="flex gap-2">
        <button
          type="button"
          className="metal-btn"
          disabled={busy || !ready}
          onClick={() => finish(() => onSubmit(buildAnswers(questions, choices)))}
        >
          Send {questions.length > 1 ? 'answers' : 'answer'}
        </button>
        <button type="button" className="metal-btn" disabled={busy} onClick={() => finish(onSkip)}>
          Skip
        </button>
      </div>
    </div>
  );
}
