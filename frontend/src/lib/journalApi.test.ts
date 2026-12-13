import { describe, expect, it } from 'vitest';

import { LOG_PERIODS, TASK_PERIODS, formatStamp, journalQuery, repoName, skillAuthor } from './journalApi';
import { usageFromSaved } from './planUsage';

describe('journal helpers', () => {
  it('formats a stamp as 22/11/2026 à 18h52', () => {
    expect(formatStamp(new Date(2026, 10, 22, 18, 52).getTime())).toBe('22/11/2026 à 18h52');
  });

  it('takes the last folder as the repo name', () => {
    expect(repoName('/home/u/OpenJarvis')).toBe('OpenJarvis');
    expect(repoName('/home/u/OpenJarvis/')).toBe('OpenJarvis');
  });
});

describe('skillAuthor', () => {
  it('says who made a skill', () => {
    expect(skillAuthor('window')).toBe('a Claude Code window');
    expect(skillAuthor('gandalf')).toBe('the gandalf agent');
    expect(skillAuthor('')).toBe('unknown');
  });
});

describe('usageFromSaved', () => {
  const now = Date.UTC(2026, 10, 22, 12, 0, 0);
  const windows = {
    five_hour: { utilization: 0.4, resetsAt: now / 1000 + 600 },
    seven_day: { utilization: 0.2, resetsAt: now / 1000 - 10 },
  };

  it('keeps a window that has not reset yet', () => {
    expect(usageFromSaved(windows, now)?.fiveHour?.pct).toBeCloseTo(40);
  });

  it('reads 0 % once the reset time has passed', () => {
    expect(usageFromSaved(windows, now)?.sevenDay).toEqual({ pct: 0, resetsAt: null });
  });

  it('returns null when nothing usable was saved', () => {
    expect(usageFromSaved({}, now)).toBeNull();
    expect(usageFromSaved(null, now)).toBeNull();
  });
});

describe('journalQuery', () => {
  it('leaves out empty values and trims the search', () => {
    expect(journalQuery({})).toBe('');
    expect(journalQuery({ days: 30, q: '  push  ', limit: 500 })).toBe('?days=30&q=push&limit=500');
    expect(journalQuery({ days: 7, q: '   ' })).toBe('?days=7');
  });
  it('encodes the search text', () => {
    expect(journalQuery({ q: 'a&b c' })).toBe('?q=a%26b+c');
  });
});

describe('periods', () => {
  it('logs go to 6 months and tasks to 3 months, starting at 7 days', () => {
    expect(LOG_PERIODS[0].days).toBe(7);
    expect(Math.max(...LOG_PERIODS.map((p) => p.days))).toBe(180);
    expect(Math.max(...TASK_PERIODS.map((p) => p.days))).toBe(90);
  });
});
