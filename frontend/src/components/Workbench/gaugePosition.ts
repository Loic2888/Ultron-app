/**
 * Where the floating usage gauges sit. The position is an offset (in pixels)
 * from their default spot (middle right), so the default still follows the
 * window when it is resized. Pure helpers, no DOM, so they can be tested.
 */

export interface GaugeOffset {
  dx: number;
  dy: number;
}

export const GAUGE_OFFSET_KEY = 'jarvis.gaugesPosition';
export const ORIGIN: GaugeOffset = { dx: 0, dy: 0 };

// Far beyond any real screen: only here to reject absurd stored values.
const LIMIT = 20000;

/** Read a stored offset; anything unreadable gives the default position. */
export function parseOffset(raw: string | null): GaugeOffset {
  if (!raw) return ORIGIN;
  try {
    const v: unknown = JSON.parse(raw);
    if (typeof v !== 'object' || v === null) return ORIGIN;
    const { dx, dy } = v as Record<string, unknown>;
    if (typeof dx !== 'number' || typeof dy !== 'number') return ORIGIN;
    if (!Number.isFinite(dx) || !Number.isFinite(dy)) return ORIGIN;
    if (Math.abs(dx) > LIMIT || Math.abs(dy) > LIMIT) return ORIGIN;
    return { dx: Math.round(dx), dy: Math.round(dy) };
  } catch {
    return ORIGIN;
  }
}

export function serializeOffset(o: GaugeOffset): string {
  return JSON.stringify({ dx: Math.round(o.dx), dy: Math.round(o.dy) });
}

/** The offset after the pointer moved from `start` to `now`, `from` being the offset at the start. */
export function dragOffset(
  from: GaugeOffset,
  start: { x: number; y: number },
  now: { x: number; y: number },
): GaugeOffset {
  return { dx: from.dx + (now.x - start.x), dy: from.dy + (now.y - start.y) };
}

/** Gap between the gauges and the right edge in their default spot (matches `right` in TokenGauges). */
export const RIGHT_GAP = 10;

export interface GaugeBounds {
  /** Size of the area the gauges float in (the whole shell). */
  vw: number;
  vh: number;
  /** Size of the gauge block itself. */
  w: number;
  h: number;
}

/**
 * Keep the block fully inside the area. The default spot is the middle right,
 * so the room on each side follows from it. If the area is smaller than the
 * block, the block is pinned to the top left rather than pushed out.
 */
export function clampOffset(o: GaugeOffset, b: GaugeBounds): GaugeOffset {
  const baseLeft = b.vw - RIGHT_GAP - b.w;
  const baseTop = (b.vh - b.h) / 2;
  const clamp = (v: number, lo: number, hi: number) => (hi < lo ? lo : Math.min(hi, Math.max(lo, v)));
  return {
    dx: Math.round(clamp(o.dx, -baseLeft, b.vw - baseLeft - b.w)),
    dy: Math.round(clamp(o.dy, -baseTop, b.vh - baseTop - b.h)),
  };
}

export const KEY_STEP = 10;
export const KEY_STEP_BIG = 50;

/** The offset after an arrow key (bigger step with Shift), or null for any other key. */
export function nudgeOffset(o: GaugeOffset, key: string, shift: boolean): GaugeOffset | null {
  const step = shift ? KEY_STEP_BIG : KEY_STEP;
  switch (key) {
    case 'ArrowLeft':
      return { dx: o.dx - step, dy: o.dy };
    case 'ArrowRight':
      return { dx: o.dx + step, dy: o.dy };
    case 'ArrowUp':
      return { dx: o.dx, dy: o.dy - step };
    case 'ArrowDown':
      return { dx: o.dx, dy: o.dy + step };
    default:
      return null;
  }
}

export function loadOffset(): GaugeOffset {
  try {
    return parseOffset(localStorage.getItem(GAUGE_OFFSET_KEY));
  } catch {
    return ORIGIN;
  }
}

export function saveOffset(o: GaugeOffset): void {
  try {
    // The default spot is stored as nothing at all.
    if (o.dx === 0 && o.dy === 0) localStorage.removeItem(GAUGE_OFFSET_KEY);
    else localStorage.setItem(GAUGE_OFFSET_KEY, serializeOffset(o));
  } catch {
    // Storage full or blocked: the position just won't be remembered.
  }
}
