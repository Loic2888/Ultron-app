/**
 * Pure helpers of the microphone button of the chat: which sound format to record,
 * how to show the time, how the words join what is already typed, and what to say
 * when the microphone cannot be used. No React and no browser objects, so they are
 * easy to test.
 */

/** A recording longer than this is stopped and transcribed (the server caps the size too). */
export const MAX_SECONDS = 120;
/** Below this the "recording" is only a click: nothing worth sending. */
export const MIN_BYTES = 800;

const PREFERRED = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus', 'audio/ogg', 'audio/mp4'];

/** The first format the browser can record among those the server decodes. */
export function pickRecorderType(isSupported: (type: string) => boolean): string | undefined {
  return PREFERRED.find((t) => {
    try {
      return isSupported(t);
    } catch {
      return false;
    }
  });
}

/** 0:07, 1:05. */
export function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(Number.isFinite(seconds) ? seconds : 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

/** The words after what is typed, with one space between (no space after a new line or at the start). */
export function appendDictation(draft: string, words: string): string {
  const text = words.trim();
  if (!text) return draft;
  if (!draft || draft.endsWith(' ') || draft.endsWith('\n')) return draft + text;
  return `${draft} ${text}`;
}

/** A plain sentence for what went wrong with the microphone (the browser's error name). */
export function microphoneProblem(error: unknown): string {
  const name = error instanceof DOMException || (error as { name?: string } | null)?.name ? (error as { name: string }).name : '';
  switch (name) {
    case 'NotAllowedError':
    case 'SecurityError':
      return 'The browser refused the microphone. Allow it for this page, then try again.';
    case 'NotFoundError':
    case 'OverconstrainedError':
      return 'No microphone was found.';
    case 'NotReadableError':
    case 'AbortError':
      return 'The microphone is busy or not working (another program may be using it).';
    default:
      return 'The microphone could not start.';
  }
}
