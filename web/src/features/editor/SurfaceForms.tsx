// Parameter forms of the surface profile bodies: the loft and the surface loft (sections added as a moved copy of the
// last, removed and reordered, each with its plane and outline; ruled; section pairing) and the space sweep (3D path of
// lines and curves, frame law, its direction, twist, section). Limits and the offered kinds come from the surface
// profile; a value already in the op is always shown and editable even when the profile does not offer it. Then the
// surface results (RC-02 support matrix): face, surface extrude / revolve, sew and thicken forms from the same editors;
// fill and remove faces read-only with the reason.

import { AlertTriangle, ArrowDown, ArrowUp, Plus, Wand2, X } from 'lucide-react';
import type { Datum, FaceOp, FillOp, LoftInterpolation, LoftOp, LoftSection, RemoveFacesOp, SewOp, SpaceFrame, SpacePath, SpaceSegment, SpaceSweepOp,
  SurfaceExtrudeOp, SurfaceLoftOp, SurfaceRevolveOp, ThickenOp } from '../../api/geometry';
import { surfaceEnabled, useSurfaceProfile } from '../../api/surface';
import type { ModelOp, Vec3 } from '../../api/types';
import { useI18n } from '../../i18n/I18nProvider';
import { CheckField, NumField, SelectField, VecField } from '../part/model/fields';
import { opSummary, profileText } from '../part/model/opText';
import { curveKinds, CurveFields, newCurve } from './CurveFields';
import { endTangents, segmentCurve } from './curves';
import { Placement, ProfileEditor, RevolveFrame, WorkplaneFields, type ErrFn, type SetFn } from './GeometryForms';
import { addLoftSection, closedSketch, moveLoftSection, removeLoftSection } from './geometry';
import { PROFILE_KINDS, round } from './ops';

interface FormProps<T> {
  op: T;
  set: SetFn;
  err: ErrFn;
}

// A loft or space sweep section is one outline: no ring, and sketches without inner loops (the server's rule); a surface
// loft's section may also be an exact ellipse.
const LOFT_KINDS = ['rect', 'circle', 'polygon', 'sketch'] as const;
const SURFACE_LOFT_KINDS = [...LOFT_KINDS, 'ellipse'] as const;
const SWEEP_KINDS = PROFILE_KINDS.filter((k) => k !== 'ring');

type Lofted = LoftOp | SurfaceLoftOp;

export function LoftFields({ op, set, err }: FormProps<Lofted>) {
  const { t } = useI18n();
  const { profile } = useSurfaceProfile();
  const range = profile?.loft.sections;
  const n = op.sections.length;
  const bounded = op.interpolation === 'bounded_c1';
  const ordered = !bounded && op.pairing === 'ordered';
  const offerBounded = profile?.loft.interpolation?.includes('bounded_c1') || bounded;
  const offerOrdered = surfaceEnabled(profile) && profile.loft.pairing.includes('ordered');
  const snap = profile?.curves.closure_mm ?? 0;
  const kinds = op.type === 'surface_loft' ? SURFACE_LOFT_KINDS : LOFT_KINDS;
  const setLoft = (fn: (o: Lofted) => Lofted, key?: string) => set<Lofted>(fn, key);
  const setSection = (i: number, patch: Partial<LoftSection>, key?: string) => setLoft((o) => ({ ...o, sections: o.sections.map((s, j) => (j === i ? { ...s, ...patch } : s)) }), key);
  return (
    <>
      {op.sections.map((s, i) => {
        const f = `sections.${i}`;
        const problem = err(f);
        const origin = (s.plane.origin ?? [0, 0, 0]).map((c) => round(c)).join(', ');
        return (
          <div className="ws-loft-sec" key={i}>
            <div className="ws-loft-sec-h">
              <strong className="small">{t('surf.loft.section', { n: i + 1 })}</strong>
              <span className="mono small faint grow">
                {profileText(s.profile, t)} · ({origin})
              </span>
              {problem && <AlertTriangle className="ws-st err" aria-label={problem} />}
              <button type="button" className="btn sm icon ghost" disabled={i === 0} onClick={() => setLoft((o) => moveLoftSection(o, i, -1))} aria-label={t('surf.loft.up', { n: i + 1 })} title={t('surf.loft.up', { n: i + 1 })}>
                <ArrowUp />
              </button>
              <button type="button" className="btn sm icon ghost" disabled={i === n - 1} onClick={() => setLoft((o) => moveLoftSection(o, i, 1))} aria-label={t('surf.loft.down', { n: i + 1 })} title={t('surf.loft.down', { n: i + 1 })}>
                <ArrowDown />
              </button>
              <button type="button" className="btn sm icon ghost danger" disabled={n <= (range?.[0] ?? 2)} onClick={() => setLoft((o) => removeLoftSection(o, i))} aria-label={t('surf.loft.remove', { n: i + 1 })} title={t('surf.loft.remove', { n: i + 1 })}>
                <X />
              </button>
            </div>
            <details open={!!problem || i === n - 1}>
              <summary className="small">{t('surf.loft.edit')}</summary>
              <div className="ws-geo-loop">
                <WorkplaneFields wp={s.plane} prefix={`${f}.plane`} err={err} onChange={(w, key) => setSection(i, { plane: w }, key)} />
                <ProfileEditor profile={s.profile} kinds={kinds} allowHoles={false} field={`${f}.profile`} err={err} onChange={(p, key) => setSection(i, { profile: p as LoftSection['profile'] }, key)} />
              </div>
            </details>
          </div>
        );
      })}
      <button type="button" className="btn sm" disabled={!!range && n >= range[1]} onClick={() => setLoft(addLoftSection)} title={t('surf.loft.addHint')}>
        <Plus /> {t('surf.loft.add')}
      </button>
      {err('sections', true) && <span className="ws-f-err">{err('sections', true)}</span>}
      {offerBounded && (
        <SelectField<LoftInterpolation>
          label={t('surf.loft.interpolation')}
          value={op.interpolation ?? 'native'}
          options={[{ value: 'native', label: t('surf.loft.interpolation.native') }, { value: 'bounded_c1', label: t('surf.loft.interpolation.bounded') }]}
          onChange={(v) => setLoft((o) => {
            const out = { ...o };
            if (v === 'native') delete out.interpolation;
            else {
              out.interpolation = v;
              out.ruled = false;
            }
            return out;
          })}
          error={err('interpolation')}
          hint={bounded ? t('surf.loft.boundedHint') : undefined}
        />
      )}
      <CheckField label={t('surf.loft.ruled')} checked={!!op.ruled} disabled={bounded} onChange={(v) => setLoft((o) => ({ ...o, ruled: v }))} />
      {err('ruled') && <span className="ws-f-err">{err('ruled')}</span>}
      {!bounded && (offerOrdered || ordered) && (
        <SelectField<'auto' | 'ordered'>
          label={t('surf.loft.pairing')}
          value={ordered ? 'ordered' : 'auto'}
          options={[{ value: 'auto', label: t('surf.loft.pairing.auto') }, { value: 'ordered', label: t('surf.loft.pairing.ordered') }]}
          onChange={(v) =>
            setLoft((o) => {
              // automatic pairing is the field left out: the op dumps as it did before pairing existed
              const out: Lofted = { ...o, pairing: 'ordered' };
              if (v === 'auto') delete out.pairing;
              return out;
            })
          }
          error={err('pairing')}
          hint={ordered ? t('surf.loft.orderedHint') : undefined}
        />
      )}
      {ordered && op.sections.some((s) => closedSketch(s.profile, snap) !== s.profile) && (
        <button type="button" className="btn sm" onClick={() => setLoft((o) => ({ ...o, sections: o.sections.map((s) => ({ ...s, profile: closedSketch(s.profile, snap) })) }))} title={t('surf.loft.closeHint')}>
          <Wand2 /> {t('surf.loft.close')}
        </button>
      )}
      {!bounded && <p className="ws-f-hint">{t('surf.loft.hint')}</p>}
    </>
  );
}

const XYZ = ['X', 'Y', 'Z'];

/** Direction of travel at the end of a path (the last segment's end tangent; +X for an empty or undefined one). */
function pathEndTangent(path: SpacePath): number[] {
  const segs = path.segments;
  const s = segs[segs.length - 1];
  if (!s) return [1, 0, 0];
  const from = segs.length > 1 ? segs[segs.length - 2].to : path.start;
  if (s.kind === 'line') {
    const d = s.to.map((c, i) => c - from[i]);
    const l = Math.hypot(...d);
    return l > 0 ? d.map((c) => c / l) : [1, 0, 0];
  }
  const c = segmentCurve(from, s);
  return (c && endTangents(c)[1]) ?? [1, 0, 0];
}

export function SpaceSweepFields({ op, set, err }: FormProps<SpaceSweepOp>) {
  const { t } = useI18n();
  const { profile } = useSurfaceProfile();
  const offer = surfaceEnabled(profile) ? profile : null;
  const sp = offer?.space_sweep;
  /** kinds a segment may take: the profile's path kinds whose curves have an offered degree (lines without a profile) */
  const offered: SpaceSegment['kind'][] = offer && sp ? sp.segment_kinds.filter((k) => k === 'line' || curveKinds(offer).includes(k)) : ['line'];
  const range = profile?.space_sweep.segments;
  const path = op.path;
  const setPath = (p: SpacePath, key?: string) => set<SpaceSweepOp>((o) => ({ ...o, path: p }), key);
  const setSeg = (i: number, s: SpaceSegment, key?: string) => setPath({ ...path, segments: path.segments.map((q, j) => (j === i ? s : q)) }, key);
  const last = path.segments.length ? path.segments[path.segments.length - 1].to : path.start;
  const kindLabel = (k: SpaceSegment['kind']) => (k === 'line' ? t('surf.ss.addLine') : k === 'bezier' ? t('surf.seg.bezier') : t('surf.seg.bspline'));
  const frames = [...new Set<SpaceFrame>([...(sp?.frames ?? []), op.frame])];
  /** A new segment continues the path along its end tangent (20 mm), so the joint stays tangent. */
  const append = (k: SpaceSegment['kind']) => {
    if (!offer) return;
    const d = pathEndTangent(path);
    const to = last.map((c, i) => round(c + 20 * d[i])) as Vec3;
    setPath({ ...path, segments: [...path.segments, k === 'line' ? { kind: 'line', to } : newCurve<Vec3>(k, last, to, offer)] });
  };
  return (
    <>
      <span className="ws-f-label">{t('geo.sweep.section')}</span>
      <ProfileEditor profile={op.profile} kinds={SWEEP_KINDS} allowHoles={false} err={err} onChange={(p, key) => set<SpaceSweepOp>((o) => ({ ...o, profile: p }), key)} />
      <span className="ws-f-label">{t('surf.ss.path')}</span>
      {err('path', true) && <span className="ws-f-err">{err('path', true)}</span>}
      <div className="ws-geo-loop">
        <VecField label={t('surf.ss.start')} unit="mm" axes={XYZ} value={path.start} onChange={(v) => setPath({ ...path, start: v as Vec3 }, 'ps')} error={err('path.start')} />
        {path.segments.map((s, i) => {
          const f = `path.segments.${i}`;
          const from = i === 0 ? path.start : path.segments[i - 1].to;
          const kinds = [...new Set<SpaceSegment['kind']>([...offered, s.kind])];
          return (
            <div className="ws-geo-seg" key={i}>
              <div className="ws-row2">
                <SelectField<SpaceSegment['kind']>
                  label={t('surf.ss.segment', { n: i + 1 })}
                  value={s.kind}
                  options={kinds.map((k) => ({ value: k, label: kindLabel(k) }))}
                  onChange={(k) => {
                    if (k === s.kind) return;
                    if (k === 'line') setSeg(i, { kind: 'line', to: s.to });
                    else if (offer) setSeg(i, newCurve<Vec3>(k, from, s.to, offer));
                  }}
                  error={err(f, true)}
                />
                <button
                  type="button"
                  className="btn sm icon ghost"
                  disabled={path.segments.length <= (range?.[0] ?? 1)}
                  onClick={() => setPath({ ...path, segments: path.segments.filter((_, j) => j !== i) })}
                  aria-label={t('geo.sketch.remove')}
                  title={t('geo.sketch.remove')}
                >
                  <X />
                </button>
              </div>
              <VecField label={t('geo.sketch.to')} unit="mm" axes={XYZ} value={s.to} onChange={(v) => setSeg(i, { ...s, to: v as Vec3 }, `pt${i}`)} error={err(`${f}.to`)} />
              {s.kind !== 'line' && <CurveFields<Vec3> seg={s} from={from} axes={XYZ} field={f} err={err} profile={profile} onChange={(c, key) => setSeg(i, c, key)} />}
            </div>
          );
        })}
        {sp && (
          <div className="row wrap">
            {offered.map((k) => (
              <button key={k} type="button" className="btn sm" disabled={!!range && path.segments.length >= range[1]} onClick={() => append(k)}>
                <Plus /> {kindLabel(k)}
              </button>
            ))}
          </div>
        )}
      </div>
      <SelectField<SpaceFrame> label={t('surf.ss.frame')} value={op.frame} options={frames.map((f) => ({ value: f, label: t(`surf.frame.${f}`) }))} onChange={(f) => set<SpaceSweepOp>((o) => ({ ...o, frame: f }))} error={err('frame')} />
      <VecField label={t(op.frame === 'fixed' ? 'surf.ss.xdir.fixed' : 'surf.ss.xdir.parallel')} step={0.1} value={op.x_dir} onChange={(v) => set<SpaceSweepOp>((o) => ({ ...o, x_dir: v as Vec3 }), 'xd')} error={err('x_dir')} />
      <NumField label={t('surf.ss.twist')} unit="°" step={15} value={op.twist ?? 0} onChange={(v) => set<SpaceSweepOp>((o) => ({ ...o, twist: v }), 'tw')} error={err('twist')} />
      <p className="ws-f-hint">{t('surf.ss.hint', { id: op.id })}</p>
    </>
  );
}

// ─── surface results: forms built from the existing editors ──────────────────────────

interface PlacedProps<T> extends FormProps<T> {
  ops: ModelOp[];
  datums: Datum[];
}

const FACE_KINDS = [...PROFILE_KINDS, 'ellipse'] as const;
const WIRE_KINDS = ['rect', 'circle', 'slot', 'polygon', 'ellipse', 'sketch', 'curve'] as const;

/** One zero-thickness face: its closed outline (inner loops are holes) placed like an extrude's; an analytic patch is
 * shown read-only (no editor for it). */
export function FaceFields(props: PlacedProps<FaceOp>) {
  const { op, set, err } = props;
  const { t } = useI18n();
  const patch = op.patch;
  return (
    <>
      {op.profile ? (
        <ProfileEditor profile={op.profile} kinds={FACE_KINDS} err={err} onChange={(p, key) => set<FaceOp>((o) => ({ ...o, profile: p }), key)} />
      ) : patch ? (
        <div className="callout slim">
          <div className="faint small">{t('surf.face.patchReadonly')}</div>
          <div className="mono small">{t(`surf.patch.${patch.kind}`)} R{patch.radius} · {(patch.angles ?? [0, 360]).join('…')}° · {patch.span.join('…')}</div>
        </div>
      ) : null}
      {err('profile', true) && <span className="ws-f-err">{err('profile', true)}</span>}
      {op.profile && <Placement {...props} />}
      <p className="ws-f-hint">{t('surf.face.hint')}</p>
    </>
  );
}

/** The open surface a wire sweeps along the plane normal (a closed outline: a tube without caps; a curve: a strip). */
export function SurfaceExtrudeFields(props: PlacedProps<SurfaceExtrudeOp>) {
  const { op, set, err } = props;
  const { t } = useI18n();
  return (
    <>
      <ProfileEditor profile={op.profile} kinds={WIRE_KINDS} allowHoles={false} err={err} onChange={(p, key) => set<SurfaceExtrudeOp>((o) => ({ ...o, profile: p }), key)} />
      <Placement {...props}>
        <NumField label={t('ws.f.height')} unit="mm" value={op.height} onChange={(v) => set<SurfaceExtrudeOp>((o) => ({ ...o, height: v }), 'height')} error={err('height')} />
      </Placement>
      <p className="ws-f-hint">{t('surf.wire.hint')}</p>
    </>
  );
}

/** A wire in (u axial, v radial ≥ 0) turned about the axis (revolve's frame), without caps. */
export function SurfaceRevolveFields({ op, set, err }: FormProps<SurfaceRevolveOp>) {
  return (
    <>
      <ProfileEditor profile={op.profile} kinds={['curve', 'sketch']} allowHoles={false} err={err} onChange={(p, key) => set<SurfaceRevolveOp>((o) => ({ ...o, profile: p }), key)} />
      <RevolveFrame op={op} set={set} err={err} />
    </>
  );
}

/** Sew every loose face of the part; `targets` (when listed) must name them all, so the form can only clear it. */
export function SewFields({ op, set, err }: FormProps<SewOp>) {
  const { t } = useI18n();
  return (
    <>
      <NumField label={t('surf.sew.tolerance')} unit="mm" step={0.01} value={op.tolerance ?? 0.01} onChange={(v) => set<SewOp>((o) => ({ ...o, tolerance: v }), 'tol')} error={err('tolerance')} />
      <CheckField label={t('surf.sew.solidify')} checked={!!op.solidify} onChange={(v) => set<SewOp>((o) => ({ ...o, solidify: v }))} />
      {op.targets && (
        <div className="row wrap">
          <span className="mono small grow">{t('surf.sew.targets', { ids: op.targets.join(', ') })}</span>
          <button type="button" className="btn sm ghost" onClick={() => set<SewOp>((o) => { const out = { ...o }; delete out.targets; return out; })}>
            {t('surf.sew.allFaces')}
          </button>
        </div>
      )}
      {err('targets') && <span className="ws-f-err">{err('targets')}</span>}
      <p className="ws-f-hint">{t('surf.sew.hint')}</p>
    </>
  );
}

const SIDES = ['normal', 'reverse', 'both'] as const;
const JOINS = ['arc', 'intersection'] as const;

/** Thicken the part's one face or connected shell into a solid. */
export function ThickenFields({ op, set, err }: FormProps<ThickenOp>) {
  const { t } = useI18n();
  return (
    <>
      <NumField label={t('surf.thicken.thickness')} unit="mm" value={op.thickness} onChange={(v) => set<ThickenOp>((o) => ({ ...o, thickness: v }), 'th')} error={err('thickness')} />
      <div className="ws-row2">
        <SelectField<(typeof SIDES)[number]> label={t('surf.thicken.side')} value={op.side ?? 'normal'} options={SIDES.map((s) => ({ value: s, label: t(`surf.thicken.side.${s}`) }))}
          onChange={(s) => set<ThickenOp>((o) => ({ ...o, side: s }))} />
        <SelectField<(typeof JOINS)[number]> label={t('surf.thicken.join')} value={op.join ?? 'arc'} options={JOINS.map((j) => ({ value: j, label: t(`surf.thicken.join.${j}`) }))}
          onChange={(j) => set<ThickenOp>((o) => ({ ...o, join: j }))} />
      </div>
    </>
  );
}

/** A surface op the editor has no form for (fill, remove faces): named, with the reason; kept as saved. */
export function SurfaceReadOnly({ op }: { op: FillOp | RemoveFacesOp }) {
  const { t } = useI18n();
  return (
    <div className="callout slim" role="note">
      <div className="grow">
        <div className="small">{t('surf.ro.title', { op: t(`ws.op.${op.type}`) })}</div>
        <div className="faint small">{t(`surf.ro.${op.type}`)}</div>
        <div className="mono small">{opSummary(op, t)}</div>
      </div>
    </div>
  );
}
