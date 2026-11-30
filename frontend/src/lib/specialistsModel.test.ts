import { describe, expect, it } from 'vitest';

import { agentPrompt, agentSlug, emptySpecialist, specialistProblem } from './specialistsModel';

const ok = { ...emptySpecialist(), name: 'security', description: 'Audits code', prompt: 'Be careful.' };

describe('specialistProblem', () => {
  it('accepts a complete agent', () => {
    expect(specialistProblem(ok)).toBe('');
  });
  it('refuses bad names', () => {
    for (const name of ['', 'a', 'Ab', 'has space', '../x', '-x', 'x-']) {
      expect(specialistProblem({ ...ok, name })).toMatch(/name/);
    }
  });
  it('asks for a description and instructions, within the limits', () => {
    expect(specialistProblem({ ...ok, description: '  ' })).toMatch(/one sentence/);
    expect(specialistProblem({ ...ok, description: 'x'.repeat(301) })).toMatch(/too long/);
    expect(specialistProblem({ ...ok, prompt: '' })).toMatch(/instructions/);
    expect(specialistProblem({ ...ok, prompt: 'x'.repeat(20001) })).toMatch(/too long/);
    expect(specialistProblem({ ...ok, prompt: '---\nname: x' })).toMatch(/---/);
  });
});

describe('agentPrompt', () => {
  it('asks Claude Code to use the agent', () => {
    expect(agentPrompt('security', '  audit this repo ')).toBe('Use the security agent to: audit this repo');
  });
});

describe('agentSlug', () => {
  it('turns a display name into a valid name while typing', () => {
    expect(agentSlug('Jason Bourne')).toBe('jason-bourne');
    expect(agentSlug('Jason  Bourne ')).toBe('jason-bourne-');
    expect(agentSlug('Éloïse_X!')).toBe('eloise-x-');
    expect(agentSlug('-x')).toBe('x');
  });
});
