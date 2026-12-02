// Annotation editors of the properties panel. Three edits stay distinct and say so:
// - correct the reading (`edit_annotation`): what the drawing states; the geometry is unchanged; a recognised field
//   becomes "corrected" with its old and new values;
// - display override (`edit_dimension` text_override, in the dimension editor): only the displayed text;
// - drive geometry (`drive_dimension`, diameter / radius only): the bound circle / arc changes size.
// Values are decimal strings checked with the server's pattern; nothing is parsed to a float for storage.

import { useEffect, useState, type ReactNode } from 'react';
import {
  DIM_PREFIXES,
  GDT_GLYPHS,
  GDT_MODIFIERS,
  GDT_SYMBOLS,
  ROUGHNESS_LAYS,
  ROUGHNESS_PARAMETERS,
  ROUGHNESS_PROCESSES,
  TOLERANCE_KINDS,
  type AnnotationEntity,
  type DatumEntity,
  type DimensionEntity,
  type DimPrefix,
  type DimUnit,
  type FcfEntity,
  type GdtStandard,
  type GdtSymbol,
  type RoughnessEntity,
  type RoughnessLay,
  type RoughnessProcess,
  type RoughnessStandard,
  type Tolerance,
  type ToleranceKind,
} from '../../api/drafting';
import { useI18n } from '../../i18n/I18nProvider';
import type { MessageKey } from '../../i18n/en';
import { compareDec, DATUM_LETTER_PATTERN, DATUM_SYMBOL_PATTERN, isDec, isFit, toleranceIssue } from './annotations';
import { drivenTargets } from './commands';
import { fmtNum, measure } from './geometry';
import type { PanelCtx } from './Panels';
import { signedBy } from './recognition';

type Fields = Record<string, unknown>;
type Built = { fields: Fields; issue: MessageKey | null };

/** Canonical form for comparison: unset values (undefined / null / '' / false / []) dropped, object keys sorted. */
function canon(v: unknown): unknown {
  if (v === undefined || v === null || v === '' || v === false || (Array.isArray(v) && !v.length)) return null;
  if (Array.isArray(v)) return v.map(canon);
  if (typeof v === 'object') {
    const out: Record<string, unknown> = {};
    for (const k of Object.keys(v as object).sort()) {
      const c = canon((v as Record<string, unknown>)[k]);
      if (c !== null) out[k] = c;
    }
    return out;
  }
  return v;
}

/** Only the keys whose value differs from the entity. */
function changed(e: object, next: Fields): Fields {
  const cur = e as Record<string, unknown>;
  return Object.fromEntries(Object.entries(next).filter(([k, v]) => JSON.stringify(canon(cur[k])) !== JSON.stringify(canon(v))));
}

const optDec = (s: string): string | null | false => (s.trim() === '' ? null : isDec(s.trim()) ? s.trim() : false);

function DecInput({ label, value, onChange, required, disabled }: { label: string; value: string; onChange: (v: string) => void; required?: boolean; disabled?: boolean }) {
  const v = value.trim();
  const bad = v ? !isDec(v) : !!required;
  return (
    <label className="field dr-field">
      <span>{label}</span>
      <input className="input sm mono" inputMode="decimal" value={value} disabled={disabled} aria-invalid={bad || undefined} onChange={(e) => onChange(e.target.value)} />
    </label>
  );
}

function Select<T extends string>({ label, value, options, onChange, disabled, render }: { label: string; value: T; options: readonly T[]; onChange: (v: T) => void; disabled?: boolean; render?: (v: T) => string }) {
  return (
    <label className="field dr-field">
      <span>{label}</span>
      <select className="input sm" value={value} disabled={disabled} onChange={(e) => onChange(e.target.value as T)}>
        {options.map((o) => (
          <option key={o} value={o}>
            {render ? render(o) : o}
          </option>
        ))}
      </select>
    </label>
  );
}

function Check({ label, checked, onChange, disabled }: { label: string; checked: boolean; onChange: (v: boolean) => void; disabled?: boolean }) {
  return (
    <label className="check">
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} /> {label}
    </label>
  );
}

/** "Correct the reading" footer: the issue, or the button that sends only the changed fields. */
function CorrectBar({ built, e, ctx }: { built: Built; e: AnnotationEntity | DimensionEntity; ctx: PanelCtx }) {
  const { t } = useI18n();
  const diff = changed(e, built.fields);
  const n = Object.keys(diff).length;
  return (
    <div className="dr-ann-foot">
      {built.issue && <p className="small dr-rec-err" role="alert">{t(built.issue)}</p>}
      <button type="button" className="btn sm primary" disabled={!ctx.canEdit || !!built.issue || !n} onClick={() => ctx.push([{ op: 'edit_annotation', id: e.id, fields: diff, ...signedBy(ctx.content, e.id) }])}>
        {t('dr.ann.correct', { n })}
      </button>
      <p className="faint small">{t('dr.ann.correctHint')}</p>
    </div>
  );
}

function Frame({ title, children }: { title: string; children: ReactNode }) {
  return (
    <fieldset className="dr-ann">
      <legend>{title}</legend>
      {children}
    </fieldset>
  );
}

// ─── dimension semantics ───────────────────────────────────────────────────

interface DimForm {
  nominal: string;
  prefix: DimPrefix;
  count: string;
  kind: '' | ToleranceKind;
  sym: string;
  upper: string;
  lower: string;
  limUpper: string;
  limLower: string;
  fit: string;
  basic: boolean;
  reference: boolean;
  suffix: string;
  unit: '' | DimUnit;
}

function dimForm(d: DimensionEntity): DimForm {
  const tol = d.tolerance;
  return {
    nominal: d.nominal ?? '',
    prefix: d.prefix ?? '',
    count: d.count ? String(d.count) : '',
    kind: tol?.kind ?? '',
    sym: tol?.kind === 'symmetric' ? (tol.upper ?? '').replace(/^[+-]/, '') : '',
    upper: tol?.kind !== 'symmetric' ? tol?.upper ?? '' : '',
    lower: tol?.kind !== 'symmetric' ? tol?.lower ?? '' : '',
    limUpper: tol?.limit_upper ?? '',
    limLower: tol?.limit_lower ?? '',
    fit: tol?.fit ?? '',
    basic: !!d.basic,
    reference: !!d.reference,
    suffix: d.suffix ?? '',
    unit: d.unit ?? '',
  };
}

function dimFields(f: DimForm, d: DimensionEntity): Built {
  const nominal = optDec(f.nominal);
  if (nominal === false) return { fields: {}, issue: 'dr.ann.issue.dec' };
  const count = f.count.trim() ? Number(f.count) : null;
  if (count != null && !(/^\d+$/.test(f.count.trim()) && count >= 2 && count <= 999)) return { fields: {}, issue: 'dr.ann.issue.count' };
  if (f.suffix.length > 80) return { fields: {}, issue: 'dr.ann.issue.suffix' };
  let tolerance: Tolerance | null = null;
  if (f.kind) {
    const raw = d.tolerance?.raw ?? '';
    const s = f.sym.trim().replace(/^[+-]/, '');
    const dev = (v: string) => (v.trim() === '' ? null : v.trim());
    if (f.kind === 'symmetric') tolerance = { kind: 'symmetric', upper: `+${s}`, lower: `-${s}`, raw };
    else if (f.kind === 'deviation') tolerance = { kind: 'deviation', upper: dev(f.upper), lower: dev(f.lower), raw };
    else if (f.kind === 'limits') tolerance = { kind: 'limits', limit_upper: dev(f.limUpper), limit_lower: dev(f.limLower), raw };
    else tolerance = { kind: 'fit', fit: f.fit.trim() || null, upper: dev(f.upper), lower: dev(f.lower), raw };
    const issue = toleranceIssue(tolerance);
    if (issue) return { fields: {}, issue: `dr.ann.issue.tol.${issue}` };
  }
  return {
    fields: { nominal, prefix: f.prefix, count, tolerance, basic: f.basic, reference: f.reference, suffix: f.suffix, unit: f.unit || null },
    issue: null,
  };
}

function DimensionSemantics({ d, ctx }: { d: DimensionEntity; ctx: PanelCtx }) {
  const { t } = useI18n();
  const ro = !ctx.canEdit;
  const [f, setF] = useState<DimForm>(() => dimForm(d));
  useEffect(() => setF(dimForm(d)), [d]);
  const set = (p: Partial<DimForm>) => setF((x) => ({ ...x, ...p }));
  const built = dimFields(f, d);
  return (
    <Frame title={t('dr.ann.reading')}>
      <div className="dr-grid2">
        <DecInput label={t('dr.ann.nominal')} value={f.nominal} disabled={ro} onChange={(v) => set({ nominal: v })} />
        <Select label={t('dr.ann.prefix')} value={f.prefix} options={DIM_PREFIXES} disabled={ro} onChange={(v) => set({ prefix: v })} render={(v) => v || t('dr.ann.none')} />
        <label className="field dr-field">
          <span>{t('dr.ann.count')}</span>
          <input className="input sm mono" inputMode="numeric" value={f.count} disabled={ro} placeholder="2" onChange={(e) => set({ count: e.target.value })} />
        </label>
        <Select label={t('dr.ann.unit')} value={f.unit} options={['', 'mm', 'in', 'deg'] as const} disabled={ro} onChange={(v) => set({ unit: v })} render={(v) => (v ? t(`dr.ann.unit.${v}`) : t('dr.ann.unit.default'))} />
      </div>
      <Select label={t('dr.ann.tolerance')} value={f.kind} options={['', ...TOLERANCE_KINDS] as const} disabled={ro} onChange={(v) => set({ kind: v })} render={(v) => (v ? t(`dr.ann.tol.${v}`) : t('dr.ann.none'))} />
      {f.kind === 'symmetric' && <DecInput label={t('dr.ann.sym')} value={f.sym} required disabled={ro} onChange={(v) => set({ sym: v })} />}
      {f.kind === 'limits' && (
        <div className="dr-grid2">
          <DecInput label={t('dr.ann.limUpper')} value={f.limUpper} required disabled={ro} onChange={(v) => set({ limUpper: v })} />
          <DecInput label={t('dr.ann.limLower')} value={f.limLower} required disabled={ro} onChange={(v) => set({ limLower: v })} />
        </div>
      )}
      {f.kind === 'fit' && (
        <label className="field dr-field">
          <span>{t('dr.ann.fit')}</span>
          <input className="input sm mono" value={f.fit} disabled={ro} placeholder="H7" aria-invalid={(!!f.fit.trim() && !isFit(f.fit.trim())) || undefined} onChange={(e) => set({ fit: e.target.value })} />
        </label>
      )}
      {(f.kind === 'deviation' || f.kind === 'fit') && (
        <div className="dr-grid2">
          <DecInput label={t('dr.ann.upper')} value={f.upper} required={f.kind === 'deviation'} disabled={ro} onChange={(v) => set({ upper: v })} />
          <DecInput label={t('dr.ann.lower')} value={f.lower} required={f.kind === 'deviation'} disabled={ro} onChange={(v) => set({ lower: v })} />
        </div>
      )}
      <div className="dr-row wrap">
        <Check label={t('dr.ann.basic')} checked={f.basic} disabled={ro} onChange={(v) => set({ basic: v })} />
        <Check label={t('dr.ann.reference')} checked={f.reference} disabled={ro} onChange={(v) => set({ reference: v })} />
      </div>
      <label className="field dr-field">
        <span>{t('dr.ann.suffix')}</span>
        <input className="input sm" value={f.suffix} maxLength={80} disabled={ro} placeholder="THRU" onChange={(e) => set({ suffix: e.target.value })} />
      </label>
      <CorrectBar built={built} e={d} ctx={ctx} />
    </Frame>
  );
}

/** Diameter / radius only: the value sets the bound circle / arc size. */
function DriveGeometry({ d, ctx }: { d: DimensionEntity; ctx: PanelCtx }) {
  const { t } = useI18n();
  const current = d.nominal ?? fmtNum(measure(d).value * (d.dimlfac ?? 1), 4);
  const [value, setValue] = useState(current);
  useEffect(() => setValue(current), [current]);
  const v = value.trim();
  const ok = isDec(v) && compareDec(v, '0') > 0;
  return (
    <Frame title={t('dr.ann.drive')}>
      <p className="small dr-ann-warn">{t(d.dimtype === 'diameter' ? 'dr.ann.driveHint.diameter' : 'dr.ann.driveHint.radius')}</p>
      <div className="dr-row">
        <input className="input sm mono" inputMode="decimal" value={value} disabled={!ctx.canEdit} aria-label={t('dr.ann.driveValue')} aria-invalid={!ok || undefined} onChange={(e) => setValue(e.target.value)} />
        <button type="button" className="btn sm danger" disabled={!ctx.canEdit || !ok || v === current} onClick={() => ctx.push([{ op: 'drive_dimension', id: d.id, value: v, ...signedBy(ctx.content, d.id) }])}>
          {t('dr.ann.driveApply')}
        </button>
      </div>
    </Frame>
  );
}

// ─── GD&T frame ────────────────────────────────────────────────────────────

const MATERIAL = ['', 'M', 'L'] as const;
type Mat = (typeof MATERIAL)[number];

interface FcfForm {
  symbol: GdtSymbol;
  zone: boolean;
  value: string;
  material: Mat;
  modifiers: string[];
  datums: { letter: string; material: Mat }[];
  standard: GdtStandard;
}

function fcfForm(e: FcfEntity): FcfForm {
  const ds = [...(e.datums ?? [])];
  return {
    symbol: e.symbol,
    zone: !!e.zone_diameter,
    value: e.value ?? '',
    material: e.material ?? '',
    modifiers: e.modifiers ?? [],
    datums: [0, 1, 2].map((i) => ({ letter: ds[i]?.letter ?? '', material: ds[i]?.material ?? '' })),
    standard: e.standard ?? 'unknown',
  };
}

function fcfFields(f: FcfForm): Built {
  if (!isDec(f.value.trim())) return { fields: {}, issue: 'dr.ann.issue.dec' };
  if (f.modifiers.length > 4) return { fields: {}, issue: 'dr.ann.issue.modifiers' };
  const filled = f.datums.map((d) => d.letter.trim() !== '');
  if (filled.some((x, i) => x && filled.slice(0, i).some((y) => !y))) return { fields: {}, issue: 'dr.ann.issue.datumOrder' };
  const datums = f.datums.filter((d) => d.letter.trim()).map((d) => ({ letter: d.letter.trim(), material: d.material || null }));
  if (datums.some((d) => !DATUM_LETTER_PATTERN.test(d.letter))) return { fields: {}, issue: 'dr.ann.issue.datum' };
  return { fields: { symbol: f.symbol, zone_diameter: f.zone, value: f.value.trim(), material: f.material || null, modifiers: f.modifiers, datums, standard: f.standard }, issue: null };
}

function FcfFormView({ e, ctx }: { e: FcfEntity; ctx: PanelCtx }) {
  const { t } = useI18n();
  const ro = !ctx.canEdit;
  const [f, setF] = useState<FcfForm>(() => fcfForm(e));
  useEffect(() => setF(fcfForm(e)), [e]);
  const set = (p: Partial<FcfForm>) => setF((x) => ({ ...x, ...p }));
  return (
    <Frame title={t('dr.ann.reading')}>
      <Select label={t('dr.ann.symbol')} value={f.symbol} options={GDT_SYMBOLS} disabled={ro} onChange={(v) => set({ symbol: v })} render={(v) => `${GDT_GLYPHS[v]} ${t(`dr.ann.gdt.${v}`)}`} />
      <div className="dr-grid2">
        <DecInput label={t('dr.ann.value')} value={f.value} required disabled={ro} onChange={(v) => set({ value: v })} />
        <Select label={t('dr.ann.material')} value={f.material} options={MATERIAL} disabled={ro} onChange={(v) => set({ material: v })} render={(v) => (v ? `(${v})` : t('dr.ann.none'))} />
      </div>
      <Check label={t('dr.ann.zone')} checked={f.zone} disabled={ro} onChange={(v) => set({ zone: v })} />
      <div className="dr-row wrap" role="group" aria-label={t('dr.ann.modifiers')}>
        <span className="faint small">{t('dr.ann.modifiers')}</span>
        {GDT_MODIFIERS.map((m) => (
          <Check key={m} label={m} checked={f.modifiers.includes(m)} disabled={ro} onChange={(on) => set({ modifiers: on ? [...f.modifiers, m] : f.modifiers.filter((x) => x !== m) })} />
        ))}
      </div>
      {f.datums.map((d, i) => (
        <div key={i} className="dr-grid2">
          <label className="field dr-field">
            <span>{t('dr.ann.datumN', { n: i + 1 })}</span>
            <input className="input sm mono" value={d.letter} maxLength={3} disabled={ro} aria-invalid={(!!d.letter.trim() && !DATUM_LETTER_PATTERN.test(d.letter.trim())) || undefined} onChange={(ev) => set({ datums: f.datums.map((x, j) => (j === i ? { ...x, letter: ev.target.value.toUpperCase() } : x)) })} />
          </label>
          <Select label={t('dr.ann.material')} value={d.material} options={MATERIAL} disabled={ro} onChange={(v) => set({ datums: f.datums.map((x, j) => (j === i ? { ...x, material: v } : x)) })} render={(v) => (v ? `(${v})` : t('dr.ann.none'))} />
        </div>
      ))}
      <Select label={t('dr.ann.standard')} value={f.standard} options={['ISO1101', 'ASME_Y14.5', 'unknown'] as const} disabled={ro} onChange={(v) => set({ standard: v })} render={(v) => (v === 'unknown' ? t('dr.ann.unknown') : v)} />
      <CorrectBar built={fcfFields(f)} e={e} ctx={ctx} />
    </Frame>
  );
}

// ─── roughness ─────────────────────────────────────────────────────────────

interface RghForm {
  parameter: string;
  value: string;
  unit: 'µm' | 'mm';
  process: RoughnessProcess;
  lay: '' | RoughnessLay;
  cutoff: string;
  limit: '' | 'U' | 'L';
  method: string;
  allAround: boolean;
  standard: RoughnessStandard;
}

function rghForm(e: RoughnessEntity): RghForm {
  return {
    parameter: e.parameter,
    value: e.value ?? '',
    unit: e.unit ?? 'µm',
    process: e.process ?? 'any',
    lay: e.lay ?? '',
    cutoff: e.cutoff ?? '',
    limit: e.limit ?? '',
    method: e.method ?? '',
    allAround: !!e.all_around,
    standard: e.standard ?? 'unknown',
  };
}

function rghFields(f: RghForm): Built {
  if (!isDec(f.value.trim())) return { fields: {}, issue: 'dr.ann.issue.dec' };
  const cutoff = optDec(f.cutoff);
  if (cutoff === false) return { fields: {}, issue: 'dr.ann.issue.dec' };
  return {
    fields: { parameter: f.parameter, value: f.value.trim(), unit: f.unit, process: f.process, lay: f.lay || null, cutoff, limit: f.limit || null, method: f.method, all_around: f.allAround, standard: f.standard },
    issue: null,
  };
}

function RoughnessFormView({ e, ctx }: { e: RoughnessEntity; ctx: PanelCtx }) {
  const { t } = useI18n();
  const ro = !ctx.canEdit;
  const [f, setF] = useState<RghForm>(() => rghForm(e));
  useEffect(() => setF(rghForm(e)), [e]);
  const set = (p: Partial<RghForm>) => setF((x) => ({ ...x, ...p }));
  const params: readonly string[] = (ROUGHNESS_PARAMETERS as readonly string[]).includes(f.parameter) ? ROUGHNESS_PARAMETERS : [f.parameter, ...ROUGHNESS_PARAMETERS];
  return (
    <Frame title={t('dr.ann.reading')}>
      <div className="dr-grid2">
        <Select label={t('dr.ann.parameter')} value={f.parameter} options={params} disabled={ro} onChange={(v) => set({ parameter: v })} />
        <DecInput label={t('dr.ann.value')} value={f.value} required disabled={ro} onChange={(v) => set({ value: v })} />
        <Select label={t('dr.ann.unit')} value={f.unit} options={['µm', 'mm'] as const} disabled={ro} onChange={(v) => set({ unit: v })} />
        <Select label={t('dr.ann.limit')} value={f.limit} options={['', 'U', 'L'] as const} disabled={ro} onChange={(v) => set({ limit: v })} render={(v) => v || t('dr.ann.none')} />
        <DecInput label={t('dr.ann.cutoff')} value={f.cutoff} disabled={ro} onChange={(v) => set({ cutoff: v })} />
        <Select label={t('dr.ann.lay')} value={f.lay} options={['', ...ROUGHNESS_LAYS] as const} disabled={ro} onChange={(v) => set({ lay: v })} render={(v) => v || t('dr.ann.none')} />
      </div>
      <Select label={t('dr.ann.process')} value={f.process} options={ROUGHNESS_PROCESSES} disabled={ro} onChange={(v) => set({ process: v })} render={(v) => t(`dr.ann.process.${v}`)} />
      <label className="field dr-field">
        <span>{t('dr.ann.method')}</span>
        <input className="input sm" value={f.method} maxLength={80} disabled={ro} onChange={(ev) => set({ method: ev.target.value })} />
      </label>
      <Check label={t('dr.ann.allAround')} checked={f.allAround} disabled={ro} onChange={(v) => set({ allAround: v })} />
      <Select label={t('dr.ann.standard')} value={f.standard} options={['ISO1302', 'ISO21920', 'GB/T131', 'unknown'] as const} disabled={ro} onChange={(v) => set({ standard: v })} render={(v) => (v === 'unknown' ? t('dr.ann.unknown') : v)} />
      <CorrectBar built={rghFields(f)} e={e} ctx={ctx} />
    </Frame>
  );
}

// ─── datum ─────────────────────────────────────────────────────────────────

function DatumFormView({ e, ctx }: { e: DatumEntity; ctx: PanelCtx }) {
  const { t } = useI18n();
  const [letter, setLetter] = useState(e.letter);
  useEffect(() => setLetter(e.letter), [e.letter]);
  const ok = DATUM_SYMBOL_PATTERN.test(letter.trim());
  return (
    <Frame title={t('dr.ann.reading')}>
      <label className="field dr-field">
        <span>{t('dr.ann.letter')}</span>
        <input className="input sm mono" value={letter} maxLength={2} disabled={!ctx.canEdit} aria-invalid={!ok || undefined} onChange={(ev) => setLetter(ev.target.value.toUpperCase())} />
      </label>
      <CorrectBar built={ok ? { fields: { letter: letter.trim() }, issue: null } : { fields: {}, issue: 'dr.ann.issue.datumSymbol' }} e={e} ctx={ctx} />
    </Frame>
  );
}

/** Semantic editors of a dimension (reading, and drive geometry when the server would take it: a diameter / radius
 * bound to the circles / arcs it measures) or a symbol annotation. */
export function AnnotationEditor({ e, ctx }: { e: DimensionEntity | AnnotationEntity; ctx: PanelCtx }) {
  switch (e.type) {
    case 'dimension':
      return (
        <>
          <DimensionSemantics d={e} ctx={ctx} />
          {(e.dimtype === 'diameter' || e.dimtype === 'radius') && drivenTargets(e, ctx.content.entities) && <DriveGeometry d={e} ctx={ctx} />}
        </>
      );
    case 'fcf':
      return <FcfFormView e={e} ctx={ctx} />;
    case 'roughness':
      return <RoughnessFormView e={e} ctx={ctx} />;
    case 'datum':
      return <DatumFormView e={e} ctx={ctx} />;
  }
}
