// A thin draggable edge that resizes a panel by writing one CSS length variable
// on an ancestor — the layout stays declarative (grid tracks read the var), JS
// only writes a number. Uses Pointer Capture so the drag needs no document-level
// listeners and cleans itself up when the element unmounts. Honours keyboard
// (←/→, Home resets) and persists the width.

import { useCallback, useEffect, useRef } from 'react';

export interface ResizeHandleProps {
  /** CSS variable to drive, e.g. "--dock-w". */
  varName: string;
  /** Ancestor the variable is written on (closest match from the handle). */
  targetSelector: string;
  /** Which edge the handle sits on — decides how pointer X maps to width. */
  edge: 'left' | 'right';
  min: number;
  max: number;
  /**
   * Keep the max responsive to the viewport: the effective cap becomes
   * min(max, window.innerWidth - maxReserve), never below `min`. Reserves room
   * for the rail and the central content so the panel grows on wide screens
   * without ever squeezing the middle column. Omit for a fixed max.
   */
  maxReserve?: number;
  /** Default width, used on mount when nothing is stored and on reset. */
  defaultSize: number;
  /** localStorage key for persistence; omit to not persist. */
  storageKey?: string;
  /** Accessible label for the separator. */
  label: string;
  className?: string;
  /**
   * Called with the clamped width whenever it changes (drag, keyboard, reset).
   * Lets a parent mirror the size into state — e.g. switch the rail to its
   * compact layout once it is dragged below a threshold.
   */
  onResize?: (px: number) => void;
  /**
   * Controlled width. When provided, changing it applies that width (e.g. a
   * button toggling the rail between compact and default). Drag/keyboard still
   * work and report back through `onResize`.
   */
  size?: number;
}

const clamp = (n: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, n));

export function ResizeHandle({ varName, targetSelector, edge, min, max, maxReserve, defaultSize, storageKey, label, className = '', onResize, size: controlled }: ResizeHandleProps) {
  const ref = useRef<HTMLButtonElement>(null);
  const target = useRef<HTMLElement | null>(null);
  const size = useRef(defaultSize);
  // The width the user asked for, before the viewport cap. Kept so widening the
  // window restores the panel instead of pinning it to a shrunken value.
  const desired = useRef(defaultSize);
  // Keep the latest callback without re-subscribing effects on every render.
  const onResizeRef = useRef(onResize);
  onResizeRef.current = onResize;

  // Viewport-aware upper bound: shrink `max` to leave `maxReserve` px for the
  // rest of the layout, but never below `min`.
  const effectiveMax = useCallback(
    () => (maxReserve == null ? max : Math.max(min, Math.min(max, window.innerWidth - maxReserve))),
    [max, min, maxReserve],
  );

  // Resolve the ancestor once and apply the stored (or default) width on mount.
  useEffect(() => {
    const el = ref.current?.closest<HTMLElement>(targetSelector) ?? null;
    target.current = el;
    if (!el) return;
    const stored = storageKey ? Number(localStorage.getItem(storageKey)) : NaN;
    desired.current = Number.isFinite(stored) && stored > 0 ? stored : defaultSize;
    size.current = clamp(desired.current, min, effectiveMax());
    el.style.setProperty(varName, `${size.current}px`);
    onResizeRef.current?.(size.current);
  }, [targetSelector, varName, storageKey, defaultSize, min, effectiveMax]);

  const apply = useCallback(
    (px: number, persist = false) => {
      const el = target.current;
      if (!el) return;
      desired.current = px;
      size.current = clamp(px, min, effectiveMax());
      el.style.setProperty(varName, `${size.current}px`);
      onResizeRef.current?.(size.current);
      if (persist && storageKey) localStorage.setItem(storageKey, String(Math.round(size.current)));
    },
    [varName, min, effectiveMax, storageKey],
  );

  // Apply an externally controlled width (e.g. the rail's collapse/restore
  // button). Skip when it already matches to avoid clobbering an active drag.
  useEffect(() => {
    if (controlled == null) return;
    if (Math.round(controlled) === Math.round(size.current)) return;
    apply(controlled, true);
  }, [controlled, apply]);

  // Re-clamp against the viewport when it changes so a resized window neither
  // overflows the layout nor stays stuck narrow after being widened.
  useEffect(() => {
    if (maxReserve == null) return;
    const onResize = () => {
      const el = target.current;
      if (!el) return;
      size.current = clamp(desired.current, min, effectiveMax());
      el.style.setProperty(varName, `${size.current}px`);
    };
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, [varName, min, effectiveMax, maxReserve]);

  const onPointerDown = useCallback(
    (e: React.PointerEvent<HTMLButtonElement>) => {
      const el = target.current;
      if (!el || e.button !== 0) return;
      e.preventDefault();
      // Capture the node now: React pools the synthetic event, so currentTarget
      // is unreliable inside the async pointermove / pointerup callbacks.
      const handle = e.currentTarget;
      const pointerId = e.pointerId;
      handle.setPointerCapture(pointerId);
      const rect = el.getBoundingClientRect();
      // Suppress text selection while dragging across the page.
      const prevUserSelect = document.body.style.userSelect;
      document.body.style.userSelect = 'none';
      const move = (ev: PointerEvent) => {
        // Right-edge dock grows as the pointer moves left: width = right - x.
        const next = edge === 'left' ? rect.right - ev.clientX : ev.clientX - rect.left;
        apply(next);
      };
      const up = () => {
        handle.releasePointerCapture(pointerId);
        handle.removeEventListener('pointermove', move);
        handle.removeEventListener('pointerup', up);
        document.body.style.userSelect = prevUserSelect;
        apply(size.current, true);
      };
      handle.addEventListener('pointermove', move);
      handle.addEventListener('pointerup', up);
    },
    [apply, edge],
  );

  const onKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      const step = e.shiftKey ? 48 : 16;
      // Toward the content (shrink) vs away (grow) depends on which edge we are.
      const grow = edge === 'left' ? 'ArrowLeft' : 'ArrowRight';
      const shrink = edge === 'left' ? 'ArrowRight' : 'ArrowLeft';
      if (e.key === grow) { e.preventDefault(); apply(size.current + step, true); }
      else if (e.key === shrink) { e.preventDefault(); apply(size.current - step, true); }
      else if (e.key === 'Home') { e.preventDefault(); apply(defaultSize, true); }
    },
    [apply, edge, defaultSize],
  );

  return (
    <button
      ref={ref}
      type="button"
      className={`resize-handle resize-${edge} ${className}`.trim()}
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      onPointerDown={onPointerDown}
      onKeyDown={onKeyDown}
      onDoubleClick={() => apply(defaultSize, true)}
    />
  );
}
