/**
 * The green "finished" dot next to a repo. It belongs to a chat window, not to
 * the repo: a window that finished its turn keeps its dot until the user
 * answers it (it works again) or closes it. Looking at the repo does not clear it.
 */

/**
 * Update the set of chats that finished and wait for an answer.
 * `prev` and `busy` map a chat key to "was / is working"; only the chats in
 * `busy` still exist. Returns the same set object when nothing changed.
 */
export function trackFinished(
  prev: Readonly<Record<string, boolean>>,
  busy: Readonly<Record<string, boolean>>,
  finished: ReadonlySet<string>,
): ReadonlySet<string> {
  const next = new Set<string>();
  for (const key of finished) {
    // Closed chats lose their dot; a chat working again was answered.
    if (key in busy && !busy[key]) next.add(key);
  }
  for (const key of Object.keys(busy)) {
    if (prev[key] && !busy[key]) next.add(key);
  }
  const same = next.size === finished.size && [...next].every((k) => finished.has(k));
  return same ? finished : next;
}
