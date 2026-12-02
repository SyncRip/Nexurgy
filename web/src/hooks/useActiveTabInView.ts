import { useLayoutEffect, useRef } from 'react';

/**
 * A page tab bar (`.tabs`) scrolls sideways in its own box, so a narrow screen cuts its last tabs off. Attach the returned
 * ref to the bar: on mount and whenever `active` changes (pass a key that changes with the active tab and with the list of
 * tabs), the bar, never the page, scrolls just enough to show its active tab (`aria-current="page"` or `.tab.active`)
 * whole. A bar that fits, or an active tab already in view, does not move.
 */
export function useActiveTabInView<T extends HTMLElement = HTMLElement>(active: unknown) {
  const ref = useRef<T>(null);
  useLayoutEffect(() => {
    const bar = ref.current;
    const tab = bar?.querySelector<HTMLElement>('[aria-current="page"], .tab.active');
    if (!bar || !tab) return;
    const box = bar.getBoundingClientRect();
    const at = tab.getBoundingClientRect();
    if (at.left < box.left) bar.scrollLeft -= box.left - at.left;
    else if (at.right > box.right) bar.scrollLeft += Math.min(at.right - box.right, at.left - box.left);
  }, [active]);
  return ref;
}
