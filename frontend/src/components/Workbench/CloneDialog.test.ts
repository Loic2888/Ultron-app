import { describe, expect, it } from 'vitest';

import { nameFromAddress } from './CloneDialog';

describe('nameFromAddress', () => {
  it('takes the last part of the address', () => {
    expect(nameFromAddress('owner/name')).toBe('name');
    expect(nameFromAddress('https://github.com/o/proj.git')).toBe('proj');
    expect(nameFromAddress('https://github.com/o/proj/')).toBe('proj');
    expect(nameFromAddress('git@github.com:o/proj.git')).toBe('proj');
    expect(nameFromAddress('  ')).toBe('');
  });
});
