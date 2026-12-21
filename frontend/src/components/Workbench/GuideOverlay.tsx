import type { GuideView } from '../../lib/browserApi';
import { BUBBLE, overlayGeometry, type Size } from './browserModel';

/**
 * The guide drawn over the page: a ring on the element the window points at, and a
 * bubble with its sentence. Plain text only (never HTML). The ring lets clicks through
 * to the page; the bubble has its own buttons and keeps its clicks to itself.
 */
export function GuideOverlay({
  guide,
  frame,
  area,
  onDismiss,
  onNext,
}: {
  guide: GuideView;
  /** Size of the page (one picture pixel is one page pixel). */
  frame: Size;
  /** Size the picture is shown at. */
  area: Size;
  onDismiss: () => void;
  onNext: () => void;
}) {
  const geo = overlayGeometry(guide.rect, frame, area);
  if (!geo) return null;
  const { ring, bubble } = geo;
  const accent = 'var(--color-accent, #ef4444)';
  const last = guide.index + 1 >= guide.total;
  // The bubble never lets a click through to the page behind it.
  const keep = { onMouseDown: (e: React.MouseEvent) => e.stopPropagation(), onMouseUp: (e: React.MouseEvent) => e.stopPropagation() };
  return (
    <div className="absolute inset-0 pointer-events-none overflow-hidden" aria-live="polite">
      {!guide.offscreen && (
        <div
          data-testid="guide-ring"
          className="absolute animate-pulse"
          style={{
            left: ring.left,
            top: ring.top,
            width: ring.width,
            height: ring.height,
            border: `3px solid ${accent}`,
            borderRadius: guide.shape === 'box' ? 8 : '50%',
            boxShadow: `0 0 0 2px rgba(0,0,0,0.55), 0 0 14px ${accent}`,
          }}
        />
      )}
      {guide.shape === 'arrow' && !guide.offscreen && (
        <div
          aria-hidden
          className="absolute"
          style={{
            left: ring.left + ring.width / 2 - 9,
            top: bubble.placement === 'below' ? ring.top + ring.height : ring.top - 14,
            width: 0,
            height: 0,
            borderLeft: '9px solid transparent',
            borderRight: '9px solid transparent',
            ...(bubble.placement === 'below' ? { borderBottom: `14px solid ${accent}` } : { borderTop: `14px solid ${accent}` }),
          }}
        />
      )}
      <div
        role="status"
        className="absolute pointer-events-auto rounded-md px-3 py-2 text-xs flex flex-col gap-1.5"
        style={{
          left: bubble.left,
          top: guide.offscreen ? BUBBLE.margin : bubble.top,
          width: BUBBLE.width,
          background: '#0b0b0d',
          color: 'var(--color-text, #e5e5e5)',
          border: `1px solid ${accent}`,
          boxShadow: '0 4px 18px rgba(0,0,0,0.6)',
        }}
        {...keep}
      >
        {guide.offscreen && (
          <div style={{ color: 'var(--color-warning, #f59e0b)' }}>The highlighted element is out of view: scroll to find it.</div>
        )}
        <div style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{guide.text}</div>
        <div className="flex items-center gap-2 justify-end" style={{ color: 'var(--color-text-secondary)' }}>
          {guide.total > 1 && (
            <span className="mr-auto">
              Step {guide.index + 1} of {guide.total}
            </span>
          )}
          <button type="button" className="underline font-medium" onClick={onNext}>
            {last ? 'Done' : 'Next'}
          </button>
          <button type="button" className="underline" aria-label="Close the highlight" onClick={onDismiss}>
            Close
          </button>
        </div>
      </div>
    </div>
  );
}
