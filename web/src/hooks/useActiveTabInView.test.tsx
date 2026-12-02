// @vitest-environment jsdom
import { render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useActiveTabInView } from './useActiveTabInView';

/** A bar 0-351 px wide holding three tabs at the given boxes; the second one is active. jsdom has no layout, so the boxes
 * are stubbed; `scrollLeft` is a plain stored number there. */
function Bar({ active, boxes }: { active: string; boxes: Record<string, [number, number]> }) {
  const ref = useActiveTabInView<HTMLElement>(active);
  return (
    <nav ref={ref} className="tabs" data-box="0,351">
      {Object.entries(boxes).map(([id, [l, r]]) => (
        <a key={id} className={`tab ${id === active ? 'active' : ''}`} aria-current={id === active ? 'page' : undefined} data-box={`${l},${r}`}>{id}</a>
      ))}
    </nav>
  );
}

const stubBoxes = () => vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
  const [left, right] = (this.dataset.box ?? '0,0').split(',').map(Number);
  return { left, right, top: 0, bottom: 40, width: right - left, height: 40, x: left, y: 0, toJSON: () => ({}) } as DOMRect;
});

afterEach(() => vi.restoreAllMocks());

describe('useActiveTabInView', () => {
  it('scrolls the bar so an active tab cut off at the right edge shows whole', () => {
    stubBoxes();
    const { container } = render(<Bar active="evaluation" boxes={{ personal: [0, 100], evaluation: [330, 420] }} />);
    expect((container.querySelector('nav') as HTMLElement).scrollLeft).toBe(69);
  });

  it('scrolls back for an active tab left of the visible part, and leaves a tab already in view alone', () => {
    stubBoxes();
    const { container, rerender } = render(<Bar active="personal" boxes={{ personal: [-40, 60], evaluation: [200, 300] }} />);
    const nav = container.querySelector('nav') as HTMLElement;
    nav.scrollLeft = 100;
    rerender(<Bar active="evaluation" boxes={{ personal: [-40, 60], evaluation: [200, 300] }} />);
    expect(nav.scrollLeft).toBe(100); // in view: unchanged
    rerender(<Bar active="personal" boxes={{ personal: [-40, 60], evaluation: [200, 300] }} />);
    expect(nav.scrollLeft).toBe(60);
  });
});
