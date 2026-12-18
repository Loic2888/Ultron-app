import { useSyncExternalStore } from 'react';

import type { DrivePublication } from '../components/Workbench/artifactModel';
import { listArtifacts } from './artifactsApi';

/**
 * The Drive publications of the artifacts, read from the server for the cards of
 * the chat. One shared reading (every 5 s, only while a card is on screen and the
 * page is visible) instead of one request per card.
 */
const REFRESH_MS = 5000;

let links: Record<string, DrivePublication[]> = {};
let timer: ReturnType<typeof setInterval> | null = null;
let loading = false;
const listeners = new Set<() => void>();

async function refresh(): Promise<void> {
  if (loading || (typeof document !== 'undefined' && document.visibilityState === 'hidden')) return;
  loading = true;
  try {
    const list = await listArtifacts();
    const next: Record<string, DrivePublication[]> = {};
    for (const a of list) if (a.drive && a.drive.length > 0) next[a.id] = a.drive;
    // Same content = same object, so cards do not redraw for nothing.
    if (JSON.stringify(next) !== JSON.stringify(links)) {
      links = next;
      listeners.forEach((l) => l());
    }
  } catch {
    // The list shows its own errors: a card just keeps what it had.
  } finally {
    loading = false;
  }
}

export function subscribe(onChange: () => void): () => void {
  listeners.add(onChange);
  if (listeners.size === 1) {
    void refresh();
    timer = setInterval(() => void refresh(), REFRESH_MS);
  }
  return () => {
    listeners.delete(onChange);
    if (listeners.size === 0 && timer) {
      clearInterval(timer);
      timer = null;
    }
  };
}

const noSubscribe = (): (() => void) => () => undefined;

/** A card that is not an artifact card (Bash, Read…) must not start the reading. */
export const subscriberFor = (id: string | null) => (id ? subscribe : noSubscribe);

export const linksOf = (id: string | null): DrivePublication[] | undefined => (id ? links[id] : undefined);

/** The Drive publications of one artifact (undefined while none, or not read yet). */
export function useArtifactDrive(id: string | null): DrivePublication[] | undefined {
  return useSyncExternalStore(subscriberFor(id), () => linksOf(id), () => undefined);
}

/** Forget everything (tests only). */
export function resetArtifactLinks(): void {
  links = {};
  loading = false;
  listeners.clear();
  if (timer) clearInterval(timer);
  timer = null;
}
