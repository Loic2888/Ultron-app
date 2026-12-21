import { describe, expect, it } from 'vitest';

import { MAX_SECONDS, appendDictation, clock, microphoneProblem, pickRecorderType } from './dictation';

describe('pickRecorderType', () => {
  it('prefers webm with opus, then the other formats the server reads', () => {
    expect(pickRecorderType(() => true)).toBe('audio/webm;codecs=opus');
    expect(pickRecorderType((t) => t === 'audio/mp4')).toBe('audio/mp4');
    expect(pickRecorderType((t) => t.startsWith('audio/ogg'))).toBe('audio/ogg;codecs=opus');
  });

  it('gives undefined when the browser can record none of them, or when asking throws', () => {
    expect(pickRecorderType(() => false)).toBeUndefined();
    expect(
      pickRecorderType(() => {
        throw new Error('nope');
      }),
    ).toBeUndefined();
  });
});

describe('clock', () => {
  it('shows minutes and seconds', () => {
    expect(clock(0)).toBe('0:00');
    expect(clock(7.9)).toBe('0:07');
    expect(clock(65)).toBe('1:05');
    expect(clock(MAX_SECONDS)).toBe('2:00');
  });

  it('survives odd numbers', () => {
    expect(clock(-3)).toBe('0:00');
    expect(clock(Number.NaN)).toBe('0:00');
    expect(clock(Number.POSITIVE_INFINITY)).toBe('0:00');
  });
});

describe('appendDictation', () => {
  it('joins with one space', () => {
    expect(appendDictation('fix the bug', 'in the login page')).toBe('fix the bug in the login page');
    expect(appendDictation('fix the bug ', ' in the login page ')).toBe('fix the bug in the login page');
  });

  it('adds no space at the start or after a new line', () => {
    expect(appendDictation('', 'hello')).toBe('hello');
    expect(appendDictation('line one\n', 'line two')).toBe('line one\nline two');
  });

  it('leaves the draft alone when nothing was heard', () => {
    expect(appendDictation('keep me', '')).toBe('keep me');
    expect(appendDictation('keep me', '  \n ')).toBe('keep me');
  });
});

describe('microphoneProblem', () => {
  it('explains the usual refusals in plain words', () => {
    expect(microphoneProblem({ name: 'NotAllowedError' })).toContain('refused the microphone');
    expect(microphoneProblem({ name: 'SecurityError' })).toContain('refused the microphone');
    expect(microphoneProblem({ name: 'NotFoundError' })).toContain('No microphone');
    expect(microphoneProblem({ name: 'NotReadableError' })).toContain('busy');
  });

  it('has a sentence for anything else', () => {
    expect(microphoneProblem(new Error('x'))).toBe('The microphone could not start.');
    expect(microphoneProblem(null)).toBe('The microphone could not start.');
    expect(microphoneProblem(undefined)).toBe('The microphone could not start.');
  });
});
