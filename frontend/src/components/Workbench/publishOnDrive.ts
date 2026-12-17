import { publishPrompt } from './artifactModel';
import type { Tab } from './workspaceModel';

/** What the publish button needs from the app (injected, so the flow can be tested without a screen). */
export interface PublishDeps {
  repo: string;
  activeTabId: () => number | undefined;
  addClaudeTab: (repo: string) => void;
  lastTab: (repo: string) => Tab | undefined;
  openChat: (key: string, repo: string) => Promise<void>;
  chatState: (key: string) => { status: string; error?: string } | undefined;
  send: (key: string, text: string) => Promise<void>;
  closeChat: (key: string) => Promise<void> | void;
  closeTab: (repo: string, id: number) => void;
  selectTab: (repo: string, id: number) => void;
}

/**
 * Open a Claude Code window of the repo and ask it to publish the artifact on Drive
 * (it then shows its own cards). Opening the window leaves the artifacts list, so a
 * failure cannot be shown there by the list itself: here the new window is closed,
 * the list comes back, and the reason is returned for the list to show.
 * Returns null when the request was sent, else the message to show.
 */
export async function publishOnDrive(artifactId: string, d: PublishDeps): Promise<string | null> {
  let prompt: string;
  try {
    prompt = publishPrompt(artifactId);
  } catch (err) {
    return err instanceof Error ? err.message : 'Could not prepare the request.';
  }
  const previous = d.activeTabId();
  d.addClaudeTab(d.repo);
  const tab = d.lastTab(d.repo);
  if (!tab || tab.kind !== 'claude' || !tab.chat) return 'The Claude Code window could not be opened.';
  const key = tab.chat;
  try {
    await d.openChat(key, d.repo);
    const chat = d.chatState(key);
    if (chat?.status !== 'ready') throw new Error(chat?.error || 'The Claude Code window did not start.');
    await d.send(key, prompt);
    return null;
  } catch (err) {
    // No empty window left behind (a retry inside it would not send the request again).
    await Promise.resolve(d.closeChat(key)).catch(() => undefined);
    d.closeTab(d.repo, tab.id);
    if (previous !== undefined) d.selectTab(d.repo, previous);
    return err instanceof Error ? err.message : 'Could not send the request.';
  }
}
