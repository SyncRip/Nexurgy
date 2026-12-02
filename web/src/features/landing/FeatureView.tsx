// React wrapper for the homepage feature viewer. Loads three.js on demand and falls back to the
// static isometric sketch while loading or when WebGL is unavailable.
import { useEffect, useRef, useState } from 'react';
import type { BracketParams, FeatureRef } from '../../domain/types';
import type { FeatureScene } from '../../three/featureView';
import { IsoSketch } from './IsoSketch';

/** The page accent and muted-text colours of the current theme, as the scene's highlight and edges. */
function themeColors(el: HTMLElement) {
  const css = getComputedStyle(el);
  return {
    accent: css.getPropertyValue('--accent').trim() || '#bd4b0b',
    edge: css.getPropertyValue('--text-3').trim() || '#6b7684',
  };
}

export function FeatureView({ p, highlight, label, reduced }: { p: BracketParams; highlight: FeatureRef | null; label: string; reduced: boolean }) {
  const hostRef = useRef<HTMLDivElement>(null);
  const sceneRef = useRef<FeatureScene | null>(null);
  const [status, setStatus] = useState<'loading' | 'ready' | 'fallback'>('loading');
  const initial = useRef({ p, reduced });

  useEffect(() => {
    let alive = true;
    let scene: FeatureScene | null = null;
    import('../../three/featureView')
      .then(({ FeatureScene, webglAvailable }) => {
        const host = hostRef.current;
        if (!alive || !host) return;
        if (!webglAvailable()) return setStatus('fallback');
        try {
          scene = new FeatureScene(host, initial.current.p, { reducedMotion: initial.current.reduced, ...themeColors(host) });
          sceneRef.current = scene;
          setStatus('ready');
        } catch {
          setStatus('fallback');
        }
      })
      .catch(() => alive && setStatus('fallback'));
    return () => {
      alive = false;
      scene?.dispose();
      sceneRef.current = null;
    };
  }, []);

  useEffect(() => sceneRef.current?.setHighlight(highlight), [highlight, status]);
  useEffect(() => sceneRef.current?.setReducedMotion(reduced), [reduced, status]);

  // The theme toggle swaps the tokens on <html data-theme> (ThemeProvider writes it in an effect that runs
  // after this component's, so the context value alone would read the old tokens): re-tint when it changes.
  useEffect(() => {
    const host = hostRef.current;
    const scene = sceneRef.current;
    if (status !== 'ready' || !host || !scene) return;
    const mo = new MutationObserver(() => scene.setColors(themeColors(host)));
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    return () => mo.disconnect();
  }, [status]);

  return (
    <div className="art-model-view" role="img" aria-label={label} data-status={status}>
      <div className="art-model-canvas" ref={hostRef} />
      {/* `animated` stays fixed for the sketch's life: dropping it on fallback would freeze the draw-in part-way. */}
      {status !== 'ready' && <IsoSketch p={p} label={label} animated={!reduced} />}
    </div>
  );
}
