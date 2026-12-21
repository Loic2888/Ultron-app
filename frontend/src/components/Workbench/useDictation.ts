import { useCallback, useEffect, useRef, useState } from 'react';

import { transcribeVoice } from '../../lib/voiceApi';
import { WorkspaceError } from '../../lib/workspaceApi';
import { MAX_SECONDS, MIN_BYTES, microphoneProblem, pickRecorderType } from './dictation';

export type DictationState = 'idle' | 'recording' | 'transcribing';

/**
 * Records from the microphone, sends the sound to this machine's own speech model and
 * hands the words to `onText`. The sound is never kept: it only lives in this page
 * until it is sent, and nothing is sent unless the user clicked to stop recording.
 */
export function useDictation(onText: (text: string) => void) {
  const [state, setState] = useState<DictationState>('idle');
  const [seconds, setSeconds] = useState(0);
  const [error, setError] = useState('');

  const recorder = useRef<MediaRecorder | null>(null);
  const stream = useRef<MediaStream | null>(null);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);
  const abort = useRef<AbortController | null>(null);
  const cancelled = useRef(false);
  const latest = useRef(onText);
  latest.current = onText;

  const release = useCallback(() => {
    if (timer.current) clearInterval(timer.current);
    timer.current = null;
    stream.current?.getTracks().forEach((t) => t.stop());
    stream.current = null;
    recorder.current = null;
  }, []);

  const start = useCallback(async () => {
    if (state !== 'idle') return;
    setError('');
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      setError('This browser cannot record sound.');
      return;
    }
    const type = pickRecorderType((t) => MediaRecorder.isTypeSupported(t));
    if (!type) {
      setError('This browser records in a sound format that is not supported here.');
      return;
    }
    let media: MediaStream;
    try {
      media = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    } catch (err) {
      setError(microphoneProblem(err));
      return;
    }
    stream.current = media;
    cancelled.current = false;
    const chunks: Blob[] = [];
    const rec = new MediaRecorder(media, { mimeType: type });
    recorder.current = rec;
    rec.ondataavailable = (e) => {
      if (e.data.size > 0) chunks.push(e.data);
    };
    rec.onstop = async () => {
      release();
      if (cancelled.current) {
        setState('idle');
        return;
      }
      const sound = new Blob(chunks, { type });
      if (sound.size < MIN_BYTES) {
        setError('Nothing was recorded.');
        setState('idle');
        return;
      }
      setState('transcribing');
      const ctl = new AbortController();
      abort.current = ctl;
      try {
        const heard = await transcribeVoice(sound, ctl.signal);
        if (!ctl.signal.aborted) {
          if (heard.text) latest.current(heard.text);
          else setError('I heard nothing in that recording.');
        }
      } catch (err) {
        if (!ctl.signal.aborted) {
          setError(err instanceof WorkspaceError ? err.message : 'Could not transcribe that recording.');
        }
      } finally {
        abort.current = null;
        setState('idle');
      }
    };
    setSeconds(0);
    const began = Date.now();
    timer.current = setInterval(() => {
      const elapsed = (Date.now() - began) / 1000;
      setSeconds(elapsed);
      if (elapsed >= MAX_SECONDS && rec.state === 'recording') rec.stop(); // long enough: transcribe it
    }, 250);
    rec.start();
    setState('recording');
  }, [state, release]);

  /** Stops recording; the words follow a moment later. */
  const stop = useCallback(() => {
    if (recorder.current?.state === 'recording') recorder.current.stop();
  }, []);

  /** Throws the recording (or the transcription in progress) away. */
  const cancel = useCallback(() => {
    cancelled.current = true;
    abort.current?.abort();
    if (recorder.current?.state === 'recording') recorder.current.stop();
    else {
      release();
      setState('idle');
    }
  }, [release]);

  // Leaving the page (or closing the window) never leaves the microphone on.
  useEffect(() => () => cancel(), [cancel]);

  // An error is shown for a few seconds, then it goes away on its own.
  useEffect(() => {
    if (!error) return;
    const t = setTimeout(() => setError(''), 8000);
    return () => clearTimeout(t);
  }, [error]);

  return { state, seconds, error, start, stop, cancel };
}
