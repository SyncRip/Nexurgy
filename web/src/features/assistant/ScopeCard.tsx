// The request scope (task 11-05-intent-scope-delivery, IS-R02 / IS-R09; CAP-01): what the main agent understood a
// request to ask, decided before any work started (`request.scope` of the request's main-agent turn, scope/1). Fidelity
// and structure are two separate facts, each with its basis; then what the request names (a whole product, a part, one
// piece), the components, what was left out, the overall scale, the requested names, the reused revisions and the
// deliverables. Every value the AI adopted itself (Turbo) is listed as an AI decision.
// A switch (structure, fidelity, solid / surface, a deliverable) asks once, then sends a NEW request (X-01): the
// original words plus the choice in their language, the same target, references and frozen choices, and the choice as
// a structured `scope_choices` the server holds the declared scope to. The original request and its result stay. A
// switch of a failed or partial request recovers its failure (RC09-A01): the confirmation shows the impact preview and
// the send carries `recovery`.
// The overall size, the orientation, a solid's thickness and the material are structured values (RC-05, D5 / D6):
// numeric and select controls with their units, checked in the control, shown old → new before the one send and sent
// as `scope_choices` (they win over the words; the server refuses an invalid value before any write). Anything else (a
// component to leave out, what a thickness means) is one adjustment line in the person's own words, sent the same way:
// generic controls and free text, never product-specific controls (A01-11).

import { Bot, Boxes, PackageCheck, Repeat2 } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { isOrchestratorTurn, type AiAxis, type AiOperation, type AiRef, type AiScopeChoices, type AiSendBody } from '../../api/assistant';
import { featureEnabled, useCapabilities } from '../../api/capabilities';
import { Chip } from '../../components/ui/Badges';
import { ConfirmDialog } from '../../components/ui/Dialog';
import { useI18n } from '../../i18n/I18nProvider';
import { useAssistantSession } from './AssistantProvider';
import { AsError } from './common';
import { enhancerEnabled, mergeScopeChoices } from './EnhanceReview';
import { RecoveryPreview } from './FollowUpActions';
import { recoveryPlanRefused, recoveryTarget, shownRecoveryPlan } from './followUps';
import { newRequestId } from './model';

export type ScopeFidelity = 'display_concept' | 'functional_concept' | 'engineering';
export type ScopeStructure = 'single_part' | 'assembly';
export type ScopeTopology = 'solid' | 'surface';
export type ScopeItem = 'drawings' | 'process' | 'quote';
export type ScopeItemState = 'included' | 'excluded' | 'default';

export interface AiScope {
  fidelity: ScopeFidelity;
  fidelity_basis: string;
  /** CAP-01 (absent on older scopes): a whole product made of components, one part of a product, or one piece asked. */
  product_intent?: 'whole_product' | 'part' | 'one_piece' | null;
  structure: ScopeStructure;
  structure_basis: string;
  components: { name: string; role: string; count: number; separate: boolean; basis?: string }[];
  topology: 'solid' | 'surface' | 'mixed';
  scale: { overall_mm: number[]; basis: string };
  /** `origin` (K15): the earlier request of the person whose words decided the item (absent: this request's own). */
  deliverables: Partial<Record<ScopeItem, { state: ScopeItemState; source: 'choice' | 'user_text' | 'project_default'; quote: string;
    origin?: { operation_id: string; message_id: string } }>>;
  /** K15 (absent on older scopes): the person's earlier requests on the same object whose words this scope keeps. */
  lineage?: { operation_id: string; message_id: string }[];
  /** `instances` (RC-01, absent on older scopes): instance names the person requested, literal like the others. */
  names: { assembly: string | null; parts: Record<string, string>; instances?: string[] };
  reuse: { part_id: string | null; revision_id: string | null; binding: 'exact' | 'failed'; ref: string; label: string; reason?: string }[];
  reuse_only: boolean;
  omitted: string[];
  assumptions: string[];
  capability: { verdict: 'supported' | 'partial' | 'unsupported'; missing: string[] };
  enhancement_id: string | null;
  /** `reused` counts every reused definition (an exact revision or an earlier build), `exact` the exact ones (absent
   * on older scopes, whose `reused` counted only those). */
  reuse_result?: { built: number; reused: number; exact?: number; bindings: { ref: string; reused: boolean }[] };
  /** RC-05 (absent on older scopes): the orientation and a solid's thickness the request states (a structured choice
   * wins), the material with where it comes from (an AI assumption is never the person's requirement). */
  orientation?: { front: AiAxis; up: AiAxis } | null;
  thickness_mm?: number | null;
  material?: { value: string | null; source: 'user_text' | 'choice' | 'ai_assumption' | 'unknown'; quote: string };
}

/** The structured values of the scope card (RC-05, D5 / D6), sent as `scope_choices`. */
export type ScopeValues = Pick<AiScopeChoices, 'scale_mm' | 'orientation' | 'thickness_mm' | 'material'>;
export type ScopeValueField = keyof ScopeValues;

export type ScopeChange = { structure: ScopeStructure } | { fidelity: ScopeFidelity } | { topology: ScopeTopology }
  | { item: ScopeItem; state: 'included' | 'excluded' } | { values: ScopeValues; was: ScopeValues } | { note: string };

const ITEMS: ScopeItem[] = ['drawings', 'process', 'quote'];
const VALUE_FIELDS: ScopeValueField[] = ['scale_mm', 'orientation', 'thickness_mm', 'material'];
const AXES: AiAxis[] = ['+X', '-X', '+Y', '-Y', '+Z', '-Z'];
const FIDELITIES: ScopeFidelity[] = ['display_concept', 'functional_concept', 'engineering'];
const CJK = /[㐀-鿿]/;
// In the request's own language and in the words the server's deterministic parsers read (services/scope.py,
// services/deliverables.py, the prompt enhancer's sentences): the line is part of the new request the person sees.
const SAY = {
  zh: {
    assembly: '改为装配体：各部件分别建模后装配。', single_part: '改为一个整体零件（一体）。',
    display_concept: '按展示概念模型的精度做。', functional_concept: '按功能原理概念的精度做。', engineering: '按可制造的工程级细节做。',
    solid: '形体：有厚度的封闭实体。', surface: '形体：零厚度的开放曲面。',
    excluded: { drawings: '不要生成图纸。', process: '不要工艺。', quote: '不要报价。' },
    included: { drawings: '需要出工程图纸。', process: '需要编制工艺路线。', quote: '需要出报价。' },
    value: { scale_mm: '整体尺寸（长 × 宽 × 高）', orientation: '朝向（模型坐标系，Z 向上）', thickness_mm: '厚度（实体）', material: '材料' },
    changed: (label: string, value: string, was: string) => `${label}改为 ${value}（原为 ${was || '未指定'}）。`,
    axes: (front: string, up: string) => `前方 ${front}，上方 ${up}`,
  },
  en: {
    assembly: 'Make it an assembly: model each component as a separate part, then assemble them.',
    single_part: 'Make it one single part (one piece).',
    display_concept: 'Make it a display concept.', functional_concept: 'Make it a functional concept.',
    engineering: 'Make it engineering-grade, with manufacturable detail.',
    solid: 'Body: a closed solid with thickness.', surface: 'Body: an open surface (zero thickness).',
    excluded: { drawings: 'Do not produce drawings.', process: 'No process plan.', quote: 'No quote.' },
    included: { drawings: 'Also produce engineering drawings.', process: 'Also produce a process plan.', quote: 'Also include a quote.' },
    value: { scale_mm: 'Overall size (L × W × H)', orientation: 'Orientation (model frame, Z up)', thickness_mm: 'Thickness (solid)', material: 'Material' },
    changed: (label: string, value: string, was: string) => `${label}: ${value} (was ${was || 'not set'}).`,
    axes: (front: string, up: string) => `front ${front}, up ${up}`,
  },
} as const;

/** A structured value in the words of the request's language ("" when not set). */
export function shownValue(field: ScopeValueField, values: ScopeValues, zh: boolean): string {
  const say = zh ? SAY.zh : SAY.en;
  const { scale_mm, orientation, thickness_mm, material } = values;
  return field === 'scale_mm' ? (scale_mm ? `${scale_mm.join(' × ')} mm` : '')
    : field === 'orientation' ? (orientation ? say.axes(orientation.front, orientation.up) : '')
      : field === 'thickness_mm' ? (thickness_mm ? `${thickness_mm} mm` : '') : material ?? '';
}

/** The scope's current structured values (what the card shows, the "old" side of a change). */
export function currentValues(scope: AiScope): ScopeValues {
  const size = scope.scale.overall_mm;
  return {
    ...(size.length === 3 ? { scale_mm: [size[0], size[1], size[2]] as [number, number, number] } : {}),
    ...(scope.orientation ? { orientation: scope.orientation } : {}),
    ...(scope.thickness_mm ? { thickness_mm: scope.thickness_mm } : {}),
    ...(scope.material?.value ? { material: scope.material.value } : {}),
  };
}

/** The text fields of the structured controls (each as typed; numbers in mm). */
export interface ValuesDraft { l: string; w: string; h: string; front: AiAxis | ''; up: AiAxis | ''; thickness: string; material: string }
export type ValuesError = 'size' | 'number' | 'orientation' | 'axes';

export function valuesDraft(scope: AiScope): ValuesDraft {
  const v = currentValues(scope);
  const [l, w, h] = v.scale_mm ? v.scale_mm.map(String) : ['', '', ''];
  return { l, w, h, front: v.orientation?.front ?? '', up: v.orientation?.up ?? '', thickness: v.thickness_mm ? String(v.thickness_mm) : '',
    material: v.material ?? '' };
}

/** A length typed in mm: a plain decimal above zero, else null (another unit, a sign or a word is refused). */
function mm(text: string): number | null {
  const v = text.trim();
  return /^\d+(\.\d+)?$/.test(v) && Number(v) > 0 ? Number(v) : null;
}

/** The change the controls describe — only the values that differ from the scope's, with their old values — or why the
 * values cannot be sent (blocked in the control; the server refuses them too). A blank control changes nothing. */
export function readValues(scope: AiScope, d: ValuesDraft): { change: { values: ScopeValues; was: ScopeValues } | null; errors: ValuesError[] } {
  const errors: ValuesError[] = [];
  const next: ScopeValues = {};
  const sizes = [d.l, d.w, d.h];
  if (sizes.some((x) => x.trim())) {
    const got = sizes.map(mm);
    if (sizes.some((x) => !x.trim())) errors.push('size');
    else if (got.some((x) => x === null)) errors.push('number');
    else next.scale_mm = got as [number, number, number];
  }
  if (d.thickness.trim()) {
    const got = mm(d.thickness);
    if (got === null) errors.push('number');
    else next.thickness_mm = got;
  }
  if (Boolean(d.front) !== Boolean(d.up)) errors.push('orientation');
  else if (d.front && d.up) {
    if (d.front[1] === d.up[1]) errors.push('axes');
    else next.orientation = { front: d.front, up: d.up };
  }
  if (d.material.trim()) next.material = d.material.trim();
  if (errors.length) return { change: null, errors: [...new Set(errors)] };
  const now = currentValues(scope);
  const values: ScopeValues = {};
  const was: ScopeValues = {};
  for (const field of VALUE_FIELDS) {
    if (next[field] === undefined || JSON.stringify(next[field]) === JSON.stringify(now[field])) continue;
    Object.assign(values, { [field]: next[field] });
    if (now[field] !== undefined) Object.assign(was, { [field]: now[field] });
  }
  return { change: Object.keys(values).length ? { values, was } : null, errors };
}

/** The structured choice of a switch (sent as `scope_choices`; services/scope.py holds the declared scope to it); an
 * adjustment line has none: its words are the request. */
export function scopeChoiceOf(change: ScopeChange): AiScopeChoices | null {
  return 'structure' in change ? { structure: change.structure } : 'fidelity' in change ? { fidelity: change.fidelity }
    : 'topology' in change ? { topology: change.topology } : 'item' in change ? { deliverables: { [change.item]: change.state } }
      : 'values' in change ? { ...change.values } : null;
}

/** The scope of a main-agent turn (null for other operations or before it was declared). */
export function requestScope(op: Pick<AiOperation, 'kind' | 'request'> | undefined): AiScope | null {
  const scope = (op?.request as { scope?: unknown } | undefined)?.scope;
  return op && isOrchestratorTurn(op) && scope && typeof scope === 'object' ? (scope as AiScope) : null;
}

/** The line a switch adds, in the language of the person's original words. */
export function switchLine(original: string, change: ScopeChange): string {
  if ('note' in change) return change.note.trim();
  const zh = CJK.test(original);
  const say = zh ? SAY.zh : SAY.en;
  if ('values' in change) {
    return VALUE_FIELDS.filter((f) => change.values[f] !== undefined)
      .map((f) => say.changed(say.value[f], shownValue(f, change.values, zh), shownValue(f, change.was, zh))).join(zh ? '' : ' ');
  }
  return 'structure' in change ? say[change.structure] : 'fidelity' in change ? say[change.fidelity]
    : 'topology' in change ? say[change.topology] : say[change.state][change.item];
}

/** The re-planning request text of a switch: the person's original words, then the choice in their language. */
export function switchText(original: string, change: ScopeChange): string {
  return `${original.trim()}\n${switchLine(original, change)}`.trim();
}

/** What a request froze that a switch sends again (as an edit-and-rerun does, services/checkpoints.RERUN_OPTIONS). */
interface Frozen {
  text: string; target: AiRef | null; references: AiRef[]; model_config_id?: string | null; revise?: boolean | null;
  reuse_earlier_builds?: boolean | null; requested_execution_policy?: 'standard' | 'turbo' | null; scope_choices?: AiScopeChoices | null;
  scope_choices_own?: AiScopeChoices | null; enhancement_id?: string | null;
}

/** The new request of a switch (X-01): the original words plus the choice, the same target and references, the frozen
 * choices (explicit policy, model, revise, reuse of earlier builds, the enhancement while that feature is on, so its
 * suggested sentences stay marked as suggestions) and the person's own earlier structured choices with this one (an
 * enhancement's quick choices are derived again from the text, RC06-A06). */
export function switchBody(request: AiOperation['request'], change: ScopeChange, requestId: string, enhancer = true): AiSendBody & { reuse_earlier_builds?: boolean } {
  const r = request as unknown as Frozen;
  const targetKey = r.target?.key ?? null;
  const choices = mergeScopeChoices(r.scope_choices_own ?? r.scope_choices, scopeChoiceOf(change));
  return {
    client_request_id: requestId, text: switchText(r.text, change), operation: 'auto', target_key: targetKey,
    reference_keys: [...new Set((r.references ?? []).map((ref) => ref.key).filter((key) => key && key !== targetKey))],
    auto_references: false,
    ...(r.model_config_id ? { model_config_id: r.model_config_id } : {}),
    ...(r.requested_execution_policy ? { execution_policy: r.requested_execution_policy } : {}),
    ...(typeof r.revise === 'boolean' ? { revise: r.revise } : {}),
    ...(typeof r.reuse_earlier_builds === 'boolean' ? { reuse_earlier_builds: r.reuse_earlier_builds } : {}),
    ...(enhancer && r.enhancement_id ? { enhancement_id: r.enhancement_id } : {}),
    ...(choices ? { scope_choices: choices } : {}),
  };
}

/** A request that changes existing objects (an exact revision or a selection on one is its target). */
export function editsExisting(request: AiOperation['request']): boolean {
  const kind = (request as unknown as Frozen).target?.kind;
  return kind === 'part_revision' || kind === 'cad_selection' || kind === 'assembly_revision';
}

type SwitchKey = 'scope.switch.assembly' | 'scope.switch.single_part' | 'scope.switch.solid' | 'scope.switch.surface';

/** The structure and solid / surface switches a scope offers: generic choices only (never product-specific controls).
 * Surfaces are offered only while surface bodies can be built, and for one part (surface parts are never assembled);
 * the structure is not, on a change of existing objects (it keeps what it changes). */
export function switches(scope: AiScope, surfaces: boolean, edits = false): { change: ScopeChange; key: SwitchKey }[] {
  const out: { change: ScopeChange; key: SwitchKey }[] = edits ? [] : [scope.structure === 'assembly'
    ? { change: { structure: 'single_part' }, key: 'scope.switch.single_part' }
    : { change: { structure: 'assembly' }, key: 'scope.switch.assembly' }];
  if (scope.topology !== 'solid') out.push({ change: { topology: 'solid' }, key: 'scope.switch.solid' });
  else if (surfaces && scope.structure === 'single_part') out.push({ change: { topology: 'surface' }, key: 'scope.switch.surface' });
  return out;
}

export function ScopeCard({ op, actions = false }: { op: AiOperation | undefined; actions?: boolean }) {
  const { t, lang } = useI18n();
  const scope = requestScope(op);
  if (!op || !scope) return null;
  const items = ITEMS.filter((item) => scope.deliverables[item]);
  const size = scope.scale.overall_mm.length ? scope.scale.overall_mm.map((v) => String(Math.round(v * 10) / 10)).join(' × ') : '';
  const partNames = Object.entries(scope.names.parts);
  const instanceNames = scope.names.instances ?? [];
  const reuseResult = scope.reuse_result;
  const exact = reuseResult ? reuseResult.exact ?? reuseResult.reused : 0;
  const cap = scope.capability;
  const zh = lang === 'zh';
  const chosen = (op.request as { scope_choices?: AiScopeChoices | null }).scope_choices ?? {};
  const mark = (field: ScopeValueField) => (chosen[field] !== undefined ? <span className="tag">{t('scope.chosen')}</span> : null);
  const values = currentValues(scope);
  const card = (onSwitch: ((change: ScopeChange) => void) | null, footer: ReactNode) => (
    <section className="as-design-plan as-scope" aria-label={t('scope.title')}>
      <div className="as-design-heading">
        <Boxes aria-hidden />
        <strong>{t('scope.title')}</strong>
        <Chip tone="accent" title={scope.fidelity_basis}>{t('scope.fidelity')}: {t(`scope.fidelity.${scope.fidelity}`)}</Chip>
        <Chip tone="measure" title={scope.structure_basis}>{t('scope.structure')}: {t(`scope.structure.${scope.structure}`)}</Chip>
        {scope.product_intent && <Chip tone="measure">{t(`scope.intent.${scope.product_intent}`)}</Chip>}
        {scope.topology !== 'solid' && <Chip tone="measure">{t(`scope.topology.${scope.topology}`)}</Chip>}
        {cap.verdict !== 'supported' && <Chip tone={cap.verdict === 'unsupported' ? 'err' : 'warn'}>{t(`scope.capability.${cap.verdict}`)}</Chip>}
      </div>
      <p className="small faint as-design-copy">{t('scope.fidelity')}: {scope.fidelity_basis}</p>
      <p className="small faint as-design-copy">{t('scope.structure')}: {scope.structure_basis}</p>
      {cap.missing.length > 0 && (
        <p className="small as-design-copy" role={cap.verdict === 'unsupported' ? 'alert' : undefined}>
          {t('scope.missing')}: {cap.missing.map((m) => (m === 'surface_bodies' ? t('scope.missing.surface_bodies') : m)).join(', ')}
        </p>
      )}
      {scope.components.length > 0 && (
        <div className="small"><strong>{t('scope.components')}</strong>
          <ul className="as-design-decisions">
            {scope.components.map((c) => (
              <li key={c.name} title={c.basis || undefined}>
                {c.name}{c.count > 1 ? ` ×${c.count}` : ''}{c.role ? ` — ${c.role}` : ''}{c.separate ? '' : ` (${t('scope.component.fused')})`}
              </li>
            ))}
          </ul>
        </div>
      )}
      {scope.omitted.length > 0 && <p className="small as-design-copy">{t('scope.omitted')}: {scope.omitted.join(', ')}</p>}
      {/* a chosen size's basis is the person's choice: its tag says so (the server records that in English) */}
      {size && <p className="small as-design-copy">{t('scope.scale')}: {t('scope.scale.value', { size })}{scope.scale.basis && chosen.scale_mm === undefined ? ` — ${scope.scale.basis}` : ''} {mark('scale_mm')}</p>}
      {values.orientation && <p className="small as-design-copy">{t('scope.orientation')}: {shownValue('orientation', values, zh)} {mark('orientation')}</p>}
      {values.thickness_mm && <p className="small as-design-copy">{t('scope.thickness')}: {shownValue('thickness_mm', values, zh)} {mark('thickness_mm')}</p>}
      {scope.material && (
        <p className="small as-design-copy" data-material-source={scope.material.source}>
          {t('scope.material')}: {scope.material.value ?? t('scope.material.unknown')} <span className="tag">{t(`scope.material.source.${scope.material.source}`)}</span>
          {scope.material.quote && <span className="faint"> “{scope.material.quote}”</span>}
        </p>
      )}
      {(scope.names.assembly || partNames.length > 0 || instanceNames.length > 0) && (
        <p className="small as-design-copy">
          {t('scope.names')}: {[scope.names.assembly && t('scope.names.assembly', { name: scope.names.assembly }),
            ...partNames.map(([component, name]) => `${component} → ${name}`),
            instanceNames.length > 0 && t('scope.names.instances', { names: instanceNames.join(', ') })].filter(Boolean).join('; ')}
        </p>
      )}
      {scope.reuse.length > 0 && (
        <div className="small"><strong><Repeat2 aria-hidden /> {t('scope.reuse')}</strong>{scope.reuse_only && <span className="tag">{t('scope.reuseOnly')}</span>}
          <ul className="as-design-decisions">
            {scope.reuse.map((b) => (
              <li key={b.ref}>{b.label} · {b.binding === 'exact' ? t('scope.reuse.exact') : t('scope.reuse.failed', { reason: b.reason ?? '' })}</li>
            ))}
          </ul>
          {reuseResult && <p className="faint">{t('scope.reuse.result', { built: reuseResult.built, reused: reuseResult.reused, exact,
            earlier: reuseResult.reused - exact })}</p>}
        </div>
      )}
      <div className="small"><strong><PackageCheck aria-hidden /> {t('scope.deliverables')}</strong>
        {(scope.lineage?.length ?? 0) > 0 && <p className="faint as-design-copy">{t('scope.lineage', { n: scope.lineage!.length })}</p>}
        {items.length === 0 ? <p className="faint as-design-copy">{t('scope.deliverables.none')}</p> : (
          <ul className="as-design-decisions">
            {items.map((item) => {
              const d = scope.deliverables[item]!;
              const next = d.state === 'excluded' ? 'included' : 'excluded';
              return (
                <li key={item} className="as-design-decision-line" data-scope-item={item} data-scope-state={d.state}>
                  <span>{t(`scope.item.${item}`)}</span>
                  <span className="tag">{t(`scope.state.${d.state}`)}</span>
                  {d.quote && <span className="faint">“{d.quote}”</span>}
                  {d.origin && <span className="tag">{t('scope.inherited')}</span>}
                  {onSwitch && <button type="button" className="btn sm ghost" onClick={() => onSwitch({ item, state: next })}>
                    {t(next === 'excluded' ? 'scope.remove' : 'scope.include')}
                  </button>}
                </li>
              );
            })}
          </ul>
        )}
      </div>
      {scope.assumptions.length > 0 && (
        <details className="as-design-history">
          <summary><Bot aria-hidden /> {t('scope.assumptions', { n: scope.assumptions.length })}</summary>
          <ul className="as-design-decisions small">{scope.assumptions.map((line) => <li key={line} className="as-design-copy">{line}</li>)}</ul>
        </details>
      )}
      {footer}
    </section>
  );
  return actions ? <ScopeSwitches op={op} scope={scope} card={card} /> : card(null, null);
}

/** The switches with their one confirmation, then the new request (needs the assistant session). */
function ScopeSwitches({ op, scope, card }: {
  op: AiOperation; scope: AiScope; card: (onSwitch: (change: ScopeChange) => void, footer: ReactNode) => ReactNode;
}) {
  const { t } = useI18n();
  const { store } = useAssistantSession();
  const caps = useCapabilities();
  const surfaces = featureEnabled('surface_bodies', caps);
  const recovering = store.detail ? recoveryTarget({ id: op.message_id, operation_id: op.id }, store.detail) : null;
  const [note, setNote] = useState('');
  const [pending, setPending] = useState<{ change: ScopeChange; requestId: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [sent, setSent] = useState(false);
  const ask = (change: ScopeChange) => { setError(null); setSent(false); setPending({ change, requestId: newRequestId() }); };
  const send = async () => {
    if (!pending || busy) return;
    setBusy(true);
    setError(null);
    try {
      // The same client_request_id on a retry: the server answers with the request it already stored (no duplicate).
      await store.send(op.conversation_id, { ...switchBody(op.request, pending.change, pending.requestId, enhancerEnabled(caps)),
        ...(recovering ? { recovery: { of_operation: recovering.id, kind: 'follow_up' as const,
          expected_plan: shownRecoveryPlan(recovering.id, 'follow_up') } } : {}) });
      if ('note' in pending.change) setNote('');
      setPending(null);
      setSent(true);
    } catch (e) {
      // RC09-A01: not the plan shown any more (nothing was sent): the dialog's preview loads again and asks again
      if (!recovering || !recoveryPlanRefused(e, recovering.id, 'follow_up')) setError(e);
    } finally {
      setBusy(false);
    }
  };
  const footer = (
    <div className="as-design-actions">
      {switches(scope, surfaces, editsExisting(op.request)).map(({ change, key }) => (
        <button key={key} type="button" className="btn sm" onClick={() => ask(change)}>{t(key)}</button>
      ))}
      {FIDELITIES.filter((f) => f !== scope.fidelity).map((f) => (
        <button key={f} type="button" className="btn sm ghost" onClick={() => ask({ fidelity: f })}>
          {t('scope.switch.fidelity', { fidelity: t(`scope.fidelity.${f}`) })}
        </button>
      ))}
      <ScopeValuesForm key={JSON.stringify(currentValues(scope))} scope={scope} onAsk={ask} />
      <form className="as-design-actions" onSubmit={(e) => { e.preventDefault(); if (note.trim()) ask({ note }); }}>
        <input className="input sm" value={note} maxLength={300} aria-label={t('scope.adjust.label')}
          placeholder={t('scope.adjust.placeholder')} onChange={(e) => setNote(e.target.value)} />
        <button type="submit" className="btn sm ghost" disabled={!note.trim()}>{t('scope.adjust')}</button>
      </form>
      <span className="small faint" role="status">{sent ? t('scope.sent') : t('scope.switchHint')}</span>
      {pending && (
        <ConfirmDialog title={t('scope.confirm.title')} confirmLabel={t('scope.confirm.send')} busy={busy}
          body={<>
            {t('scope.confirm.body', { line: switchLine(op.request.text, pending.change) })}
            {recovering && <RecoveryPreview operationId={recovering.id} kind="follow_up" />}
          </>}
          error={error ? <AsError error={error} /> : undefined}
          onConfirm={() => void send()} onClose={() => { if (!busy) setPending(null); }} />
      )}
    </div>
  );
  return <>{card(ask, footer)}</>;
}

/** The structured controls (RC-05, D5 / D6): size L × W × H and a solid's thickness in mm, front and up axes of the model
 * frame, the material. Invalid values are named and block the send; only changed values are asked for. */
function ScopeValuesForm({ scope, onAsk }: { scope: AiScope; onAsk: (change: ScopeChange) => void }) {
  const { t } = useI18n();
  const [d, setD] = useState<ValuesDraft>(() => valuesDraft(scope));
  const { change, errors } = readValues(scope, d);
  const set = (patch: Partial<ValuesDraft>) => setD((old) => ({ ...old, ...patch }));
  const num = (key: 'l' | 'w' | 'h' | 'thickness', label: string) => (
    <input className="input sm" inputMode="decimal" size={5} value={d[key]} aria-label={label}
      aria-invalid={d[key].trim() !== '' && mm(d[key]) === null} onChange={(e) => set({ [key]: e.target.value })} />
  );
  const axis = (key: 'front' | 'up') => (
    <select className="input sm" value={d[key]} aria-label={t(`scope.values.${key}`)} onChange={(e) => set({ [key]: e.target.value as AiAxis | '' })}>
      <option value="">{t('scope.values.axisNone')}</option>
      {AXES.map((a) => <option key={a} value={a}>{a}</option>)}
    </select>
  );
  return (
    <form className="as-design-actions" aria-label={t('scope.values')} onSubmit={(e) => { e.preventDefault(); if (change) onAsk(change); }}>
      <span className="small">{t('scope.values.scale_mm')}</span>
      {num('l', t('scope.values.length'))}×{num('w', t('scope.values.width'))}×{num('h', t('scope.values.height'))}<span className="small faint">mm</span>
      <span className="small">{t('scope.values.orientation')}</span>{axis('front')}{axis('up')}
      {scope.topology !== 'surface' && <><span className="small">{t('scope.values.thickness_mm')}</span>{num('thickness', t('scope.values.thickness_mm'))}
        <span className="small faint">mm</span></>}
      <span className="small">{t('scope.material')}</span>
      <input className="input sm" value={d.material} maxLength={40} aria-label={t('scope.material')} onChange={(e) => set({ material: e.target.value })} />
      <button type="submit" className="btn sm ghost" disabled={!change}>{t('scope.values.apply')}</button>
      {errors.map((e) => <span key={e} className="small" role="alert">{t(`scope.values.invalid.${e}`)}</span>)}
    </form>
  );
}
