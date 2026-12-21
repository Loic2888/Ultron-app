/**
 * Pure helpers of the Browser tab: where a click lands on the page, what a key
 * press becomes, how big the page should be. No React, no network, so it is
 * easy to test. The server draws the page at a fixed size and the picture has
 * exactly that size, so a point of the picture is a point of the page once the
 * on-screen scaling is undone.
 */
import type { InputMessage } from '../../lib/browserApi';

/** The sizes the server accepts for the page (server/browser_cdp.py). */
export const MIN_VIEW = { width: 320, height: 240 };
export const MAX_VIEW = { width: 3840, height: 2160 };

export interface Box {
  left: number;
  top: number;
  width: number;
  height: number;
}

/**
 * Where a pointer is on the page, in page pixels (rounded, kept inside). The
 * picture is stretched over `box`, so the scale is page size / on-screen size.
 * Null when the box or the page has no size yet.
 */
export function pointOnPage(
  clientX: number,
  clientY: number,
  box: Box,
  page: { width: number; height: number },
): { x: number; y: number } | null {
  if (!(box.width > 0 && box.height > 0 && page.width > 0 && page.height > 0)) return null;
  const x = Math.round(((clientX - box.left) / box.width) * page.width);
  const y = Math.round(((clientY - box.top) / box.height) * page.height);
  return {
    x: Math.max(0, Math.min(page.width - 1, x)),
    y: Math.max(0, Math.min(page.height - 1, y)),
  };
}

/** The page size to ask for so that, shown as is, it fills `box`: whole pixels inside the server limits. */
export function fitView(box: { width: number; height: number }): { width: number; height: number } {
  const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, Math.round(v) || lo));
  return {
    width: clamp(box.width, MIN_VIEW.width, MAX_VIEW.width),
    height: clamp(box.height, MIN_VIEW.height, MAX_VIEW.height),
  };
}

export const sameView = (a: { width: number; height: number }, b: { width: number; height: number }): boolean =>
  a.width === b.width && a.height === b.height;

/** DOM button number → name the server knows. */
export function buttonName(button: number): 'left' | 'middle' | 'right' {
  return button === 1 ? 'middle' : button === 2 ? 'right' : 'left';
}

interface ModifierKeys {
  altKey: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
}

/** CDP modifier bits: Alt 1, Ctrl 2, Meta 4, Shift 8. */
export const modifiersOf = (e: ModifierKeys): number =>
  (e.altKey ? 1 : 0) | (e.ctrlKey ? 2 : 0) | (e.metaKey ? 4 : 0) | (e.shiftKey ? 8 : 0);

interface KeyLike extends ModifierKeys {
  key: string;
  code: string;
  isComposing?: boolean;
}

/**
 * What a key press becomes for the page, or null when it must not be sent:
 * an input method at work (its result arrives as text), dead or unknown keys,
 * and Ctrl/Cmd+V (the browser's paste event carries the clipboard text).
 */
export function keyMessage(e: KeyLike, action: 'down' | 'up'): InputMessage | null {
  if (e.isComposing || e.key === 'Process' || e.key === 'Dead' || e.key === 'Unidentified' || !e.key) return null;
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'v') return null;
  return {
    kind: 'key',
    action,
    key: e.key.slice(0, 32),
    code: e.code ? e.code.slice(0, 32) : undefined,
    modifiers: modifiersOf(e),
  };
}

/** What the address bar shows: nothing for a blank page. */
export const displayAddress = (url: string): string => (url === 'about:blank' ? '' : url);

/** Mouse-move events are dropped when this many requests are already waiting. */
export const MAX_PENDING_MOVES = 4;

/** The chat beside the page: its width (px) stays between a usable minimum and most of the tab. */
export const CHAT_WIDTH = { min: 280, default: 380 };
export function clampChatWidth(width: number, total: number): number {
  const max = Math.max(CHAT_WIDTH.min, Math.min(total * 0.7, total - 320));
  const w = Number.isFinite(width) ? width : CHAT_WIDTH.default;
  return Math.round(Math.max(CHAT_WIDTH.min, Math.min(max, w)));
}

export interface Size {
  width: number;
  height: number;
}

export interface Overlay {
  /** The ring, in pixels of the picture area (it already has some air around the element). */
  ring: { left: number; top: number; width: number; height: number };
  /** Where the bubble goes: its top-left corner, and on which side of the ring. */
  bubble: { left: number; top: number; placement: 'below' | 'above' };
}

export const RING_AIR = 6;
export const BUBBLE = { width: 260, height: 96, gap: 12, margin: 8 };

/**
 * Where to draw the ring and the bubble of the guide. `rect` is the element in page
 * pixels, `frame` the size of the page, `area` the size the picture is shown at.
 * Null while there is nothing to scale by. The bubble stays inside the area, below the
 * element when there is room, above otherwise.
 */
export function overlayGeometry(
  rect: { x: number; y: number; w: number; h: number },
  frame: Size,
  area: Size,
): Overlay | null {
  if (!(frame.width > 0 && frame.height > 0 && area.width > 0 && area.height > 0)) return null;
  const sx = area.width / frame.width;
  const sy = area.height / frame.height;
  const left = Math.round(rect.x * sx) - RING_AIR;
  const top = Math.round(rect.y * sy) - RING_AIR;
  const width = Math.max(8, Math.round(rect.w * sx)) + 2 * RING_AIR;
  const height = Math.max(8, Math.round(rect.h * sy)) + 2 * RING_AIR;
  const below = top + height + BUBBLE.gap + BUBBLE.height <= area.height;
  const bubbleTop = below ? top + height + BUBBLE.gap : Math.max(BUBBLE.margin, top - BUBBLE.gap - BUBBLE.height);
  const maxLeft = Math.max(BUBBLE.margin, area.width - BUBBLE.width - BUBBLE.margin);
  const bubbleLeft = Math.round(Math.max(BUBBLE.margin, Math.min(maxLeft, left)));
  return {
    ring: { left, top, width, height },
    bubble: { left: bubbleLeft, top: Math.round(bubbleTop), placement: below ? 'below' : 'above' },
  };
}

/** A line for the toolbar about what the linked window can do right now. */
export function windowStatus(ctl: { mode: 'guide' | 'act'; paused: boolean }, reason: string): string {
  if (ctl.paused) return reason === 'secret' ? 'Paused: a secret may be on screen' : 'Paused: you have the browser';
  return ctl.mode === 'act' ? 'Claude may act' : 'Guide mode: Claude shows, you click';
}

/** What a link in a Claude message should do. */
export type LinkKind = { kind: 'web'; url: string } | { kind: 'mail'; url: string } | { kind: 'inert' };

/**
 * Only real web addresses open in a Browser tab (http and https, with a host).
 * `mailto:` keeps its usual behaviour. Everything else (javascript:, data:, file:,
 * relative links, #anchors) does nothing: a link in a message must never be able to
 * navigate the app itself or run code.
 */
export function classifyLink(href: string | undefined): LinkKind {
  const raw = (href ?? '').trim();
  if (!raw || raw.length > 4096) return { kind: 'inert' };
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return { kind: 'inert' };
  }
  if ((url.protocol === 'http:' || url.protocol === 'https:') && url.hostname) {
    return { kind: 'web', url: url.href };
  }
  if (url.protocol === 'mailto:') return { kind: 'mail', url: url.href };
  return { kind: 'inert' };
}

interface ClickLike {
  button: number;
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
  altKey: boolean;
  defaultPrevented?: boolean;
}

/**
 * A plain left click opens the link in the app's Browser tab. A click with Ctrl, Cmd,
 * Shift or Alt (or the middle button) is left alone: the system browser opens it.
 */
export const opensInApp = (e: ClickLike): boolean =>
  e.button === 0 && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey && !e.defaultPrevented;
