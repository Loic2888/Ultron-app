import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
} from 'react';

import { fetchUsage, refreshUsage } from '../../lib/journalApi';
import { formatReset, toneForPct, usageFromSaved, type PlanWindow } from '../../lib/planUsage';
import { useAppStore } from '../../lib/store';
import { MetalGauge } from '../futuristic/MetalGauge';
import {
  ORIGIN,
  RIGHT_GAP,
  clampOffset,
  dragOffset,
  loadOffset,
  nudgeOffset,
  saveOffset,
  type GaugeBounds,
  type GaugeOffset,
} from './gaugePosition';

function Dial({ label, win }: { label: string; win: PlanWindow | null }) {
  const pct = win?.pct ?? null;
  return (
    <div
      className="pointer-events-auto"
      title={win ? `${Math.round(win.pct)}% used, ${formatReset(win.resetsAt)}` : `${label}: no data yet`}
    >
      <MetalGauge
        label={label}
        tone={toneForPct(pct)}
        value={pct ?? 0}
        max={100}
        display={pct === null ? '--' : `${Math.round(pct)}%`}
        size={104}
      />
    </div>
  );
}

/**
 * Subscription limits, floating over the chat and terminal (no background):
 * the 5-hour session and the 7-day window, as a percentage of what is used.
 * They can be moved by their grip, so they never have to hide the chat text.
 */
export function TokenGauges() {
  const usage = useAppStore((s) => s.planUsage);
  // Show the usage right away: first what the server last saw, then a fresh
  // reading (one tiny request, at most every 10 minutes server-side).
  useEffect(() => {
    let alive = true;
    const apply = (saved: { windows: unknown } | null) => {
      const next = saved ? usageFromSaved(saved.windows) : null;
      if (alive && next) useAppStore.getState().setPlanUsage(next);
    };
    fetchUsage().then(apply).catch(() => undefined);
    refreshUsage().then(apply).catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);
  // `stored` is what the user chose; `offset` is what is shown, which is the
  // same unless the window got too small, so a big window brings it back.
  const [stored, setStored] = useState<GaugeOffset>(loadOffset);
  const [bounds, setBounds] = useState<GaugeBounds | null>(null);
  const asideRef = useRef<HTMLElement>(null);
  const offset = bounds ? clampOffset(stored, bounds) : stored;
  const drag = useRef<{ start: { x: number; y: number }; from: GaugeOffset } | null>(null);
  const shown = useRef(offset);
  shown.current = offset;
  const boundsRef = useRef(bounds);
  boundsRef.current = bounds;

  useLayoutEffect(() => {
    const measure = () => {
      const el = asideRef.current;
      const area = el?.offsetParent as HTMLElement | null;
      if (!el || !area) return;
      const next = { vw: area.clientWidth, vh: area.clientHeight, w: el.offsetWidth, h: el.offsetHeight };
      setBounds((prev) =>
        prev && prev.vw === next.vw && prev.vh === next.vh && prev.w === next.w && prev.h === next.h ? prev : next,
      );
    };
    measure();
    window.addEventListener('resize', measure);
    return () => window.removeEventListener('resize', measure);
  }, []);

  const keep = (o: GaugeOffset) => (boundsRef.current ? clampOffset(o, boundsRef.current) : o);
  const commit = (o: GaugeOffset) => {
    setStored(o);
    saveOffset(o);
  };

  const onDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { start: { x: e.clientX, y: e.clientY }, from: shown.current };
  };
  const onMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (d) setStored(keep(dragOffset(d.from, d.start, { x: e.clientX, y: e.clientY })));
  };
  const onUp = () => {
    if (!drag.current) return;
    drag.current = null;
    commit(shown.current);
  };
  const onKey = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'Home') {
      e.preventDefault();
      commit(ORIGIN);
      return;
    }
    const next = nudgeOffset(shown.current, e.key, e.shiftKey);
    if (!next) return;
    e.preventDefault();
    commit(keep(next));
  };

  return (
    <aside
      ref={asideRef}
      className="absolute flex flex-col items-center pointer-events-none z-30"
      style={{
        right: RIGHT_GAP,
        top: '50%',
        transform: `translate(${offset.dx}px, calc(-50% + ${offset.dy}px))`,
      }}
      aria-label="Subscription usage"
    >
      <div
        className="pointer-events-auto cursor-grab active:cursor-grabbing select-none flex items-center justify-center rounded focus-visible:outline focus-visible:outline-1 focus-visible:outline-white/50"
        style={{ touchAction: 'none', width: 56, height: 16 }}
        title="Drag to move · arrow keys move (Shift: faster) · double-click or Home to reset"
        role="button"
        tabIndex={0}
        aria-label="Move the usage gauges: arrow keys to move, Home to reset"
        data-testid="gauges-grip"
        onPointerDown={onDown}
        onPointerMove={onMove}
        onPointerUp={onUp}
        onPointerCancel={onUp}
        onDoubleClick={() => commit(ORIGIN)}
        onKeyDown={onKey}
      >
        <span aria-hidden="true" className="block rounded-full" style={{ width: 28, height: 4, background: 'rgba(255,255,255,0.28)' }} />
      </div>
      <Dial label="Session 5h" win={usage?.fiveHour ?? null} />
      <Dial label="Weekly 7d" win={usage?.sevenDay ?? null} />
    </aside>
  );
}
