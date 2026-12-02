// @vitest-environment jsdom
// The homepage feature viewer without a WebGL context: the three.js scene and the sketch are stubbed, so the
// tests pin what FeatureView decides (sketch props across the fallback, theme re-tint, single dispose).
import { render, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DEFAULT_PARAMS } from '../../domain/bracket';
import { FeatureView } from './FeatureView';

const three = vi.hoisted(() => {
  class FakeScene {
    static made: FakeScene[] = [];
    setColors = vi.fn();
    setHighlight = vi.fn();
    setReducedMotion = vi.fn();
    dispose = vi.fn();
    constructor(
      readonly host: HTMLElement,
      readonly params: unknown,
      readonly opts: { reducedMotion: boolean; accent: string; edge: string },
    ) {
      FakeScene.made.push(this);
    }
  }
  return { webgl: true, FakeScene };
});
vi.mock('../../three/featureView', () => ({ webglAvailable: () => three.webgl, FeatureScene: three.FakeScene }));

const sketch = vi.hoisted(() => ({ animated: [] as (boolean | undefined)[] }));
vi.mock('./IsoSketch', async () => {
  const { createElement } = await import('react');
  return {
    IsoSketch: ({ animated }: { animated?: boolean }) => {
      sketch.animated.push(animated);
      return createElement('svg', { 'data-testid': 'iso-sketch' });
    },
  };
});

const LIGHT = { accent: '#bd4b0b', edge: '#606d7d' };
const DARK = { accent: '#ff9b59', edge: '#95a1b2' };
const root = document.documentElement;
let style: HTMLStyleElement;

beforeEach(() => {
  three.webgl = true;
  three.FakeScene.made = [];
  sketch.animated = [];
  style = document.createElement('style');
  style.textContent = `
    :root[data-theme='light'] { --accent: ${LIGHT.accent}; --text-3: ${LIGHT.edge}; }
    :root[data-theme='dark'] { --accent: ${DARK.accent}; --text-3: ${DARK.edge}; }`;
  document.head.append(style);
  root.dataset.theme = 'light';
});

afterEach(() => {
  style.remove();
  delete root.dataset.theme;
});

const view = (reduced: boolean) => render(<FeatureView p={DEFAULT_PARAMS} highlight={null} label="Sample bracket" reduced={reduced} />);

describe('FeatureView', () => {
  it('keeps the sketch drawing in when WebGL is unavailable', async () => {
    three.webgl = false;
    const { container, getByTestId } = view(false);
    await waitFor(() => expect(container.querySelector('.art-model-view')!.getAttribute('data-status')).toBe('fallback'));
    expect(getByTestId('iso-sketch')).toBeTruthy();
    // Dropping `animated` on fallback would strip motion's targets and freeze the draw-in part-way.
    expect(new Set(sketch.animated)).toEqual(new Set([true]));
  });

  it('re-tints the model when the theme changes and stops once unmounted', async () => {
    const { container, unmount } = view(true);
    await waitFor(() => expect(container.querySelector('.art-model-view')!.getAttribute('data-status')).toBe('ready'));
    const [scene] = three.FakeScene.made;
    expect(scene.opts).toMatchObject(LIGHT);

    root.dataset.theme = 'dark';
    await waitFor(() => expect(scene.setColors).toHaveBeenCalledWith(DARK));
    root.dataset.theme = 'light';
    await waitFor(() => expect(scene.setColors).toHaveBeenLastCalledWith(LIGHT));
    const calls = scene.setColors.mock.calls.length;

    unmount();
    expect(scene.dispose).toHaveBeenCalledTimes(1);
    root.dataset.theme = 'dark';
    await new Promise((r) => setTimeout(r, 0)); // MutationObserver callbacks would have run by now
    expect(scene.setColors).toHaveBeenCalledTimes(calls);
    expect(scene.dispose).toHaveBeenCalledTimes(1);
  });
});
