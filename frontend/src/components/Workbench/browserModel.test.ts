import { describe, expect, it } from 'vitest';

import { parseFrameLine } from '../../lib/browserApi';
import {
  CHAT_WIDTH,
  buttonName,
  clampChatWidth,
  displayAddress,
  fitView,
  keyMessage,
  modifiersOf,
  pointOnPage,
  sameView,
} from './browserModel';

const PAGE = { width: 1280, height: 800 };
const key = (over: Partial<Parameters<typeof keyMessage>[0]> = {}) => ({
  key: 'a',
  code: 'KeyA',
  altKey: false,
  ctrlKey: false,
  metaKey: false,
  shiftKey: false,
  ...over,
});

describe('pointOnPage', () => {
  it('is the same pixel when the picture is shown at its own size', () => {
    expect(pointOnPage(150, 230, { left: 0, top: 0, width: 1280, height: 800 }, PAGE)).toEqual({ x: 150, y: 230 });
  });

  it('removes the offset of the box on the screen', () => {
    expect(pointOnPage(350, 280, { left: 200, top: 50, width: 1280, height: 800 }, PAGE)).toEqual({ x: 150, y: 230 });
  });

  it('undoes the scaling (picture stretched over a smaller box)', () => {
    expect(pointOnPage(320, 200, { left: 0, top: 0, width: 640, height: 400 }, PAGE)).toEqual({ x: 640, y: 400 });
    expect(pointOnPage(100, 100, { left: 0, top: 0, width: 2560, height: 1600 }, PAGE)).toEqual({ x: 50, y: 50 });
  });

  it('rounds to whole pixels', () => {
    expect(pointOnPage(100.4, 100.6, { left: 0, top: 0, width: 1280, height: 800 }, PAGE)).toEqual({ x: 100, y: 101 });
  });

  it('keeps the point inside the page', () => {
    const box = { left: 10, top: 10, width: 1280, height: 800 };
    expect(pointOnPage(-500, -500, box, PAGE)).toEqual({ x: 0, y: 0 });
    expect(pointOnPage(99999, 99999, box, PAGE)).toEqual({ x: 1279, y: 799 });
  });

  it('gives null while nothing has a size', () => {
    expect(pointOnPage(1, 1, { left: 0, top: 0, width: 0, height: 0 }, PAGE)).toBeNull();
    expect(pointOnPage(1, 1, { left: 0, top: 0, width: 100, height: 100 }, { width: 0, height: 0 })).toBeNull();
  });
});

describe('fitView', () => {
  it('asks for whole pixels', () => {
    expect(fitView({ width: 900.6, height: 500.2 })).toEqual({ width: 901, height: 500 });
  });

  it('stays inside the limits of the server', () => {
    expect(fitView({ width: 10, height: 10 })).toEqual({ width: 320, height: 240 });
    expect(fitView({ width: 99999, height: 99999 })).toEqual({ width: 3840, height: 2160 });
    expect(fitView({ width: Number.NaN, height: 0 })).toEqual({ width: 320, height: 240 });
  });

  it('compares sizes', () => {
    expect(sameView({ width: 1, height: 2 }, { width: 1, height: 2 })).toBe(true);
    expect(sameView({ width: 1, height: 2 }, { width: 1, height: 3 })).toBe(false);
  });
});

describe('mouse and modifiers', () => {
  it('names the buttons', () => {
    expect([0, 1, 2].map(buttonName)).toEqual(['left', 'middle', 'right']);
  });

  it('uses the CDP bits (Alt 1, Ctrl 2, Meta 4, Shift 8)', () => {
    expect(modifiersOf(key())).toBe(0);
    expect(modifiersOf(key({ ctrlKey: true, shiftKey: true }))).toBe(10);
    expect(modifiersOf(key({ altKey: true, metaKey: true }))).toBe(5);
  });
});

describe('keyMessage', () => {
  it('sends ordinary keys with their code and modifiers', () => {
    expect(keyMessage(key({ key: 'Enter', code: 'Enter' }), 'down')).toEqual({
      kind: 'key',
      action: 'down',
      key: 'Enter',
      code: 'Enter',
      modifiers: 0,
    });
    expect(keyMessage(key({ ctrlKey: true }), 'up')).toMatchObject({ action: 'up', key: 'a', modifiers: 2 });
  });

  it('does not send what an input method is composing', () => {
    expect(keyMessage(key({ isComposing: true }), 'down')).toBeNull();
    expect(keyMessage(key({ key: 'Process' }), 'down')).toBeNull();
    expect(keyMessage(key({ key: 'Dead' }), 'down')).toBeNull();
    expect(keyMessage(key({ key: 'Unidentified' }), 'down')).toBeNull();
    expect(keyMessage(key({ key: '' }), 'down')).toBeNull();
  });

  it('leaves Ctrl/Cmd+V to the paste event (it carries the text)', () => {
    expect(keyMessage(key({ key: 'v', ctrlKey: true }), 'down')).toBeNull();
    expect(keyMessage(key({ key: 'V', metaKey: true }), 'down')).toBeNull();
    expect(keyMessage(key({ key: 'v' }), 'down')).not.toBeNull();
  });

  it('cuts absurdly long key names', () => {
    expect((keyMessage(key({ key: 'x'.repeat(100) }), 'down') as { key: string }).key).toHaveLength(32);
  });
});

describe('displayAddress', () => {
  it('hides the blank page', () => {
    expect(displayAddress('about:blank')).toBe('');
    expect(displayAddress('https://example.com/a')).toBe('https://example.com/a');
  });
});

describe('parseFrameLine', () => {
  it('reads each kind of line', () => {
    expect(parseFrameLine('{"type":"frame","seq":3,"width":1280,"height":800,"data":"/9j/"}')).toEqual({
      type: 'frame',
      seq: 3,
      width: 1280,
      height: 800,
      data: '/9j/',
    });
    expect(
      parseFrameLine('{"type":"state","url":"https://a.b","title":"T","loading":true,"can_back":true,"can_forward":false,"width":1280,"height":800,"dialog":"alert"}'),
    ).toEqual({
      type: 'state',
      url: 'https://a.b',
      title: 'T',
      loading: true,
      can_back: true,
      can_forward: false,
      width: 1280,
      height: 800,
      dialog: 'alert',
    });
    for (const type of ['keepalive', 'replaced', 'closed']) {
      expect(parseFrameLine(`{"type":"${type}"}`)).toEqual({ type });
    }
  });

  it('ignores garbage and malformed lines', () => {
    for (const bad of ['', 'not json', 'null', '[]', '{}', '{"type":"nope"}', '{"type":"frame","seq":"x"}', '{"type":"frame","seq":1,"width":1,"height":1}', '{"type":"state","url":1}']) {
      expect(parseFrameLine(bad)).toBeNull();
    }
  });
});

describe('clampChatWidth', () => {
  it('keeps the chat usable and leaves room for the page', () => {
    expect(clampChatWidth(380, 1280)).toBe(380);
    expect(clampChatWidth(10, 1280)).toBe(CHAT_WIDTH.min);
    expect(clampChatWidth(5000, 1280)).toBe(896); // 70% of the tab
    expect(clampChatWidth(900, 800)).toBe(480); // never takes the whole tab: 320 px stay for the page
  });

  it('survives a tab that is too small or a bad number', () => {
    expect(clampChatWidth(500, 400)).toBe(CHAT_WIDTH.min);
    expect(clampChatWidth(Number.NaN, 1280)).toBe(CHAT_WIDTH.default);
    expect(clampChatWidth(300.4, 1280)).toBe(300);
  });
});
