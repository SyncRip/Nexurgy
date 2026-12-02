// @vitest-environment jsdom
// The pinned deliverable panel renders only on desktop widths, so its in-view hook must mount with it:
// a section first rendered narrow (or narrowed and widened again) still shows the panel once it is seen.
import { act, render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { I18nProvider } from '../../i18n/I18nProvider';
import { TeamFlowSection } from './TeamFlowSection';

/** IntersectionObserver stand-in: tests decide when an element enters the viewport. */
class FakeIntersectionObserver {
  static live = new Set<FakeIntersectionObserver>();
  readonly els = new Set<Element>();
  constructor(private readonly cb: IntersectionObserverCallback) {
    FakeIntersectionObserver.live.add(this);
  }
  observe(el: Element) {
    this.els.add(el);
  }
  unobserve(el: Element) {
    this.els.delete(el);
  }
  disconnect() {
    this.els.clear();
    FakeIntersectionObserver.live.delete(this);
  }
  takeRecords() {
    return [];
  }
  enter(el: Element) {
    const entry = { target: el, isIntersecting: true, intersectionRatio: 1 } as unknown as IntersectionObserverEntry;
    this.cb([entry], this as unknown as IntersectionObserver);
  }
}

/** Scrolls `el` into view for every observer currently watching it. */
function enter(el: Element) {
  act(() => {
    for (const io of [...FakeIntersectionObserver.live]) if (io.els.has(el)) io.enter(el);
  });
}

// `(max-width: 1023px)` follows `narrow`; flipping it fires `change` like a window resize.
let narrow = true;
const listeners = new Set<() => void>();
const originalMatchMedia = window.matchMedia;

function setNarrow(v: boolean) {
  act(() => {
    narrow = v;
    listeners.forEach((f) => f());
  });
}

beforeEach(() => {
  narrow = true;
  listeners.clear();
  FakeIntersectionObserver.live.clear();
  vi.stubGlobal('IntersectionObserver', FakeIntersectionObserver);
  window.matchMedia = vi.fn((query: string) => ({
    get matches() {
      return query.includes('max-width: 1023px') ? narrow : false;
    },
    media: query,
    onchange: null,
    addEventListener: (_: string, f: () => void) => listeners.add(f),
    removeEventListener: (_: string, f: () => void) => listeners.delete(f),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })) as unknown as typeof window.matchMedia;
});

afterEach(() => {
  window.matchMedia = originalMatchMedia;
  vi.unstubAllGlobals();
});

const renderSection = () =>
  render(
    <MemoryRouter>
      <I18nProvider>
        <TeamFlowSection />
      </I18nProvider>
    </MemoryRouter>,
  );

describe('TeamFlowSection pinned deliverable', () => {
  it('shows the pinned deliverable after a section that mounted narrow is widened', () => {
    const { container } = renderSection();
    expect(container.querySelector('.pipe-stage')).toBeNull();

    setNarrow(false);
    const stage = container.querySelector('.pipe-stage');
    expect(stage).not.toBeNull();
    expect(stage!.querySelector('.pipe-artifact')).toBeNull();

    enter(stage!);
    expect(stage!.querySelector('.pipe-artifact[data-stage="brief"]')).not.toBeNull();
    // The active employee is shown at work in both the panel and its step marker.
    expect(stage!.querySelector('.flow-status')?.getAttribute('data-state')).toBe('working');
    expect(container.querySelector('.pipe-step[data-active] .pipe-step-marker .agent-mark[data-working]')).not.toBeNull();
  });

  it('shows the pinned deliverable after wide -> narrow -> wide before it was scrolled to', () => {
    narrow = false;
    const { container } = renderSection();
    expect(container.querySelector('.pipe-stage')).not.toBeNull();
    setNarrow(true);
    expect(container.querySelector('.pipe-stage')).toBeNull();
    setNarrow(false);

    const stage = container.querySelector('.pipe-stage')!;
    enter(stage);
    expect(stage.querySelector('.pipe-artifact[data-stage="brief"]')).not.toBeNull();
  });
});
