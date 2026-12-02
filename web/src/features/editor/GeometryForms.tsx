// Parameter forms of the W3 geometry-library ops: plane picker (standard / custom workplane / datum of an earlier
// op) and the extrude-like placement on it, profile editor (sketches of lines, arcs and curves with inner loops), revolve, sweep, bent plate, cut, shell
// (with face thickness), pattern and the hole's local-workplane / clean-mouth options. Curve kinds and face thickness
// are offered while the surface profile is enabled; values already in an op are always shown and editable.

import { Plus, X } from 'lucide-react';
import type { ReactNode } from 'react';
import type { AnyProfile, BentPlateOp, CutOp, Datum, EllipseProfile, FaceOp, PathSpec, PatternOp, PlaneSpec, RevolveOp, Segment, ShellOp, SketchLoop, SketchProfile,
  SurfaceExtrudeOp, SurfaceRevolveOp, SweepOp, Workplane } from '../../api/geometry';
import { surfaceEnabled, useSurfaceProfile } from '../../api/surface';
import type { ExtrudeOp, HoleOp, ModelOp, Profile, Vec2, Vec3 } from '../../api/types';
import { useI18n } from '../../i18n/I18nProvider';
import { CheckField, NumField, SelectField, VecField } from '../part/model/fields';
import { curveKinds, CurveFields, newCurve, OutlinePreview, type ErrFn } from './CurveFields';
import { isCurve, isDatumRef, isNamedPlane, NAMED_FRAMES, PATTERN_TARGETS, planeToWorkplane, sameFacing, sketchSummary } from './geometry';
import { defaultProfile, PROFILE_KINDS, round } from './ops';
import './geometry.css';

export type SetFn = <T extends ModelOp>(fn: (o: T) => T, key?: string) => void;
export type { ErrFn };

// ─── plane ──────────────────────────────────────────────────────────────────

type PlaneKind = 'named' | 'custom' | 'datum';

export function PlaneField({ value, onChange, datums, opId, ops, err, allowNamed = true }: {
  value: PlaneSpec | undefined;
  onChange: (p: PlaneSpec, key?: string) => void;
  datums: Datum[];
  opId: string;
  ops: ModelOp[];
  err: ErrFn;
  allowNamed?: boolean;
}) {
  const { t } = useI18n();
  const plane = value ?? 'XY';
  const kind: PlaneKind = isNamedPlane(plane) ? 'named' : isDatumRef(plane) ? 'datum' : 'custom';
  const idx = ops.findIndex((o) => o.id === opId);
  const earlier = new Set(ops.slice(0, idx < 0 ? ops.length : idx).map((o) => o.id));
  const usable = datums.filter((d) => d.kind !== 'frame' || d.name === 'origin').filter((d) => d.name === 'origin' || earlier.has(d.name.split('.')[0]));
  const kinds: PlaneKind[] = allowNamed ? ['named', 'custom', 'datum'] : ['custom', 'datum'];
  return (
    <div className="ws-geo-plane">
      <SelectField<PlaneKind>
        label={t('geo.plane.label')}
        value={kind}
        options={kinds.map((k) => ({ value: k, label: t(`geo.plane.kind.${k}`) }))}
        onChange={(k) => {
          if (k === kind) return;
          if (k === 'named') onChange('XY');
          else if (k === 'custom') onChange(isNamedPlane(plane) ? planeToWorkplane(plane) : { origin: [0, 0, 0], normal: [0, 0, 1], x_dir: [1, 0, 0] });
          else onChange({ ref: usable.find((d) => d.kind === 'plane')?.name ?? 'origin', offset: 0, flip: false });
        }}
        hint={t('geo.plane.hint')}
      />
      {isNamedPlane(plane) && (
        <SelectField<'XY' | 'XZ' | 'YZ'> label={t('ws.f.plane')} value={plane} options={(['XY', 'XZ', 'YZ'] as const).map((x) => ({ value: x, label: t(`ws.plane.${x}`) }))} onChange={(x) => onChange(x)} />
      )}
      {kind === 'custom' && !isNamedPlane(plane) && !isDatumRef(plane) && <WorkplaneFields wp={plane} onChange={(w, key) => onChange(w, key)} err={err} />}
      {isDatumRef(plane) && (
        <>
          {usable.length ? (
            <SelectField<string>
              label={t('geo.plane.datum')}
              value={plane.ref}
              options={[...(usable.some((d) => d.name === plane.ref) ? [] : [{ value: plane.ref, label: plane.ref, disabled: true }]),
                ...usable.map((d) => ({ value: d.name, label: `${d.name} · ${d.kind}` }))]}
              onChange={(ref) => onChange({ ...plane, ref })}
              error={err('plane')}
            />
          ) : (
            <p className="ws-f-hint">{t('geo.plane.noDatums')}</p>
          )}
          <div className="ws-row2">
            <NumField label={t('geo.plane.datumOffset')} unit="mm" value={plane.offset ?? 0} onChange={(v) => onChange({ ...plane, offset: v }, 'doff')} error={err('plane.offset')} />
            <CheckField label={t('geo.plane.flip')} checked={!!plane.flip} onChange={(v) => onChange({ ...plane, flip: v })} />
          </div>
        </>
      )}
    </div>
  );
}

/** Where an extrude, a face or a surface extrude puts its outline: plane, offset along its normal, outline position (in
 * the named plane's axes) and turn; `children` (a height) sit beside the turn. */
export function Placement<T extends ExtrudeOp | FaceOp | SurfaceExtrudeOp>({ op, ops, datums, set, err, children }: FormProps<T> & { children?: ReactNode }) {
  const { t } = useI18n();
  const plane = op.plane ?? 'XY';
  const uv = !isNamedPlane(plane) ? ['U', 'V'] : plane === 'XY' ? ['U·X', 'V·Y'] : plane === 'XZ' ? ['U·X', 'V·Z'] : ['U·Y', 'V·Z'];
  return (
    <>
      <PlaneField value={plane} datums={datums} opId={op.id} ops={ops} err={err} onChange={(p, key) => set<T>((o) => ({ ...o, plane: p }), key)} />
      <NumField label={t('ws.f.offset')} unit="mm" value={op.offset ?? 0} onChange={(v) => set<T>((o) => ({ ...o, offset: v }), 'offset')} error={err('offset')} />
      <VecField label={t('ws.f.profileAt')} unit="mm" axes={uv} value={op.at ?? [0, 0]} onChange={(v) => set<T>((o) => ({ ...o, at: v as Vec2 }), 'at')} error={err('at')} />
      <div className="ws-row2">
        {children}
        <NumField label={t('ws.f.rotateProfile')} unit="°" step={15} value={op.rotate_profile ?? 0} onChange={(v) => set<T>((o) => ({ ...o, rotate_profile: v }), 'rp')} error={err('rotate_profile')} />
      </div>
    </>
  );
}

export function WorkplaneFields({ wp, onChange, err, prefix = 'plane' }: { wp: Workplane; onChange: (w: Workplane, key?: string) => void; err: ErrFn; prefix?: string }) {
  const { t } = useI18n();
  return (
    <>
      <VecField label={t('geo.plane.origin')} unit="mm" value={wp.origin ?? [0, 0, 0]} onChange={(v) => onChange({ ...wp, origin: v as Vec3 }, `${prefix}o`)} error={err(`${prefix}.origin`)} />
      <VecField label={t('geo.plane.normal')} step={0.1} value={wp.normal ?? [0, 0, 1]} onChange={(v) => onChange({ ...wp, normal: v as Vec3 }, `${prefix}n`)} error={err(`${prefix}.normal`)} />
      <VecField label={t('geo.plane.xdir')} step={0.1} value={wp.x_dir ?? [1, 0, 0]} onChange={(v) => onChange({ ...wp, x_dir: v as Vec3 }, `${prefix}x`)} error={err(`${prefix}.x_dir`)} />
    </>
  );
}

// ─── sketches and profiles ─────────────────────────────────────────────────

type SegKind = Segment['kind'];

/** Start, segments (line / arc, and the profile's curve kinds in closed sketches) and add buttons of one loop; an open
 * loop (a planar sweep path) stays lines and arcs. */
export function LoopEditor({ loop, onChange, err, field, closed = true }: { loop: SketchLoop; onChange: (l: SketchLoop, key?: string) => void; err: ErrFn; field: string; closed?: boolean }) {
  const { t } = useI18n();
  const { profile } = useSurfaceProfile();
  const offerCurves = closed && surfaceEnabled(profile) ? profile : null;
  const curveOptions = offerCurves ? curveKinds(offerCurves) : [];
  const setSeg = (i: number, s: Segment, key?: string) => onChange({ ...loop, segments: loop.segments.map((q, j) => (j === i ? s : q)) }, key);
  const last = loop.segments.length ? loop.segments[loop.segments.length - 1].to : loop.start;
  const kindLabel = (k: SegKind) => (k === 'line' ? t('geo.sketch.line') : k === 'arc' ? t('geo.sketch.arc') : k === 'bezier' ? t('surf.seg.bezier') : t('surf.seg.bspline'));
  const add = (s: Segment) => onChange({ ...loop, segments: [...loop.segments, s] });
  return (
    <div className="ws-geo-loop">
      <VecField label={t('geo.sketch.start')} unit="mm" axes={['U', 'V']} value={loop.start} onChange={(v) => onChange({ ...loop, start: v as Vec2 }, `${field}s`)} error={err(`${field}.start`)} />
      {loop.segments.map((s, i) => {
        const f = `${field}.segments.${i}`;
        const from = i === 0 ? loop.start : loop.segments[i - 1].to;
        const kinds: SegKind[] = [...new Set<SegKind>(['line', 'arc', ...curveOptions, s.kind])];
        return (
          <div className="ws-geo-seg" key={i}>
            <div className="ws-row2">
              <SelectField<SegKind>
                label={t('geo.sketch.segment', { n: i + 1 })}
                value={s.kind}
                options={kinds.map((k) => ({ value: k, label: kindLabel(k) }))}
                onChange={(k) => {
                  if (k === s.kind) return;
                  if (k === 'line') setSeg(i, { kind: 'line', to: s.to });
                  else if (k === 'arc') setSeg(i, { kind: 'arc', to: s.to, center: [round((from[0] + s.to[0]) / 2), round((from[1] + s.to[1]) / 2)], ccw: true });
                  else if (offerCurves) setSeg(i, newCurve(k, from, s.to, offerCurves));
                }}
                error={err(f, true)}
              />
              <button type="button" className="btn sm icon ghost" disabled={loop.segments.length <= 1} onClick={() => onChange({ ...loop, segments: loop.segments.filter((_, j) => j !== i) })} aria-label={t('geo.sketch.remove')} title={t('geo.sketch.remove')}>
                <X />
              </button>
            </div>
            <VecField label={t('geo.sketch.to')} unit="mm" axes={['U', 'V']} value={s.to} onChange={(v) => setSeg(i, { ...s, to: v as Vec2 }, `${field}t${i}`)} error={err(`${f}.to`)} />
            {s.kind === 'arc' && (
              <>
                <VecField label={t('geo.sketch.center')} unit="mm" axes={['U', 'V']} value={s.center} onChange={(v) => setSeg(i, { ...s, center: v as Vec2 }, `${field}c${i}`)} />
                <CheckField label={t('geo.sketch.ccw')} checked={s.ccw !== false} onChange={(v) => setSeg(i, { ...s, ccw: v })} />
              </>
            )}
            {isCurve(s) && <CurveFields<Vec2> seg={s} from={from} axes={['U', 'V']} field={f} err={err} profile={profile} onChange={(c, key) => setSeg(i, c, key)} />}
          </div>
        );
      })}
      <div className="row wrap">
        <button type="button" className="btn sm" disabled={loop.segments.length >= 256} onClick={() => add({ kind: 'line', to: [round(last[0] + 10), last[1]] })}>
          <Plus /> {t('geo.sketch.addLine')}
        </button>
        <button type="button" className="btn sm" disabled={loop.segments.length >= 256} onClick={() => add({ kind: 'arc', to: [round(last[0] + 5), round(last[1] + 5)], center: [last[0], round(last[1] + 5)], ccw: true })}>
          <Plus /> {t('geo.sketch.addArc')}
        </button>
        {offerCurves &&
          curveOptions.map((k) => (
            <button key={k} type="button" className="btn sm" disabled={loop.segments.length >= 256} onClick={() => add(newCurve<Vec2>(k, last, [round(last[0] + 10), last[1]], offerCurves))}>
              <Plus /> {kindLabel(k)}
            </button>
          ))}
      </div>
      <p className="ws-f-hint">{closed ? t('geo.sketch.hint') : t('geo.sweep.pathHint')}</p>
    </div>
  );
}

/** A sketch's outline and inner loops; `allowHoles` false (a one-outline section) offers no new inner loop, while loops
 * already there stay shown so they can be removed. */
export function SketchEditor({ profile, onChange, err, field = 'profile', allowHoles = true }: {
  profile: SketchProfile;
  onChange: (p: SketchProfile, key?: string) => void;
  err: ErrFn;
  field?: string;
  allowHoles?: boolean;
}) {
  const { t } = useI18n();
  const s = sketchSummary(profile);
  const holes = profile.holes ?? [];
  return (
    <div className="ws-geo-sketch">
      <span className="ws-f-label">
        {t('geo.sketch.title')} <span className="faint small">{t('geo.sketch.summary', s)}</span>
      </span>
      <OutlinePreview loops={[profile, ...holes]} />
      <LoopEditor loop={profile} field={field} err={err} onChange={(l, key) => onChange({ ...profile, start: l.start, segments: l.segments }, key)} />
      {(allowHoles || holes.length > 0) && <span className="ws-f-label">{t('geo.sketch.holes')}</span>}
      {holes.map((h, i) => (
        <div className="ws-geo-hole" key={i}>
          <div className="row">
            <strong className="small">{t('geo.sketch.hole', { n: i + 1 })}</strong>
            <span className="grow" />
            <button type="button" className="btn sm icon ghost" onClick={() => onChange({ ...profile, holes: holes.filter((_, j) => j !== i) })} aria-label={t('geo.sketch.removeHole')} title={t('geo.sketch.removeHole')}>
              <X />
            </button>
          </div>
          <LoopEditor loop={h} field={`${field}.holes.${i}`} err={err} onChange={(l, key) => onChange({ ...profile, holes: holes.map((q, j) => (j === i ? l : q)) }, key)} />
        </div>
      ))}
      {allowHoles && (
        <button type="button" className="btn sm" disabled={holes.length >= 64} onClick={() => onChange({ ...profile, holes: [...holes, { start: [1, 0], segments: [{ kind: 'arc', to: [1, 0], center: [0, 0], ccw: true }] }] })}>
          <Plus /> {t('geo.sketch.addHole')}
        </button>
      )}
    </div>
  );
}

/** Profile editor shared by extrude, cut, sweep / space sweep sections, loft sections and the surface ops (every kind,
 * incl. sketches; a surface's ellipse and open curve); `field` is the profile's field path. `kinds` are offered (only
 * kinds the op takes; the profile's own kind always stays listed); `allowHoles` false offers no inner loops (a
 * one-outline section). */
export function ProfileEditor<P extends AnyProfile>({ profile, onChange, err, kinds = PROFILE_KINDS, allowHoles = true, field = 'profile' }: {
  profile: P;
  onChange: (p: P, key?: string) => void;
  err: ErrFn;
  kinds?: readonly AnyProfile['kind'][];
  allowHoles?: boolean;
  field?: string;
}) {
  const { t } = useI18n();
  const p: AnyProfile = profile;
  const f = (name: string) => `${field}.${name}`;
  const setP = (fn: (q: AnyProfile) => AnyProfile, key?: string) => onChange(fn(p) as P, key ? f(key) : undefined);
  return (
    <>
      <SelectField<AnyProfile['kind']>
        label={t('ws.f.profile')}
        value={p.kind}
        options={[...new Set<AnyProfile['kind']>([...kinds, p.kind])].map((k) => ({ value: k, label: t(`ws.profile.${k}`) }))}
        onChange={(k) => setP((prev) => (prev.kind === k ? prev : defaultProfile(k, prev)))}
        error={err(field, true)}
      />
      {p.kind === 'rect' && (
        <>
          <div className="ws-row2">
            <NumField label={t('ws.f.widthU')} unit="mm" value={p.width} onChange={(v) => setP((q) => ({ ...q, width: v }) as Profile, 'width')} error={err(f('width'))} />
            <NumField label={t('ws.f.lengthV')} unit="mm" value={p.length} onChange={(v) => setP((q) => ({ ...q, length: v }) as Profile, 'length')} error={err(f('length'))} />
          </div>
          <NumField label={t('ws.f.cornerRadius')} unit="mm" value={p.corner_radius ?? 0} onChange={(v) => setP((q) => ({ ...q, corner_radius: v }) as Profile, 'cr')} error={err(f('corner_radius'))} />
        </>
      )}
      {p.kind === 'circle' && <NumField label={t('ws.f.diameter')} unit="mm" value={round(p.radius * 2, 6)} onChange={(v) => setP((q) => ({ ...q, radius: v / 2 }) as Profile, 'radius')} error={err(f('radius'))} />}
      {p.kind === 'slot' && (
        <div className="ws-row2">
          <NumField label={t('ws.f.slotLength')} unit="mm" value={p.length} onChange={(v) => setP((q) => ({ ...q, length: v }) as Profile, 'length')} error={err(f('length'))} />
          <NumField label={t('ws.f.width')} unit="mm" value={p.width} onChange={(v) => setP((q) => ({ ...q, width: v }) as Profile, 'width')} error={err(f('width'))} />
        </div>
      )}
      {p.kind === 'ring' && (
        <div className="ws-row2">
          <NumField label={t('ws.f.outerD')} unit="mm" value={round(p.outer_radius * 2, 6)} onChange={(v) => setP((q) => ({ ...q, outer_radius: v / 2 }) as Profile, 'or')} error={err(f('outer_radius'))} />
          <NumField label={t('ws.f.innerD')} unit="mm" value={round(p.inner_radius * 2, 6)} onChange={(v) => setP((q) => ({ ...q, inner_radius: v / 2 }) as Profile, 'ir')} error={err(f('inner_radius'))} />
        </div>
      )}
      {p.kind === 'ellipse' && (
        <div className="ws-row2">
          <NumField label={t('surf.ellipse.a')} unit="mm" value={p.a} onChange={(v) => setP((q) => ({ ...q, a: v }) as EllipseProfile, 'a')} error={err(f('a'))} />
          <NumField label={t('surf.ellipse.b')} unit="mm" value={p.b} onChange={(v) => setP((q) => ({ ...q, b: v }) as EllipseProfile, 'b')} error={err(f('b'))} />
        </div>
      )}
      {p.kind === 'polygon' && <PolygonPoints points={p.points} onChange={(pts, key) => onChange({ kind: 'polygon', points: pts } as P, key)} error={err(f('points'))} />}
      {p.kind === 'sketch' && <SketchEditor profile={p} field={field} allowHoles={allowHoles} onChange={(q, key) => onChange(q as P, key)} err={err} />}
      {p.kind === 'curve' && (
        <LoopEditor loop={p} field={field} closed={false} err={err} onChange={(l, key) => onChange({ kind: 'curve', start: l.start, segments: l.segments } as P, key)} />
      )}
    </>
  );
}

function PolygonPoints({ points, onChange, error }: { points: Vec2[]; onChange: (p: Vec2[], key?: string) => void; error?: string }) {
  const { t } = useI18n();
  return (
    <div className={`ws-f ${error ? 'has-error' : ''}`}>
      <span className="ws-f-label">{t('ws.f.points')}</span>
      <div className="ws-poly">
        {points.map((pt, i) => (
          <div className="ws-poly-row" key={i}>
            <span className="faint mono small">{i + 1}</span>
            <VecField label="" axes={['U', 'V']} value={pt} onChange={(v) => onChange(points.map((q, j) => (j === i ? (v as Vec2) : q)), `pt${i}`)} />
            <button type="button" className="btn sm icon ghost" disabled={points.length <= 3} onClick={() => onChange(points.filter((_, j) => j !== i))} aria-label={t('ws.f.removePoint')}>
              <X />
            </button>
          </div>
        ))}
        <button
          type="button"
          className="btn sm"
          disabled={points.length >= 256}
          onClick={() => {
            const a = points[points.length - 1];
            const b = points[0];
            onChange([...points, [round((a[0] + b[0]) / 2), round((a[1] + b[1]) / 2)]]);
          }}
        >
          <Plus /> {t('ws.f.addPoint')}
        </button>
      </div>
      {error ? <span className="ws-f-err">{error}</span> : <span className="ws-f-hint">{t('ws.f.pointsHint')}</span>}
    </div>
  );
}

// ─── op forms ──────────────────────────────────────────────────────────────

interface FormProps<T> {
  op: T;
  ops: ModelOp[];
  datums: Datum[];
  set: SetFn;
  err: ErrFn;
}

export function RevolveFields({ op, set, err }: FormProps<RevolveOp>) {
  return (
    <>
      <SketchEditor profile={op.profile} err={err} onChange={(p, key) => set<RevolveOp>((o) => ({ ...o, profile: p }), key)} />
      <RevolveFrame op={op} set={set} err={err} />
    </>
  );
}

/** The frame a revolve and a surface revolve share (the fields validateRevolve checks): base point, axis, the
 * reference direction when the op sets one, and angle. */
export function RevolveFrame<T extends RevolveOp | SurfaceRevolveOp>({ op, set, err }: { op: T; set: SetFn; err: ErrFn }) {
  const { t } = useI18n();
  return (
    <>
      <p className="ws-f-hint">{t('geo.revolve.hint')}</p>
      <VecField label={t('geo.revolve.at')} unit="mm" value={op.at ?? [0, 0, 0]} onChange={(v) => set<T>((o) => ({ ...o, at: v as Vec3 }), 'at')} error={err('at')} />
      <VecField label={t('geo.revolve.axis')} step={0.1} value={op.axis ?? [0, 0, 1]} onChange={(v) => set<T>((o) => ({ ...o, axis: v as Vec3 }), 'axis')} error={err('axis')} />
      {op.ref_dir && <VecField label={t('surf.revolve.refDir')} step={0.1} value={op.ref_dir} onChange={(v) => set<T>((o) => ({ ...o, ref_dir: v as Vec3 }), 'rd')} error={err('ref_dir')} />}
      <NumField label={t('geo.revolve.angle')} unit="°" step={15} value={op.angle ?? 360} onChange={(v) => set<T>((o) => ({ ...o, angle: v }), 'angle')} error={err('angle')} />
    </>
  );
}

export function SweepFields({ op, ops, datums, set, err }: FormProps<SweepOp>) {
  const { t } = useI18n();
  return (
    <>
      <span className="ws-f-label">{t('geo.sweep.section')}</span>
      <ProfileEditor profile={op.profile} err={err} onChange={(p, key) => set<SweepOp>((o) => ({ ...o, profile: p }), key)} />
      <PlaneField value={op.plane} datums={datums} opId={op.id} ops={ops} err={err} onChange={(p, key) => set<SweepOp>((o) => ({ ...o, plane: p }), key)} />
      <span className="ws-f-label">{t('geo.sweep.path')}</span>
      <LoopEditor loop={op.path} field="path" closed={false} err={err} onChange={(l, key) => set<SweepOp>((o) => ({ ...o, path: l as PathSpec }), key)} />
    </>
  );
}

export function BentPlateFields({ op, ops, datums, set, err }: FormProps<BentPlateOp>) {
  const { t } = useI18n();
  return (
    <>
      <div className="ws-row2">
        <NumField label={t('geo.bend.thickness')} unit="mm" value={op.thickness} onChange={(v) => set<BentPlateOp>((o) => ({ ...o, thickness: v }), 'th')} error={err('thickness')} />
        <NumField label={t('geo.bend.width')} unit="mm" value={op.width} onChange={(v) => set<BentPlateOp>((o) => ({ ...o, width: v }), 'w')} error={err('width')} />
      </div>
      {op.legs.map((leg, i) => (
        <div className="ws-row2" key={i}>
          <NumField label={t('geo.bend.leg', { n: i + 1 })} unit="mm" value={leg} onChange={(v) => set<BentPlateOp>((o) => ({ ...o, legs: o.legs.map((x, j) => (j === i ? v : x)) }), `leg${i}`)} error={err(`legs.${i}`)} />
          {i < op.bends.length && (
            <NumField label={t('geo.bend.bend', { n: i + 1 })} unit="°" step={15} value={op.bends[i]} onChange={(v) => set<BentPlateOp>((o) => ({ ...o, bends: o.bends.map((x, j) => (j === i ? v : x)) }), `bend${i}`)} error={err(`bends.${i}`) ?? err('bends')} />
          )}
        </div>
      ))}
      <div className="row">
        <button type="button" className="btn sm" disabled={op.legs.length >= 16} onClick={() => set<BentPlateOp>((o) => ({ ...o, legs: [...o.legs, 20], bends: [...o.bends, 90] }))}>
          <Plus /> {t('geo.bend.addLeg')}
        </button>
        <button type="button" className="btn sm ghost" disabled={op.legs.length <= 2} onClick={() => set<BentPlateOp>((o) => ({ ...o, legs: o.legs.slice(0, -1), bends: o.bends.slice(0, -1) }))}>
          <X /> {t('geo.bend.removeLeg')}
        </button>
      </div>
      <div className="ws-row2">
        <NumField label={t('geo.bend.innerRadius')} unit="mm" value={op.inner_radius ?? 0} onChange={(v) => set<BentPlateOp>((o) => ({ ...o, inner_radius: v }), 'ri')} error={err('inner_radius')} />
        <SelectField<'outside' | 'flat'>
          label={t('geo.bend.legLength')}
          value={op.leg_length ?? 'outside'}
          options={(['outside', 'flat'] as const).map((x) => ({ value: x, label: t(`geo.bend.legLength.${x}`) }))}
          onChange={(x) => set<BentPlateOp>((o) => ({ ...o, leg_length: x }))}
        />
      </div>
      <PlaneField value={op.plane ?? 'XZ'} datums={datums} opId={op.id} ops={ops} err={err} onChange={(p, key) => set<BentPlateOp>((o) => ({ ...o, plane: p }), key)} />
      <p className="ws-f-hint">{t('geo.bend.hint')}</p>
    </>
  );
}

export function CutFields({ op, ops, datums, set, err }: FormProps<CutOp>) {
  const { t } = useI18n();
  const through = op.depth === null || op.depth === undefined;
  const plane = op.plane ?? 'XY';
  const uv = isNamedPlane(plane) ? (plane === 'XY' ? ['U·X', 'V·Y'] : plane === 'XZ' ? ['U·X', 'V·Z'] : ['U·Y', 'V·Z']) : ['U', 'V'];
  return (
    <>
      <ProfileEditor profile={op.profile} err={err} onChange={(p, key) => set<CutOp>((o) => ({ ...o, profile: p }), key)} />
      <PlaneField value={op.plane} datums={datums} opId={op.id} ops={ops} err={err} onChange={(p, key) => set<CutOp>((o) => ({ ...o, plane: p }), key)} />
      <div className="ws-row2">
        <NumField label={t('geo.cut.offset')} unit="mm" value={op.offset ?? 0} onChange={(v) => set<CutOp>((o) => ({ ...o, offset: v }), 'off')} error={err('offset')} />
        <NumField label={t('ws.f.rotateProfile')} unit="°" step={15} value={op.rotate_profile ?? 0} onChange={(v) => set<CutOp>((o) => ({ ...o, rotate_profile: v }), 'rp')} />
      </div>
      <VecField label={t('ws.f.profileAt')} unit="mm" axes={uv} value={op.at ?? [0, 0]} onChange={(v) => set<CutOp>((o) => ({ ...o, at: v as Vec2 }), 'at')} error={err('at')} />
      <div className="ws-row2">
        <CheckField label={t('geo.cut.through')} checked={through} onChange={(v) => set<CutOp>((o) => ({ ...o, depth: v ? null : 5 }))} />
        {!through && <NumField label={t('geo.cut.depth')} unit="mm" value={op.depth ?? 0} onChange={(v) => set<CutOp>((o) => ({ ...o, depth: v }), 'depth')} error={err('depth')} />}
      </div>
      <p className="ws-f-hint">{t('geo.cut.hint')}</p>
    </>
  );
}

const FACE_DIRS: [string, Vec3][] = [
  ['+Z', [0, 0, 1]],
  ['−Z', [0, 0, -1]],
  ['+X', [1, 0, 0]],
  ['−X', [-1, 0, 0]],
  ['+Y', [0, 1, 0]],
  ['−Y', [0, -1, 0]],
];

export function ShellFields({ op, set, err }: FormProps<ShellOp>) {
  const { t } = useI18n();
  const { profile } = useSurfaceProfile();
  const open = op.open_faces ?? [];
  // one direction rule for the boxes, the rows and Add: the server's (unit normals), so [0, 0, 2] is +Z
  const has = (d: Vec3) => open.some((o) => sameFacing(o, d));
  const rows = op.face_thickness ?? [];
  /** the first direction neither open nor already given a thickness (none left: nothing to add) */
  const free = FACE_DIRS.find(([, d]) => !rows.some((q) => sameFacing(q.normal, d)) && !open.some((o) => sameFacing(o, d)))?.[1];
  // the last row removed drops the field, so the op dumps as it did before face thickness existed
  const setRows = (next: NonNullable<ShellOp['face_thickness']>, key?: string) =>
    set<ShellOp>((o) => {
      const out: ShellOp = { ...o, face_thickness: next };
      if (!next.length) delete out.face_thickness;
      return out;
    }, key);
  return (
    <>
      <NumField label={t('geo.shell.thickness')} unit="mm" value={op.thickness} onChange={(v) => set<ShellOp>((o) => ({ ...o, thickness: v }), 'th')} error={err('thickness')} />
      <span className="ws-f-label">{t('geo.shell.open')}</span>
      <div className="row wrap">
        {FACE_DIRS.map(([name, d]) => (
          <CheckField
            key={name}
            label={name}
            checked={has(d)}
            onChange={(v) => set<ShellOp>((o) => ({ ...o, open_faces: v ? [...(o.open_faces ?? []), d] : (o.open_faces ?? []).filter((x) => !sameFacing(x, d)) }))}
          />
        ))}
      </div>
      <p className="ws-f-hint">{t('geo.shell.hint')}</p>
      {(rows.length > 0 || (surfaceEnabled(profile) && profile.shell.face_thickness)) && (
        <>
          <span className="ws-f-label">{t('surf.shell.faces')}</span>
          {rows.map((r, i) => {
            const preset = FACE_DIRS.find(([, d]) => sameFacing(d, r.normal))?.[0] ?? 'custom';
            // the facing's errors and the row's own (the server names face_thickness[i] first in its message)
            const facingErr = err(`face_thickness.${i}.normal`) ?? err(`face_thickness.${i}`, true);
            return (
              <div className="ws-geo-seg" key={i}>
                <div className="ws-geo-ftrow">
                  <SelectField<string>
                    label={t('surf.shell.facing')}
                    value={preset}
                    options={[...FACE_DIRS.map(([name]) => ({ value: name, label: name })), ...(preset === 'custom' ? [{ value: 'custom', label: t('surf.shell.custom') }] : [])]}
                    onChange={(k) => {
                      const d = FACE_DIRS.find(([name]) => name === k)?.[1] ?? r.normal;
                      setRows(rows.map((q, j) => (j === i ? { ...q, normal: d } : q)));
                    }}
                  />
                  <NumField label={t('geo.shell.thickness')} unit="mm" value={r.thickness} onChange={(v) => setRows(rows.map((q, j) => (j === i ? { ...q, thickness: v } : q)), `ft${i}`)} error={err(`face_thickness.${i}.thickness`)} />
                  <button type="button" className="btn sm icon ghost" onClick={() => setRows(rows.filter((_, j) => j !== i))} aria-label={t('surf.shell.remove', { n: i + 1 })} title={t('surf.shell.remove', { n: i + 1 })}>
                    <X />
                  </button>
                </div>
                {preset === 'custom' ? (
                  <VecField label={t('surf.shell.facing')} step={0.1} value={r.normal} onChange={(v) => setRows(rows.map((q, j) => (j === i ? { ...q, normal: v as Vec3 } : q)), `fn${i}`)} error={facingErr} />
                ) : (
                  facingErr && <span className="ws-f-err">{facingErr}</span>
                )}
              </div>
            );
          })}
          {surfaceEnabled(profile) && profile.shell.face_thickness && (
            <button
              type="button"
              className="btn sm"
              disabled={!free || rows.length >= FACE_DIRS.length}
              onClick={() => free && setRows([...rows, { normal: free, thickness: op.thickness }])}
            >
              <Plus /> {t('surf.shell.add')}
            </button>
          )}
          <p className="ws-f-hint">{t('surf.shell.hint')}</p>
        </>
      )}
    </>
  );
}

export function PatternFields({ op, ops, set, err }: FormProps<PatternOp>) {
  const { t } = useI18n();
  const idx = ops.findIndex((o) => o.id === op.id);
  const targets = ops.slice(0, idx).filter((o) => PATTERN_TARGETS.has(o.type));
  const l = op.layout;
  return (
    <>
      <SelectField<string>
        label={t('geo.pattern.target')}
        value={op.target}
        options={[{ value: '', label: '—', disabled: true }, ...targets.map((o) => ({ value: o.id, label: `${o.id} · ${t(`ws.op.${o.type}`)}` }))]}
        onChange={(v) => set<PatternOp>((o) => ({ ...o, target: v }))}
        error={err('target')}
      />
      <SelectField<'linear' | 'circular'>
        label={t('geo.pattern.kind')}
        value={l.kind}
        options={[{ value: 'linear', label: t('geo.pattern.linear') }, { value: 'circular', label: t('geo.pattern.circular') }]}
        onChange={(k) =>
          set<PatternOp>((o) => ({ ...o, layout: k === 'linear' ? { kind: 'linear', direction: [1, 0, 0], spacing: 20, count: o.layout.count } : { kind: 'circular', axis_origin: [0, 0, 0], axis: [0, 0, 1], count: o.layout.count, step_angle: null } }))
        }
      />
      {l.kind === 'linear' ? (
        <>
          <VecField label={t('geo.pattern.direction')} step={0.1} value={l.direction} onChange={(v) => set<PatternOp>((o) => ({ ...o, layout: { ...l, direction: v as Vec3 } }), 'dir')} error={err('layout.direction')} />
          <div className="ws-row2">
            <NumField label={t('geo.pattern.spacing')} unit="mm" value={l.spacing} onChange={(v) => set<PatternOp>((o) => ({ ...o, layout: { ...l, spacing: v } }), 'sp')} error={err('layout.spacing')} />
            <NumField label={t('geo.pattern.count')} integer value={l.count} onChange={(v) => set<PatternOp>((o) => ({ ...o, layout: { ...l, count: v } }), 'n')} error={err('layout.count')} />
          </div>
          <CheckField
            label={t('geo.pattern.second')}
            checked={(l.count2 ?? 1) > 1}
            onChange={(v) => set<PatternOp>((o) => ({ ...o, layout: v ? { ...l, direction2: [0, 1, 0], spacing2: 20, count2: 2 } : { ...l, direction2: null, spacing2: 0, count2: 1 } }))}
          />
          {(l.count2 ?? 1) > 1 && (
            <>
              <VecField label={t('geo.pattern.direction2')} step={0.1} value={l.direction2 ?? [0, 1, 0]} onChange={(v) => set<PatternOp>((o) => ({ ...o, layout: { ...l, direction2: v as Vec3 } }), 'dir2')} />
              <div className="ws-row2">
                <NumField label={t('geo.pattern.spacing2')} unit="mm" value={l.spacing2 ?? 0} onChange={(v) => set<PatternOp>((o) => ({ ...o, layout: { ...l, spacing2: v } }), 'sp2')} />
                <NumField label={t('geo.pattern.count2')} integer value={l.count2 ?? 1} onChange={(v) => set<PatternOp>((o) => ({ ...o, layout: { ...l, count2: v } }), 'n2')} />
              </div>
            </>
          )}
        </>
      ) : (
        <>
          <VecField label={t('geo.pattern.axisOrigin')} unit="mm" value={l.axis_origin ?? [0, 0, 0]} onChange={(v) => set<PatternOp>((o) => ({ ...o, layout: { ...l, axis_origin: v as Vec3 } }), 'ao')} />
          <VecField label={t('geo.pattern.axis')} step={0.1} value={l.axis ?? [0, 0, 1]} onChange={(v) => set<PatternOp>((o) => ({ ...o, layout: { ...l, axis: v as Vec3 } }), 'ax')} error={err('layout.axis')} />
          <div className="ws-row2">
            <NumField label={t('geo.pattern.count')} integer value={l.count} onChange={(v) => set<PatternOp>((o) => ({ ...o, layout: { ...l, count: v } }), 'n')} error={err('layout.count')} />
            <NumField
              label={t('geo.pattern.step')}
              unit="°"
              value={l.step_angle ?? null}
              onChange={(v) => set<PatternOp>((o) => ({ ...o, layout: { ...l, step_angle: v } }), 'st')}
              onClear={() => set<PatternOp>((o) => ({ ...o, layout: { ...l, step_angle: null } }))}
            />
          </div>
        </>
      )}
      <p className="ws-f-hint">{t('geo.pattern.hint')}</p>
    </>
  );
}

/** Local workplane and clean-mouth options of a hole. */
export function HoleGeometryFields({ op, set, err }: { op: HoleOp; set: SetFn; err: ErrFn }) {
  const { t } = useI18n();
  const local = !!op.plane;
  return (
    <>
      <CheckField
        label={t('geo.hole.localPlane')}
        checked={local}
        onChange={(v) => set<HoleOp>((o) => (v ? { ...o, plane: { origin: o.at, normal: NAMED_FRAMES.XY.z, x_dir: NAMED_FRAMES.XY.x }, at: [0, 0, 0], direction: [0, 0, -1] } : { ...o, plane: null, at: o.plane?.origin ?? o.at, direction: [0, 0, -1] }))}
      />
      {local && op.plane && (
        <>
          <WorkplaneFields wp={op.plane} err={err} onChange={(w, key) => set<HoleOp>((o) => ({ ...o, plane: w }), key)} />
          <p className="ws-f-hint">{t('geo.hole.localPlaneHint')}</p>
        </>
      )}
      <CheckField label={t('geo.hole.flush')} checked={local || !!op.flush_entry} disabled={local} onChange={(v) => set<HoleOp>((o) => ({ ...o, flush_entry: v || null }))} />
      <p className="ws-f-hint">{t('geo.hole.flushHint')}</p>
    </>
  );
}
