import type { Specialist } from './specialistsApi';

export const NAME_PATTERN = /^[a-z][a-z0-9-]{1,38}[a-z0-9]$/;

export const emptySpecialist = (): Specialist => ({
  name: '',
  description: '',
  tools: ['Read', 'Grep', 'Glob'],
  model: 'inherit',
  prompt: '',
});

/** Same rule as the server, to tell the owner before sending. Returns a message or ''. */
export function specialistProblem(a: Specialist): string {
  if (!NAME_PATTERN.test(a.name)) {
    return 'The name must be 3 to 40 characters: lowercase letters, digits and dashes, starting with a letter.';
  }
  if (!a.description.trim()) return 'Say in one sentence what this agent is for.';
  if (a.description.trim().length > 300) return 'The description is too long (300 characters at most).';
  if (!a.prompt.trim()) return 'Write the instructions of the agent.';
  if (a.prompt.length > 20000) return 'The instructions are too long (20000 characters at most).';
  if (a.prompt.trimStart().startsWith('---')) return "The instructions cannot start with '---'.";
  return '';
}

/** The message sent to a Claude Code window so that it calls the agent. */
export function agentPrompt(name: string, task: string): string {
  return `Use the ${name} agent to: ${task.trim()}`;
}

/** What the name field keeps while typing: `Jason Bourne` becomes `jason-bourne`. */
export function agentSlug(text: string): string {
  return text
    .normalize('NFD')
    .replace(/[̀-ͯ]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, '-')
    .replace(/-{2,}/g, '-')
    .replace(/^-/, '');
}
