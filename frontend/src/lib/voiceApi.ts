/** Dictation (server/voice_routes.py): the sound goes to this machine's own speech model. */
import { WorkspaceError, authedFetch, describeStatus } from './workspaceApi';

export interface VoiceStatus {
  available: boolean;
  model: string;
  max_bytes: number;
}

export interface Transcript {
  text: string;
  language: string | null;
  duration_seconds: number;
}

async function failure(res: Response): Promise<WorkspaceError> {
  let detail: string | undefined;
  try {
    detail = ((await res.json()) as { detail?: string }).detail;
  } catch {
    // not JSON
  }
  return new WorkspaceError(res.status, describeStatus(res.status, detail));
}

let status: Promise<VoiceStatus> | null = null;

/** Is dictation possible here? Asked once per page (a failure is not remembered). */
export function fetchVoiceStatus(): Promise<VoiceStatus> {
  if (!status) {
    status = authedFetch('/v1/voice/status')
      .then(async (res) => {
        if (!res.ok) throw await failure(res);
        return (await res.json()) as VoiceStatus;
      })
      .catch((err) => {
        status = null;
        throw err;
      });
  }
  return status;
}

/** Sends one recording and gets the words back. Nothing leaves the machine. */
export async function transcribeVoice(sound: Blob, signal?: AbortSignal): Promise<Transcript> {
  const res = await authedFetch('/v1/voice/transcribe', {
    method: 'POST',
    headers: { 'Content-Type': sound.type || 'audio/webm' },
    body: sound,
    signal,
  });
  if (!res.ok) throw await failure(res);
  return (await res.json()) as Transcript;
}
