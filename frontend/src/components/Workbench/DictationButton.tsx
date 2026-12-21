import { useEffect, useState } from 'react';
import { Loader2, Mic, X } from 'lucide-react';

import { fetchVoiceStatus } from '../../lib/voiceApi';
import { clock } from './dictation';
import { useDictation } from './useDictation';

/**
 * The microphone of a chat window: click, speak, click again. The words are put in the
 * message box (not sent: the user reads them first). Recorded in this page, transcribed
 * by the speech model of this machine ; nothing goes to the internet.
 */
export function DictationButton({ onText, disabled = false }: { onText: (text: string) => void; disabled?: boolean }) {
  const { state, seconds, error, start, stop, cancel } = useDictation(onText);
  // null = not asked yet ; false = this machine cannot do it (the reason is the tooltip)
  const [possible, setPossible] = useState<boolean | null>(null);
  const [why, setWhy] = useState('');

  useEffect(() => {
    let alive = true;
    fetchVoiceStatus()
      .then((s) => alive && setPossible(s.available))
      .catch((e) => {
        if (!alive) return;
        setPossible(false);
        setWhy(e instanceof Error ? e.message : '');
      });
    return () => {
      alive = false;
    };
  }, []);

  const unavailable = possible === false;
  const recording = state === 'recording';
  const busy = state === 'transcribing' || state === 'starting';
  const red = '#ef4444';

  const title = unavailable
    ? `Voice input is not available on this machine${why ? `: ${why}` : ' (it needs faster-whisper)'}`
    : recording
      ? 'Stop and write what you said in the message box'
      : state === 'starting'
        ? 'Waiting for the microphone…'
        : busy
          ? 'Writing down what you said…'
          : 'Dictate: click, speak, click again. Recorded here and written down on this machine; nothing is sent until you press Send.';

  return (
    <>
      <button
        type="button"
        className="metal-btn flex items-center gap-1"
        style={recording ? { color: red, boxShadow: `0 0 0 1px ${red}, 0 0 10px ${red}` } : undefined}
        title={title}
        aria-label={recording ? 'Stop dictating' : 'Dictate a message'}
        aria-pressed={recording}
        disabled={disabled || unavailable || busy || possible === null}
        onClick={() => (recording ? stop() : void start())}
      >
        {busy ? (
          <Loader2 size={14} className="animate-spin" />
        ) : (
          <>
            <Mic size={14} className={recording ? 'animate-pulse' : undefined} />
            {recording && <span className="text-xs tabular-nums">{clock(seconds)}</span>}
          </>
        )}
      </button>
      {recording && (
        <button type="button" className="metal-btn" title="Throw this recording away" aria-label="Cancel the recording" onClick={cancel}>
          <X size={14} />
        </button>
      )}
      {error && (
        <span role="alert" className="text-xs" style={{ color: 'var(--color-error, #ef4444)' }}>
          {error}
        </span>
      )}
    </>
  );
}
