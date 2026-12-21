import { useEffect, useRef, useSyncExternalStore } from 'react';

import { transcribeVoice } from '../../lib/voiceApi';
import { WorkspaceError } from '../../lib/workspaceApi';
import { microphoneProblem, pickRecorderType } from './dictation';
import { DictationController, type Deps } from './dictationController';

export type DictationState = 'idle' | 'starting' | 'recording' | 'transcribing';

/** The real browser, handed to the controller. */
const browserDeps: Deps = {
  supported: () => !!navigator.mediaDevices?.getUserMedia && typeof MediaRecorder !== 'undefined',
  pickType: () => pickRecorderType((t) => MediaRecorder.isTypeSupported(t)),
  getStream: () => navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } }),
  makeRecorder: (stream, type) => new MediaRecorder(stream as MediaStream, { mimeType: type }) as never,
  transcribe: (sound, signal) => transcribeVoice(sound, signal),
  explain: (err, during) =>
    during === 'microphone'
      ? microphoneProblem(err)
      : err instanceof WorkspaceError
        ? err.message
        : 'Could not transcribe that recording.',
};

/**
 * Records from the microphone, sends the sound to this machine's own speech model and
 * hands the words to `onText`. All the logic is in `DictationController`.
 */
export function useDictation(onText: (text: string) => void) {
  const latest = useRef(onText);
  latest.current = onText;
  const ref = useRef<DictationController | null>(null);
  if (ref.current === null) ref.current = new DictationController(browserDeps, (t) => latest.current(t));
  const controller = ref.current;
  const snap = useSyncExternalStore(controller.subscribe, controller.getSnapshot);

  // Leaving the page (or closing the window) never leaves the microphone on. In
  // development React mounts, unmounts and mounts again: the controller must survive it.
  useEffect(() => {
    controller.revive();
    return () => controller.dispose();
  }, [controller]);

  return {
    state: snap.phase as DictationState,
    seconds: snap.seconds,
    error: snap.error,
    start: () => controller.start(),
    stop: () => controller.stop(),
    cancel: () => controller.cancel(),
  };
}
