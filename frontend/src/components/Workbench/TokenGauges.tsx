import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react';

import { fetchUsage, refreshUsage } from '../../lib/journalApi';
import { formatReset, toneForPct, usageFromSaved, type PlanWindow } from '../../lib/planUsage';
import { useAppStore } from '../../lib/store';
import { MetalGauge } from '../futuristic/MetalGauge';
import { dragOffset, loadOffset, saveOffset, type GaugeOffset } from './gaugePosition';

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
  const [offset, setOffset] = useState<GaugeOffset>(loadOffset);
  const drag = useRef<{ start: { x: number; y: number }; from: GaugeOffset } | null>(null);
  const latest = useRef(offset);
  latest.current = offset;

  const onDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { start: { x: e.clientX, y: e.clientY }, from: latest.current };
  };
  const onMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (d) setOffset(dragOffset(d.from, d.start, { x: e.clientX, y: e.clientY }));
  };
  const onUp = () => {
    if (!drag.current) return;
    drag.current = null;
    saveOffset(latest.current);
  };

  return (
    <aside
      className="absolute flex flex-col items-center pointer-events-none z-30"
      style={{
        right: 10,
        top: '50%',
        transform: `translate(${offset.dx}px, calc(-50% + ${offset.dy}px))`,
      }}
      aria-label="Subscription usage"
    >
      <div
        className="pointer-events-auto cursor-grab active:cursor-grabbing select-none flex items-center justify-center"
        style={{ touchAction: 'none', width: 56, height: 16 }}
        title="Drag to move"
        data-testid="gauges-grip"
        onPointerDown={onDown}
        onPointerMove={onMove}
        onPointerUp={onUp}
        onPointerCancel={onUp}
      >
        <span aria-hidden="true" className="block rounded-full" style={{ width: 28, height: 4, background: 'rgba(255,255,255,0.28)' }} />
      </div>
      <Dial label="Session 5h" win={usage?.fiveHour ?? null} />
      <Dial label="Weekly 7d" win={usage?.sevenDay ?? null} />
    </aside>
  );
}
