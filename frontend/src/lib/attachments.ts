/**
 * What the chat accepts as an attachment: pictures (sent as images) and text or code
 * files (sent inside the prompt). The server checks the same limits again.
 */

export const MAX_ATTACHMENTS = 5;
export const MAX_IMAGE_BYTES = 5 * 1024 * 1024;
export const MAX_TEXT_BYTES = 200_000;

const IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/gif', 'image/webp']);

const TEXT_EXTENSIONS = new Set(
  (
    'txt md markdown rst json jsonl yaml yml toml ini cfg conf env csv tsv log diff patch xml html htm css scss less ' +
    'ts tsx js jsx mjs cjs py rs go java kt c h cc cpp hpp cs rb php swift sh bash zsh fish sql graphql vue svelte lua r tex'
  ).split(' '),
);

export type Verdict = { kind: 'image' } | { kind: 'text' } | { kind: 'refused'; reason: string };

const extensionOf = (name: string): string => {
  const base = name.split('/').pop() ?? name;
  const dot = base.lastIndexOf('.');
  return dot <= 0 ? '' : base.slice(dot + 1).toLowerCase();
};

/** Is this file accepted, and as what? A refusal says why, in words. */
export function classify(file: { name: string; type: string; size: number }): Verdict {
  if (IMAGE_TYPES.has(file.type)) {
    return file.size > MAX_IMAGE_BYTES
      ? { kind: 'refused', reason: `${file.name}: picture too large (max ${MAX_IMAGE_BYTES / 1024 / 1024} MB)` }
      : { kind: 'image' };
  }
  const textual = file.type.startsWith('text/') || file.type === 'application/json' || TEXT_EXTENSIONS.has(extensionOf(file.name));
  if (!textual) {
    return { kind: 'refused', reason: `${file.name}: this type is not supported (pictures, text and code files only)` };
  }
  if (file.size > MAX_TEXT_BYTES) {
    return { kind: 'refused', reason: `${file.name}: too large (max ${Math.round(MAX_TEXT_BYTES / 1000)} KB)` };
  }
  return { kind: 'text' };
}

/** A text file's content, or null when it is binary after all (a NUL character). */
export const textOrNull = (content: string): string | null => (content.includes('\u0000') ? null : content);
