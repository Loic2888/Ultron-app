import type { Components } from 'react-markdown';

import { classifyLink, opensInApp } from './browserModel';
import { useWorkspace } from './workspaceStore';

/**
 * A link in a Claude message. A plain click opens the address in the app's Browser tab
 * (the last one of the repo, or a new one) ; Ctrl, Cmd, Shift or a middle click leave it
 * to the system browser. Only web addresses do anything: a link can never run code or
 * navigate the app itself.
 */
function ChatLink({ href, children }: { href?: string; children?: React.ReactNode }) {
  const target = classifyLink(href);
  if (target.kind === 'inert') {
    // Shown, never followed (javascript:, data:, relative links...).
    return <span title="This link is not a web address and was not made clickable">{children}</span>;
  }
  if (target.kind === 'mail') {
    return (
      <a href={target.url} rel="noopener noreferrer">
        {children}
      </a>
    );
  }
  return (
    <a
      href={target.url}
      target="_blank"
      rel="noopener noreferrer"
      title={`${target.url}\nClick: open in the Browser tab · Ctrl+click: open in your own browser`}
      onClick={(e) => {
        const { activeRepo } = useWorkspace.getState();
        if (!opensInApp(e) || !activeRepo) return; // the system browser takes it
        e.preventDefault();
        useWorkspace.getState().openBrowserUrl(activeRepo, target.url);
      }}
    >
      {children}
    </a>
  );
}

/** Markdown element overrides for the text of a chat. */
export const chatMarkdownComponents: Components = {
  a: ({ href, children }) => <ChatLink href={href}>{children}</ChatLink>,
};
