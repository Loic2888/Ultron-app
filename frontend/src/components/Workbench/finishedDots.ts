/**
 * Which chat windows finished their work and wait for the user (the green dot
 * of a repo). Kept for as long as the app window stays open (a reload keeps
 * them), and gone when the window is closed: that is what session storage does.
 */

export const FINISHED_KEY = 'openjarvis.workbench.finished';

export type Finished = Record<string, true>;

/** What was saved; broken or missing data gives nothing. */
export function parseFinished(raw: string | null): Finished {
  if (!raw) return {};
  try {
    const v: unknown = JSON.parse(raw);
    if (!Array.isArray(v)) return {};
    const out: Finished = {};
    for (const k of v) if (typeof k === 'string' && k) out[k] = true;
    return out;
  } catch {
    return {};
  }
}

export const serializeFinished = (finished: Finished): string => JSON.stringify(Object.keys(finished));

export function loadFinished(): Finished {
  try {
    return parseFinished(sessionStorage.getItem(FINISHED_KEY));
  } catch {
    return {};
  }
}

export function saveFinished(finished: Finished): void {
  try {
    sessionStorage.setItem(FINISHED_KEY, serializeFinished(finished));
  } catch {
    // storage unavailable: the dots just will not survive a reload
  }
}
