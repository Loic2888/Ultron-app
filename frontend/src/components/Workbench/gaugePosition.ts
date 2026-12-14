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

export function loadOffset(): GaugeOffset {
  try {
    return parseOffset(localStorage.getItem(GAUGE_OFFSET_KEY));
  } catch {
    return ORIGIN;
  }
}

export function saveOffset(o: GaugeOffset): void {
  try {
    localStorage.setItem(GAUGE_OFFSET_KEY, serializeOffset(o));
  } catch {
    // Storage full or blocked: the position just won't be remembered.
  }
}
