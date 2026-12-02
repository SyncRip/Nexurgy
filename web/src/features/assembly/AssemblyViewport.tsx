// React wrapper of AssemblyViewer: loads each unique definition's mesh_json once (existing part revision
// blobs) and places one mesh per leaf occurrence with its world transform, colored by the revision's
// resolved appearance (instances without one are labelled as display colors).
//
// 拆解视图 (view only: no request, no record changes) with 2 or more occurrences: a 拆解 toggle (40 / back to 0) and a
// range 0-100 (step 5). It starts at 0 and returns to 0 on a new scene revision. The camera is fitted to the union of
// the f = 0 and f = 1 boxes once per drag (its start) and on the button, never while dragging; back at 0 it is fitted
// to the assembled box. Contract: .trellis/spec/frontend/assistant-first-minutes.md.

import { Boxes, Focus, Grid3x3 } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import type { AssemblyAppearanceView } from '../../api/appearance';
import type { Scene } from '../../api/assemblies';
import { useI18n } from '../../i18n/I18nProvider';
import { useTheme } from '../../prefs/ThemeProvider';
import type { MeshDoc } from '../../three/viewer';
import { occurrencePaint, paints } from '../appearance/paint';
import { loadMeshDoc } from '../part/model/hooks';
import { AssemblyViewer } from './AssemblyViewer';
import { pathKey } from './model';

const VIEWS = ['iso', 'front', 'top', 'right'] as const;
/** The 拆解 button's position on the 0-100 range. */
const EXPLODE_BUTTON = 40;

export function AssemblyViewport({
  scene,
  appearance,
  selected,
  hidden,
  isolated,
  onPick,
}: {
  scene: Scene | undefined;
  /** The shown revision's resolved appearance; null when there is none to show (legacy display colors), undefined while loading. */
  appearance?: AssemblyAppearanceView | null;
  selected: string | null;
  hidden: ReadonlySet<string>;
  isolated: string | null;
  onPick: (key: string | null) => void;
}) {
  const { t } = useI18n();
  const { resolved } = useTheme();
  const host = useRef<HTMLDivElement>(null);
  const viewer = useRef<AssemblyViewer | null>(null);
  const [noGl, setNoGl] = useState(false);
  const [loading, setLoading] = useState(false);
  const [missing, setMissing] = useState(0);
  const [grid, setGrid] = useState(true);
  const [display, setDisplay] = useState<'shaded_edges' | 'shaded'>('shaded_edges');
  const pickRef = useRef(onPick);
  pickRef.current = onPick;
  const fitted = useRef<string | null>(null);
  const [explode, setExplode] = useState(0);
  const explodeRef = useRef(0);
  explodeRef.current = explode;
  const revision = scene?.revision_id ?? null;
  const [explodeRevision, setExplodeRevision] = useState(revision);
  if (revision !== explodeRevision) {
    // a new revision starts assembled
    setExplodeRevision(revision);
    setExplode(0);
  }
  /** True once the camera holds the union fit for the current drag or keyboard run (reset on release and blur). */
  const framed = useRef(false);
  const explodable = (scene?.occurrences.length ?? 0) >= 2;

  useEffect(() => {
    if (!host.current) return;
    let v: AssemblyViewer;
    try {
      v = new AssemblyViewer(host.current, { theme: resolved });
    } catch (e) {
      console.error(e);
      setNoGl(true);
      return;
    }
    v.onPick = (k) => pickRef.current(k);
    viewer.current = v;
    return () => {
      v.dispose();
      viewer.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => viewer.current?.setTheme(resolved), [resolved]);
  useEffect(() => viewer.current?.setGridVisible(grid), [grid]);
  useEffect(() => viewer.current?.setEdgesVisible(display === 'shaded_edges'), [display]);
  useEffect(() => viewer.current?.setAppearance(appearance ?? null), [appearance]);
  const legacy = useMemo(
    () => (appearance === undefined ? 0 : (scene?.occurrences ?? []).filter((o) => !paints(occurrencePaint(appearance, o.part_key, pathKey(o.path)))).length),
    [scene, appearance],
  );

  useEffect(() => {
    if (!scene) return;
    const ctrl = new AbortController();
    const docs = new Map<string, MeshDoc>();
    setLoading(true);
    (async () => {
      let miss = 0;
      await Promise.all(
        Object.entries(scene.definitions).map(async ([key, def]) => {
          if (!def.mesh_sha) {
            miss += 1;
            return;
          }
          try {
            docs.set(key, await loadMeshDoc(def.mesh_sha, ctrl.signal));
          } catch {
            miss += 1;
          }
        }),
      );
      if (ctrl.signal.aborted) return;
      setMissing(miss);
      setLoading(false);
      const fit = fitted.current !== scene.revision_id;
      viewer.current?.setOccurrences(
        docs,
        scene.occurrences.map((o) => ({ key: pathKey(o.path), partKey: o.part_key, world: o.world })),
        { fit, layout: scene },
      );
      if (fit) framed.current = false;
      fitted.current = scene.revision_id;
    })();
    return () => ctrl.abort();
  }, [scene]);

  useEffect(() => viewer.current?.setSelected(selected), [selected, scene]);
  useEffect(() => viewer.current?.setHidden(hidden), [hidden, scene]);
  useEffect(() => viewer.current?.setIsolated(isolated), [isolated, scene]);
  useEffect(() => viewer.current?.setExplode(explode / 100), [explode]);

  /** Every factor's box lies inside the union of the f = 0 and f = 1 boxes (each group's box is linear in f). */
  const frameExploded = () => {
    const v = viewer.current;
    const [assembled, full] = [v?.explodedBounds(0), v?.explodedBounds(1)];
    if (v && assembled && full) v.fitTo(assembled.union(full));
    framed.current = true;
  };
  const frameAssembled = () => {
    framed.current = false;
    const box = viewer.current?.explodedBounds(0);
    if (box) viewer.current?.fitTo(box);
  };
  const release = () => {
    framed.current = false;
    if (explodeRef.current === 0) frameAssembled();
  };
  const slideStart = () => {
    frameExploded();
    const end = () => {
      window.removeEventListener('pointerup', end);
      window.removeEventListener('pointercancel', end);
      release();
    };
    window.addEventListener('pointerup', end);
    window.addEventListener('pointercancel', end);
  };
  const slide = (value: number) => {
    if (!framed.current) frameExploded(); // keys: once per run (until blur or back at 0)
    explodeRef.current = value;
    setExplode(value);
  };
  const toggleExplode = () => {
    const next = explode > 0 ? 0 : EXPLODE_BUTTON;
    if (next) frameExploded();
    else frameAssembled();
    framed.current = false; // the next drag fits again
    explodeRef.current = next;
    setExplode(next);
  };

  return (
    <div className="asm-vw">
      <div className="asm-vw-host" ref={host} role="img" aria-label={t('asm.vw.label')} />
      {noGl && <div className="asm-vw-empty">{t('asm.vw.noWebgl')}</div>}
      {loading && (
        <div className="asm-vw-empty">
          <span className="spinner" aria-hidden /> {t('asm.vw.loading')}
        </div>
      )}
      <div className="asm-vw-toolbar" role="toolbar" aria-label={t('ws.vw.toolbar')}>
        <div className="seg" role="group" aria-label={t('ws.vw.views')}>
          {VIEWS.map((v) => (
            <button key={v} type="button" className="seg-btn" onClick={() => viewer.current?.setView(v)}>
              {t(`asm.vw.view.${v}`)}
            </button>
          ))}
        </div>
        <button type="button" className="btn sm icon" onClick={() => viewer.current?.fit()} aria-label={t('asm.vw.fit')} title={t('asm.vw.fit')}>
          <Focus />
        </button>
        <select className="select sm vw-display" value={display} onChange={(e) => setDisplay(e.target.value === 'shaded' ? 'shaded' : 'shaded_edges')} aria-label={t('ws.vw.display')}>
          <option value="shaded_edges">{t('ws.vw.display.shaded_edges')}</option>
          <option value="shaded">{t('ws.vw.display.shaded')}</option>
        </select>
        <button type="button" className={`btn sm icon ${grid ? 'active' : ''}`} aria-pressed={grid} onClick={() => setGrid((value) => !value)} title={t('ws.vw.grid')} aria-label={t('ws.vw.grid')}>
          <Grid3x3 />
        </button>
        {explodable && (
          <div className="asm-vw-explode">
            <button type="button" className={`btn sm ${explode > 0 ? 'active' : ''}`} aria-pressed={explode > 0} onClick={toggleExplode}
              title={t('asm.vw.explodeHint')} aria-label={t('asm.vw.explode')}>
              <Boxes aria-hidden /> <span className="asm-vw-explode-label">{t('asm.vw.explode')}</span>
            </button>
            <input type="range" className="asm-vw-explode-range" min={0} max={100} step={5} value={explode} aria-label={t('asm.vw.explodeAmount')}
              onPointerDown={slideStart} onChange={(e) => slide(Number(e.target.value))}
              onKeyUp={() => { if (framed.current && explodeRef.current === 0) frameAssembled(); }} onBlur={() => { framed.current = false; }} />
          </div>
        )}
      </div>
      {(missing > 0 || legacy > 0) && (
        <div className="asm-vw-note faint small">
          {missing > 0 && <div>{t('asm.vw.missing', { n: missing })}</div>}
          {legacy > 0 && <div>{t('look.vw.legacyInstances', { n: legacy })}</div>}
        </div>
      )}
    </div>
  );
}
