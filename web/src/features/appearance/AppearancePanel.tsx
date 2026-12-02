// Appearance panel of a part revision or an assembly revision: the current assignments (target, source, role,
// color, binding state; assignments that do not paint are warnings, never hidden), automatic coloring and clearing
// it, a color editor for the current selection (merge, or replace including finer manual colors) and the history
// with restore. Every write sends the seq it was made against; a conflict reloads and says so. An assembly also
// lists each definition's own part colors read-only (they are edited on the part, or overridden here). When the
// server has appearance writes turned off (a rollback) the panel only shows what is saved and says why.

import { AlertTriangle, Ban, Brush, CheckCircle2, CircleDashed, Clock, Eraser, FileInput, ListChecks, RotateCcw, Sparkles, WandSparkles, XCircle } from 'lucide-react';
import { useId, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import {
  APPEARANCE_INTENT_OPS, postAssemblyAppearance, postPartAppearance,
  type AppearanceAssignment, type AppearanceColor, type AppearanceIntentOp, type AppearanceLayerRevision, type AppearanceRegion, type AppearanceSource,
  type AppearanceTarget, type AppearanceView, type AppearanceWrite, type AssemblyAppearanceView, type BindingState, type MergeMode, type PartAppearanceView,
} from '../../api/appearance';
import type { Scene } from '../../api/assemblies';
import { featureEnabled, useCapabilities } from '../../api/capabilities';
import { isApiError } from '../../api/client';
import { partOutputPath } from '../../app/versionLinks';
import { Chip, type Tone } from '../../components/ui/Badges';
import { ErrorNotice, SkeletonRows } from '../../components/ui/States';
import { useToast } from '../../components/ui/Toast';
import { hasKey } from '../../i18n/core';
import { useI18n, type TFunction } from '../../i18n/I18nProvider';
import { findNode } from '../assembly/model';
import './appearance.css';
import { canonicalSrgb } from './srgb';
import { APPEARANCE_ERRORS, type AppearanceResource } from './hooks';
import { occurrencePaint, viewPaints } from './paint';
import { faceColor, finestRegion } from './targets';

export interface TargetOption {
  id: string;
  label: string;
  /** null: listed but not colorable on its own (`reason` says why). */
  target: AppearanceTarget | null;
  reason?: string;
  /** What the target shows now. */
  color?: AppearanceColor | null;
}

const SOURCE_TONE: Record<AppearanceSource, [Tone, ReactNode]> = {
  manual: ['accent', <Brush key="i" aria-hidden />],
  source: ['measure', <FileInput key="i" aria-hidden />],
  rule: ['ok', <ListChecks key="i" aria-hidden />],
  auto: ['pending', <Sparkles key="i" aria-hidden />],
  neutral: ['pending', <CircleDashed key="i" aria-hidden />],
};

const BINDING_TONE: Record<BindingState, [Tone, ReactNode]> = {
  resolved: ['ok', <CheckCircle2 key="i" aria-hidden />],
  stale: ['stale', <Clock key="i" aria-hidden />],
  ambiguous: ['warn', <AlertTriangle key="i" aria-hidden />],
  missing: ['err', <XCircle key="i" aria-hidden />],
  unsupported: ['warn', <Ban key="i" aria-hidden />],
};

/** Assembly auto / clear act on the assembly layer and on the automatic colors of its parts' own appearances. */
const ACT_HINTS = {
  part_revision: { auto: 'look.act.autoHint', clearAuto: 'look.act.clearAutoHint' },
  assembly_revision: { auto: 'look.asm.autoHint', clearAuto: 'look.asm.clearAutoHint' },
} as const;

/** Assembly: one definition's own part appearance, listed read-only. */
export interface PartLayerGroup {
  key: string;
  label: string;
  /** The part model workspace at that part revision, where these colors are edited. */
  to: string;
  layer: AppearanceLayerRevision;
  describe: (t: AppearanceTarget) => string;
}

/** Targets of a part's own appearance: its body, a face region of its map, or everything. */
const partTarget = (t: TFunction, regions: readonly AppearanceRegion[]) => (tg: AppearanceTarget) =>
  tg.region ? t('look.target.face', { region: regions.find((r) => r.id === tg.region)?.label || tg.region })
    : tg.scope === 'product-default' ? t('look.target.everything') : t('look.target.body');

/** Human name of a semantic role of the server's role vocabulary (ROLES in server/app/appearance/roles.py); a role this
 * client has no name for shows its key. */
export function roleLabel(t: TFunction, role: string): string {
  const key = `look.roleName.${role}`;
  return hasKey(key) ? t(key) : role;
}

function Swatch({ srgb, alpha }: { srgb: string; alpha?: number | null }) {
  // CSS colors are sRGB: the persisted hex is shown as is, no conversion.
  return <span className="look-swatch" style={{ background: srgb, opacity: alpha ?? 1 }} aria-hidden />;
}

function SourceChip({ source }: { source: AppearanceSource }) {
  const { t } = useI18n();
  const [tone, icon] = SOURCE_TONE[source] ?? SOURCE_TONE.neutral;
  return <Chip tone={tone} icon={icon} className="sm">{t(`look.source.${source}`)}</Chip>;
}

function BindingChip({ state }: { state: BindingState }) {
  const { t } = useI18n();
  const [tone, icon] = BINDING_TONE[state] ?? BINDING_TONE.stale;
  return <Chip tone={tone} icon={icon} className="sm">{t(`look.binding.${state}`)}</Chip>;
}

function ColorLine({ color }: { color: { srgb: string; alpha?: number | null } }) {
  return (
    <span className="look-color">
      <Swatch srgb={color.srgb} alpha={color.alpha} />
      <span className="mono small">{color.srgb}{color.alpha != null ? ` · ${Math.round(color.alpha * 100)}%` : ''}</span>
    </span>
  );
}

function AssignmentRow({ a, describe }: { a: AppearanceAssignment; describe: (t: AppearanceTarget) => string }) {
  const { t } = useI18n();
  const unresolved = a.binding.state !== 'resolved';
  return (
    <li className={`look-row ${unresolved ? 'warn' : ''}`}>
      <div className="look-row-target">{describe(a.target)}</div>
      <div className="look-row-meta">
        <ColorLine color={a} />
        <SourceChip source={a.source} />
        <BindingChip state={a.binding.state} />
        {a.role && <span className="faint small" title={a.role}>{t('look.role', { role: roleLabel(t, a.role) })}</span>}
      </div>
      {unresolved && a.binding.detail && <div className="small look-warn-text">{a.binding.detail}</div>}
    </li>
  );
}

function ColorEditor({ targets, neutral, busy, onApply }: {
  targets: TargetOption[];
  neutral: string;
  busy: boolean;
  onApply: (target: AppearanceTarget, srgb: string, alpha: number | undefined, mode: MergeMode) => void;
}) {
  const { t } = useI18n();
  const uid = useId();
  const first = targets.find((o) => o.target) ?? null;
  const [targetId, setTargetId] = useState(first?.id ?? null);
  const chosen = targets.find((o) => o.id === targetId && o.target) ?? first;
  const [hex, setHex] = useState(first?.color?.srgb ?? neutral);
  const [opacity, setOpacity] = useState(first?.color?.alpha != null ? Math.round(first.color.alpha * 100) : 100);
  const [mode, setMode] = useState<MergeMode>('merge');
  const srgb = canonicalSrgb(hex);
  const apply = () => {
    if (chosen?.target && srgb) onApply(chosen.target, srgb, opacity < 100 ? opacity / 100 : undefined, mode);
  };
  return (
    <section className="look-sec stack-sm" aria-label={t('look.edit.title')}>
      <h4>{t('look.edit.title')}</h4>
      <fieldset className="look-fieldset">
        <legend className="small strong">{t('look.edit.target')}</legend>
        {targets.map((o) => (
          <div key={o.id} className="look-target">
            <label className="check">
              <input type="radio" name={`${uid}-target`} checked={chosen?.id === o.id} disabled={!o.target || busy} onChange={() => setTargetId(o.id)} />
              <span>{o.label}</span>
            </label>
            {o.target && o.color && <span className="faint small look-now">{t('look.edit.now')} <ColorLine color={o.color} /></span>}
            {!o.target && o.reason && <p className="small look-warn-text" role="note">{o.reason}</p>}
          </div>
        ))}
      </fieldset>
      {chosen?.target && (
        <>
          <div className="look-color-row">
            <input type="color" className="look-picker" value={(srgb ?? '#000000').toLowerCase()} onChange={(e) => setHex(e.target.value.toUpperCase())} aria-label={t('look.edit.color')} disabled={busy} />
            <input className="input sm mono look-hex" value={hex} onChange={(e) => setHex(e.target.value)} aria-label={t('look.edit.hex')} aria-invalid={!srgb} disabled={busy} />
          </div>
          {!srgb && <p className="small look-warn-text">{t('look.edit.invalidHex')}</p>}
          <label className="look-opacity small">
            <span>{t('look.edit.opacity')} · <span className="mono">{opacity}%</span></span>
            <input type="range" min={5} max={100} step={5} value={opacity} onChange={(e) => setOpacity(Number(e.target.value))} disabled={busy} />
          </label>
          {opacity < 100 && <p className="faint small">{t('look.edit.opacityHint')}</p>}
          <fieldset className="look-fieldset">
            <legend className="small strong">{t('look.edit.mode')}</legend>
            {(['merge', 'replace'] as const).map((m) => (
              <label key={m} className="check look-mode">
                <input type="radio" name={`${uid}-mode`} checked={mode === m} onChange={() => setMode(m)} disabled={busy} />
                <span>
                  <strong>{t(`look.mode.${m}`)}</strong>
                  <span className="faint small"> {t(`look.mode.${m}Hint`)}</span>
                </span>
              </label>
            ))}
          </fieldset>
          <button type="button" className="btn sm primary" disabled={busy || !srgb} onClick={apply}>
            <Brush aria-hidden /> {t('look.edit.apply')}
          </button>
        </>
      )}
    </section>
  );
}

export function AppearancePanel<V extends AppearanceView>({ res, post, canEdit, targets, targetHint, describe, partLayers = [] }: {
  res: AppearanceResource<V>;
  post: (body: AppearanceWrite) => Promise<V>;
  canEdit: boolean;
  /** Editor targets of the current selection, the default first. */
  targets: TargetOption[];
  targetHint?: ReactNode;
  describe: (t: AppearanceTarget) => string;
  /** Assembly: each definition's own part appearance (the part layer under this assembly's colors). */
  partLayers?: PartLayerGroup[];
}) {
  const { t, tn, fmt } = useI18n();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [conflict, setConflict] = useState(false);
  // Turned off: nothing to edit. Not known yet (loading or unreadable switches): the controls stay (and keep what was
  // typed) but wait; a server predating the switch allows writes.
  const switches = useCapabilities();
  const writesOff = switches.status === 'ready' && !featureEnabled('appearance', switches);
  const editable = canEdit && !writesOff;
  const locked = busy || switches.status !== 'ready';
  const view = res.view;
  if (!view) return res.error ? <ErrorNotice error={res.error} onRetry={res.reload} /> : <SkeletonRows rows={3} cols={2} />;

  const send = async (body: Omit<AppearanceWrite, 'expected_seq'>) => {
    setBusy(true);
    setError(null);
    setConflict(false);
    try {
      const next = await post({ expected_seq: view.current?.seq ?? 0, ...body });
      res.set(next);
      toast(next.current ? t('look.saved', { seq: next.current.seq }) : t('look.updated'));
    } catch (e) {
      if (isApiError(e) && e.code === 'appearance_conflict') {
        setConflict(true);
        res.reload();
      } else {
        setError(e);
      }
    } finally {
      setBusy(false);
    }
  };

  const assignments = view.current?.assignments ?? [];
  // The server lists every assignment that does not paint once per view; older servers: count the listed rows.
  const diagnostics = view.diagnostics ?? [];
  const unresolved = view.diagnostics?.length
    ?? [...assignments, ...partLayers.flatMap((g) => g.layer.assignments)].filter((a) => a.binding.state !== 'resolved').length;
  const s = view.settings;
  const setting = s.auto_color === null ? (s.auto_color_effective ? 'look.chip.onDefault' : 'look.chip.off') : s.auto_color ? 'look.chip.on' : 'look.chip.off';
  const hints = ACT_HINTS[view.subject.kind];
  const opOf = (intent: Record<string, unknown> | null) => {
    const op = intent?.op;
    return typeof op === 'string' && (APPEARANCE_INTENT_OPS as readonly string[]).includes(op) ? t(`look.op.${op as AppearanceIntentOp}`) : null;
  };

  return (
    <div className="look stack-sm">
      <div className="look-head">
        <strong>{view.current ? t('look.revision', { seq: view.current.seq }) : t('look.title')}</strong>
        {!writesOff && <Chip tone={s.auto_color_effective ? 'ok' : 'pending'} icon={<Sparkles aria-hidden />} className="sm">{t(setting)}</Chip>}
      </div>
      {!view.current && <p className="faint small">{t(viewPaints(view) ? 'look.asm.partsOnly' : 'look.none')}</p>}
      {conflict && <p className="callout warn slim" role="alert">{t('look.conflict')}</p>}
      <ErrorNotice error={error} overrides={APPEARANCE_ERRORS} />
      {unresolved > 0 && (
        <div className="callout warn slim" role="status">
          <AlertTriangle aria-hidden />
          <div className="stack-sm">
            <span>{t('look.warn.count', { n: unresolved })}</span>
            {diagnostics.length > 0 && (
              <ul className="look-manifest">
                {diagnostics.map((d, i) => (
                  <li key={i}>
                    {describe(d.target)}{d.layer === 'part' && view.subject.kind === 'assembly_revision' ? ` · ${t('look.layer.part')}` : ''}
                    {' '}{d.state && <BindingChip state={d.state} />} <code className="error-code">{d.code}</code>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}

      {editable ? (
        <>
          {targetHint && <p className="faint small">{targetHint}</p>}
          <ColorEditor key={targets.map((o) => `${o.id}:${o.target ? 1 : 0}`).join('|')} targets={targets} neutral={view.profile.neutral} busy={locked}
            onApply={(target, srgb, alpha, mode) => void send({ op: 'assign', mode, assignments: [{ target, srgb, ...(alpha !== undefined ? { alpha } : {}) }] })} />
          <div className="row look-actions">
            <button type="button" className="btn sm" disabled={locked} onClick={() => void send({ op: 'auto' })} title={t(hints.auto)}>
              <WandSparkles aria-hidden /> {t('look.act.auto')}
            </button>
            <button type="button" className="btn sm" disabled={locked} onClick={() => void send({ op: 'clear_auto' })} title={t(hints.clearAuto)}>
              <Eraser aria-hidden /> {t('look.act.clearAuto')}
            </button>
          </div>
        </>
      ) : writesOff ? (
        <p className="callout slim" role="status">{t('look.off.note')}</p>
      ) : (
        <p className="faint small">{t('look.edit.readOnly')}</p>
      )}

      <section className="look-sec stack-sm">
        <h4>{t('look.list.title')}</h4>
        {assignments.length ? (
          <ul className="look-list">
            {assignments.map((a, i) => <AssignmentRow key={i} a={a} describe={describe} />)}
          </ul>
        ) : (
          <p className="faint small">{t('look.list.empty')}</p>
        )}
      </section>

      {partLayers.length > 0 && (
        <section className="look-sec stack-sm">
          <h4>{t('look.parts.title')}</h4>
          <p className="faint small">{t('look.parts.hint')}</p>
          {partLayers.map((g) => (
            <div key={g.key} className="stack-sm">
              <h5 className="small strong"><Link to={g.to}>{g.label}</Link> · <span className="mono">A{g.layer.seq}</span></h5>
              <ul className="look-list">
                {g.layer.assignments.map((a, i) => <AssignmentRow key={i} a={a} describe={g.describe} />)}
              </ul>
            </div>
          ))}
        </section>
      )}

      {view.history.length > 0 && (
        <section className="look-sec stack-sm">
          <h4>{t('look.history.title')}</h4>
          <ol className="look-history">
            {[...view.history].sort((a, b) => b.seq - a.seq).map((h) => (
              <li key={h.id} className="look-history-row">
                <span className="mono strong">A{h.seq}</span>
                <span className="grow small">
                  {opOf(h.intent)}
                  <span className="faint"> · {fmt.relative(h.created_at)} · {tn('look.history.count', h.count, { count: h.count })}{h.created_by ? '' : ` · ${t('look.history.system')}`}</span>
                </span>
                {h.id === view.current?.id ? (
                  <span className="tag">{t('look.history.current')}</span>
                ) : editable ? (
                  <button type="button" className="btn sm" disabled={locked} onClick={() => void send({ op: 'restore', restore_id: h.id })}>
                    <RotateCcw aria-hidden /> {t('look.history.restore')}
                  </button>
                ) : null}
              </li>
            ))}
          </ol>
        </section>
      )}
    </div>
  );
}

/** Part model workspace: color the body, or the region of the picked face. */
export function PartAppearancePanel({ partId, revisionId, res, face, canEdit }: {
  partId: string;
  revisionId: string;
  res: AppearanceResource<PartAppearanceView>;
  /** The picked face of the saved revision (`id`), or why the pick cannot be colored; null when none is picked. */
  face: { id: number | string } | { reason: string } | null;
  canEdit: boolean;
}) {
  const { t } = useI18n();
  const view = res.view;
  const regions = view?.regions ?? [];
  const targets: TargetOption[] = [];
  if (face && 'reason' in face) targets.push({ id: 'face', label: t('look.target.pickedFace'), target: null, reason: face.reason });
  else if (face) {
    const region = finestRegion(regions, face.id);
    targets.push(region
      ? { id: `face:${region.id}`, label: t('look.target.face', { region: region.label || region.id }), target: { scope: 'definition-face', part_id: partId, region: region.id }, color: faceColor(view?.resolved, face.id) }
      : { id: `face:${face.id}`, label: t('look.target.pickedFace'), target: null, reason: t(regions.length ? 'look.face.noRegion' : 'look.face.noMap') });
  }
  targets.push({ id: 'body', label: t('look.target.body'), target: { scope: 'definition-body', part_id: partId }, color: view?.resolved.body });
  return (
    <AppearancePanel res={res} canEdit={canEdit} targets={targets} describe={partTarget(t, regions)}
      targetHint={face ? null : regions.length ? t('look.face.hint') : view ? t('look.face.noMap') : null}
      post={(body) => postPartAppearance(revisionId, body)} />
  );
}

/** Assembly workspace: color the selected instance, every instance of its part, or everything. */
export function AssemblyAppearancePanel({ revisionId, scene, res, selected, canEdit }: {
  revisionId: string;
  scene: Scene | undefined;
  res: AppearanceResource<AssemblyAppearanceView>;
  /** Path key of the selected tree node. */
  selected: string | null;
  canEdit: boolean;
}) {
  const { t } = useI18n();
  const view = res.view;
  const node = selected && scene ? findNode(scene.tree, selected) : undefined;
  const defs = Object.entries(scene?.definitions ?? {});
  const partLabel = (partId: string | undefined, key?: string) => {
    const d = key ? scene?.definitions[key] : defs.find(([, x]) => x.part_id === partId)?.[1];
    return [d?.number, d?.name].filter(Boolean).join(' ') || (partId ?? '').slice(0, 8);
  };
  const targets: TargetOption[] = [];
  if (node && selected) {
    const leaf = node.definition.kind === 'part';
    targets.push({ id: `occ:${selected}`, label: t('look.target.thisInstance', { name: node.name }), target: { scope: 'occurrence-body', path: selected },
      color: leaf ? occurrencePaint(view, node.definition.id, selected)?.body : null });
    if (leaf && node.definition.part_id)
      targets.push({ id: `def:${node.definition.part_id}`, label: t('look.target.allInstances', { part: partLabel(node.definition.part_id, node.definition.id) }),
        target: { scope: 'definition-body', part_id: node.definition.part_id }, color: view?.definitions[node.definition.id]?.resolved.body });
  }
  targets.push({ id: 'all', label: t('look.target.everything'), target: { scope: 'product-default' } });
  const describe = (tg: AppearanceTarget) => {
    const base = tg.scope === 'product-default' ? t('look.target.everything')
      : tg.path ? t('look.target.occurrence', { name: (scene && findNode(scene.tree, tg.path)?.name) || tg.path })
        : t('look.target.definition', { part: partLabel(tg.part_id) });
    return tg.region ? t('look.target.region', { target: base, region: tg.region }) : base;
  };
  const partLayers = Object.entries(view?.part_layers ?? {}).flatMap(([key, layer]): PartLayerGroup[] => {
    const d = view?.definitions[key];
    return d && layer?.assignments.length
      ? [{ key, label: partLabel(d.part_id, key), to: partOutputPath(d.part_id, 'model', key), layer, describe: partTarget(t, d.regions) }] : [];
  });
  return (
    <AppearancePanel res={res} canEdit={canEdit} targets={targets} describe={describe} partLayers={partLayers}
      targetHint={node ? null : t('look.asm.pick')} post={(body) => postAssemblyAppearance(revisionId, body)} />
  );
}
