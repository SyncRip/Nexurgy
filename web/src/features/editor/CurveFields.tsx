// Editor of one polynomial curve segment (degree, control points, knots) in plane coordinates (u, v) or in space
// (x, y, z), and the outline preview of a sketch. Degrees and point counts come from the surface profile. Nothing is
// corrected behind the user's back: adding or removing a point, or changing a B-spline's degree, leaves the knots as
// typed (the check names how many are needed) until "Uniform clamped" writes new ones.

import { Plus, Wand2, X } from 'lucide-react';
import { useEffect, useId, useState } from 'react';
import type { CurveSegment, SketchLoop } from '../../api/geometry';
import type { SurfaceProfile } from '../../api/surface';
import type { Vec2, Vec3 } from '../../api/types';
import { useI18n } from '../../i18n/I18nProvider';
import { SelectField, VecField } from '../part/model/fields';
import { bezierWithDegree, uniformClampedKnots } from './curves';
import { isCurve, loopPolyline } from './geometry';

export type ErrFn = (field: string, exact?: boolean) => string | undefined;

const r3 = (v: number) => Math.round(v * 1000) / 1000 + 0;

/** Degrees the profile offers for this kind, plus the segment's own (never hidden, so it can be changed). */
function degreeOptions(kind: 'bezier' | 'bspline', current: number, profile: SurfaceProfile | null): number[] {
  const offered = (kind === 'bezier' ? profile?.curves.bezier.degrees : profile?.curves.bspline.degrees) ?? [];
  return [...new Set([...offered, current])].sort((a, b) => a - b);
}

/** The curve kinds a new segment may take: those with at least one offered degree. */
export const curveKinds = (profile: SurfaceProfile): ('bezier' | 'bspline')[] =>
  (['bezier', 'bspline'] as const).filter((k) => (k === 'bezier' ? profile.curves.bezier.degrees : profile.curves.bspline.degrees).length > 0);

/** The degree a new curve of `kind` starts with: cubic when offered, else the highest offered. */
function newCurveDegree(kind: 'bezier' | 'bspline', profile: SurfaceProfile): number {
  const offered = kind === 'bezier' ? profile.curves.bezier.degrees : profile.curves.bspline.degrees;
  return offered.includes(3) ? 3 : Math.max(...offered);
}

/** A straight curve of `kind` from `from` to `to` (control points along the chord), ready to be pulled into shape. */
export function newCurve<V extends Vec2 | Vec3>(kind: 'bezier' | 'bspline', from: V, to: V, profile: SurfaceProfile): CurveSegment<V> {
  const degree = newCurveDegree(kind, profile);
  const lerp = (s: number) => from.map((c, i) => r3(c + s * (to[i] - c))) as V;
  if (kind === 'bezier') return { kind, degree, ctrl: Array.from({ length: degree - 1 }, (_, i) => lerp((i + 1) / degree)), to };
  const poles = Math.max(degree + 1, profile.curves.bspline.points[0]);
  return { kind, degree, ctrl: Array.from({ length: poles - 2 }, (_, i) => lerp((i + 1) / (poles - 1))), to, knots: uniformClampedKnots(degree, poles) };
}

/** The knots exactly as stored (String round-trips a number), so an edit of one knot writes the others back unchanged. */
const fmtKnots = (k: readonly number[]) => k.map(String).join(', ');

function parseKnots(text: string): number[] | null {
  const parts = text.split(/[\s,;]+/).filter(Boolean);
  const nums = parts.map(Number);
  return parts.length && nums.every((x) => Number.isFinite(x)) ? nums : null;
}

function KnotsField({ value, onChange, error, hint }: { value: number[]; onChange: (k: number[]) => void; error?: string; hint: string }) {
  const { t } = useI18n();
  const id = useId();
  const [text, setText] = useState(fmtKnots(value));
  const [bad, setBad] = useState(false);
  useEffect(() => {
    const parsed = parseKnots(text);
    if (!parsed || fmtKnots(parsed) !== fmtKnots(value)) {
      setText(fmtKnots(value));
      setBad(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);
  const shown = bad ? t('surf.v.knotsText') : error;
  return (
    <div className={`ws-f ${shown ? 'has-error' : ''}`}>
      <label htmlFor={id}>{t('surf.seg.knots')}</label>
      <input
        id={id}
        className="input sm ws-num"
        type="text"
        inputMode="decimal"
        autoComplete="off"
        spellCheck={false}
        value={text}
        placeholder={t('surf.seg.knotsText')}
        aria-invalid={!!shown || undefined}
        aria-describedby={`${id}-h`}
        onChange={(e) => {
          setText(e.target.value);
          const k = parseKnots(e.target.value);
          setBad(!k);
          if (k) onChange(k);
        }}
      />
      <span className={shown ? 'ws-f-err' : 'ws-f-hint'} id={`${id}-h`}>
        {shown ?? hint}
      </span>
    </div>
  );
}

/** Degree, control points and (B-spline) knots of one curve segment; `field` is the segment's field path. The segment's
 * end point ("To") is edited by the loop / path editor around it. */
export function CurveFields<V extends Vec2 | Vec3>({ seg, from, axes, field, err, onChange, profile }: {
  seg: CurveSegment<V>;
  from: V;
  axes: string[];
  field: string;
  err: ErrFn;
  onChange: (s: CurveSegment<V>, key?: string) => void;
  profile: SurfaceProfile | null;
}) {
  const { t } = useI18n();
  const poles = seg.ctrl.length + 2;
  const range = profile?.curves.bspline.points;
  const spline = seg.kind === 'bspline';
  const setCtrl = (ctrl: V[], key?: string) => onChange({ ...seg, ctrl }, key);
  const prev = seg.ctrl.length ? seg.ctrl[seg.ctrl.length - 1] : from;
  return (
    <>
      <SelectField<string>
        label={t('surf.seg.degree')}
        value={String(seg.degree)}
        options={degreeOptions(seg.kind, seg.degree, profile).map((d) => ({ value: String(d), label: String(d) }))}
        onChange={(v) => {
          const degree = Number(v);
          onChange(seg.kind === 'bezier' ? { ...seg, degree, ctrl: bezierWithDegree(from, seg, degree) } : { ...seg, degree });
        }}
        error={err(`${field}.degree`)}
      />
      <div className={`ws-f ${err(`${field}.ctrl`) ? 'has-error' : ''}`}>
        <span className="ws-f-label">{t('surf.seg.ctrl')}</span>
        <div className="ws-poly">
          {seg.ctrl.map((pt, j) => (
            <div className="ws-poly-row" key={j}>
              <span className="faint mono small">{j + 1}</span>
              <VecField label={t('surf.seg.point', { n: j + 1 })} axes={axes} value={pt} onChange={(v) => setCtrl(seg.ctrl.map((q, k) => (k === j ? (v as V) : q)), `${field}c${j}`)} />
              {spline ? (
                <button
                  type="button"
                  className="btn sm icon ghost"
                  disabled={poles <= Math.max(seg.degree + 1, range?.[0] ?? 0)}
                  onClick={() => setCtrl(seg.ctrl.filter((_, k) => k !== j))}
                  aria-label={t('surf.seg.removePoint', { n: j + 1 })}
                  title={t('surf.seg.removePoint', { n: j + 1 })}
                >
                  <X />
                </button>
              ) : (
                <span />
              )}
            </div>
          ))}
          {spline && (
            <button
              type="button"
              className="btn sm"
              disabled={!!range && poles >= range[1]}
              onClick={() => setCtrl([...seg.ctrl, prev.map((c, i) => r3((c + seg.to[i]) / 2)) as V])}
            >
              <Plus /> {t('surf.seg.addPoint')}
            </button>
          )}
        </div>
        {err(`${field}.ctrl`) ? <span className="ws-f-err">{err(`${field}.ctrl`)}</span> : <span className="ws-f-hint">{t('surf.seg.hint')}</span>}
      </div>
      {seg.kind === 'bspline' && (
        <div className="ws-geo-knots">
          <KnotsField
            value={seg.knots}
            onChange={(knots) => onChange({ ...seg, knots }, `${field}k`)}
            error={err(`${field}.knots`)}
            hint={t('surf.seg.knotsHint', { need: poles + seg.degree + 1, poles, degree: seg.degree })}
          />
          <button type="button" className="btn sm" onClick={() => onChange({ ...seg, knots: uniformClampedKnots(seg.degree, poles) })} title={t('surf.seg.knotsFillHint')}>
            <Wand2 /> {t('surf.seg.knotsFill')}
          </button>
        </div>
      )}
    </>
  );
}

const extent = (pts: readonly (readonly number[])[]) => {
  const fin = pts.filter((p) => p.every(Number.isFinite));
  if (!fin.length) return null;
  const [xs, ys] = [fin.map((p) => p[0]), fin.map((p) => p[1])];
  return { x0: Math.min(...xs), x1: Math.max(...xs), y0: Math.min(...ys), y1: Math.max(...ys) };
};

/** The loops of a sketch drawn to scale (v up): curves flattened, their control polygons dashed, the start marked. The
 * view fits what is drawn (arcs and curves as sampled, control polygons); a curve lies within its control points, so
 * they set the flattening tolerance. */
export function OutlinePreview({ loops }: { loops: SketchLoop[] }) {
  const { t } = useI18n();
  const ctrl = loops.map((l) => {
    let cur: Vec2 = l.start;
    return l.segments.map((s) => {
      const poly = isCurve(s) ? [cur, ...s.ctrl, s.to] : null;
      cur = s.to;
      return poly;
    });
  });
  const known = extent(loops.flatMap((l) => [l.start, ...l.segments.flatMap((s) => (isCurve(s) ? [...s.ctrl, s.to] : [s.to]))]));
  if (!known) return null;
  const eps = Math.max(known.x1 - known.x0, known.y1 - known.y0, 1e-3) * 1e-3;
  const outlines = loops.map((l) => loopPolyline(l, eps));
  const box = extent([...outlines.flat(), ...ctrl.flat().flatMap((p) => p ?? [])])!;
  const size = Math.max(box.x1 - box.x0, box.y1 - box.y0, 1e-3);
  const pad = size * 0.08;
  const path = (p: readonly (readonly number[])[]) => p.map((q, i) => `${i ? 'L' : 'M'}${r3(q[0])} ${r3(-q[1])}`).join(' ');
  return (
    <svg className="ws-geo-preview" viewBox={`${r3(box.x0 - pad)} ${r3(-box.y1 - pad)} ${r3(box.x1 - box.x0 + 2 * pad)} ${r3(box.y1 - box.y0 + 2 * pad)}`} role="img" aria-label={t('surf.preview')}>
      {loops.map((l, i) => (
        <g key={i}>
          {ctrl[i].map((poly, j) => poly && <path key={j} className="ctrl" d={path(poly)} vectorEffect="non-scaling-stroke" />)}
          <path className="outline" d={path(outlines[i])} vectorEffect="non-scaling-stroke" />
          <circle className="start" cx={l.start[0]} cy={-l.start[1]} r={size * 0.015} />
        </g>
      ))}
    </svg>
  );
}
