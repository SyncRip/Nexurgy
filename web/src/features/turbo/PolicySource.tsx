// S5: the execution policy of a request and where it comes from — an explicit choice, else the current project default
// (server app/policy.py resolve_policy; the version the request continues from is provenance only). The field shows the
// policy the request will be frozen with and its source before anything is sent; picking the other policy explicitly
// explains what that means (e.g. "standard will require confirming the N upstream assumptions") and opens the "confirm
// these assumptions" entry. A rerun also shows the original run's frozen policy and says when the two differ.

import './policy.css';
import { CheckCheck, History, Info, Link2, RefreshCw, TriangleAlert, Undo2 } from 'lucide-react';
import { useState } from 'react';
import { useFeature } from '../../api/capabilities';
import type { ExecutionPolicy } from '../../api/engineering';
import { getPolicyResolution, type PolicyResolution, type PolicySource, type PolicySourceType, type SourceVersion } from '../../api/turbo';
import type { RunSummary, UUID } from '../../api/types';
import { PolicyChip } from '../../components/engineering/EngineeringChips';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { effectivePolicy, policyConsequence, type ResolvedPolicy } from './policyModel';
import { PolicySelector, PolicyToggle } from './Turbo';
import { UpstreamConfirmDialog, type UpstreamSource } from './UpstreamConfirm';

/** The policy, its source and the consequence of an explicit switch (presentational). */
export function PolicySourceNote({
  resolved,
  sourceVersion,
  upstream,
  onConfirm,
  onFollow,
  label,
}: {
  resolved: ResolvedPolicy;
  sourceVersion?: SourceVersion | null;
  upstream?: PolicyResolution['upstream'];
  /** Opens the "confirm these assumptions" entry when the consequence asks for it. */
  onConfirm?: () => void;
  /** Drops the explicit choice (back to the current project default). */
  onFollow?: () => void;
  /** What the line names (default "Policy source"). */
  label?: string;
}) {
  const { t } = useI18n();
  const consequence = policyConsequence(resolved.policy, sourceVersion, upstream);
  const policyName = (p: ExecutionPolicy) => t(`me.policy.${p}`);
  let source: string;
  if (resolved.source === 'inherited') source = t('pol.source.inherited', { label: sourceVersion?.label || '—' });
  else if (resolved.source === 'explicit')
    source = sourceVersion
      ? `${t('pol.source.explicit')} · ${t('pol.source.of', { label: sourceVersion.label, policy: policyName(sourceVersion.execution_policy) })}`
      : t('pol.source.explicit');
  else if (resolved.source === 'project_default') source = t('pol.source.project_default_now');
  else source = t(`pol.source.${resolved.source}`);
  const canConfirm = !!onConfirm && !!consequence && (consequence.code === 'confirm_required' || consequence.code === 'confirm_upstream');
  return (
    <div className="pol-note" data-source={resolved.source}>
      <span className="pol-note-line">
        <Link2 aria-hidden />
        <span className="faint">{label ?? t('pol.source.label')}</span>
        <PolicyChip policy={resolved.policy} />
        <span className="pol-note-source">{source}</span>
        {onFollow && resolved.source === 'explicit' && sourceVersion && (
          <button type="button" className="btn ghost sm" onClick={onFollow}>
            <Undo2 /> {t('pol.follow')}
          </button>
        )}
      </span>
      {consequence && (
        <span className={`pol-cons ${consequence.code}`}>
          <Info aria-hidden />
          <span className="grow">{t(`pol.cons.${consequence.code}`, 'n' in consequence ? { n: consequence.n } : {})}</span>
          {canConfirm && (
            <button type="button" className="btn sm" onClick={onConfirm}>
              <CheckCheck /> {t('pol.confirm.open')}
            </button>
          )}
        </span>
      )}
    </div>
  );
}

/** Next to a run's / operation's policy chip: why it got that policy when the person did not pick it (inherited from
 * a version, or the project default). Nothing for an explicit choice or the plain default. */
export function PolicySourceTag({ source, sourceVersion }: { source?: PolicySource | null; sourceVersion?: SourceVersion | null }) {
  const { t } = useI18n();
  if (source !== 'inherited' && source !== 'project_default') return null;
  const full = source === 'inherited' ? t('pol.source.inherited', { label: sourceVersion?.label || '—' }) : t('pol.source.project_default');
  return (
    <span className="pol-tag faint small" title={full}>
      <Link2 aria-hidden /> {t(`pol.source.short.${source}`)}
      {source === 'inherited' && sourceVersion?.label ? ` · ${sourceVersion.label}` : ''}
    </span>
  );
}

/** The version a request continues from, as the preview takes it (``part``: the part's latest revision; ``run``: the
 * run a rerun repeats). */
export type PolicyPreviewSource = { source_type: PolicySourceType | 'part' | 'run'; source_id: UUID };

const UPSTREAM_TYPES = new Set<string>(['engineering_spec_version', 'assembly_revision', 'model_revision']);

/** The product whose upstream assumptions the "confirm" entry lists: the source version the preview resolved. */
export function confirmSourceFor(preview: Pick<PolicyResolution, 'source_version'> | null | undefined): UpstreamSource | null {
  const v = preview?.source_version;
  return v && UPSTREAM_TYPES.has(v.type) ? { source_type: v.type as PolicySourceType, source_id: v.id } : null;
}

/** What a request continuing from ``source`` would be frozen with (no explicit choice), from the server; ``error`` when
 * that could not be checked. */
export function usePolicyPreview(projectId: UUID | null | undefined, source: PolicyPreviewSource | null | undefined) {
  const res = useResource(
    (signal) => getPolicyResolution(projectId!, source ? { source_type: source.source_type, source_id: source.source_id } : {}, { signal }),
    [projectId, source?.source_type, source?.source_id],
    { enabled: !!projectId },
  );
  return { preview: res.data && !res.error ? res.data : null, error: res.error, reload: res.reload };
}

/** Policy choice of a request with its source. ``value`` is the person's explicit choice (null = the current project
 * default); the field fetches what the request would be frozen with and, until the server answered, says it is
 * checking (or could not check) instead of guessing. Without a project it falls back to the client mirror (standard
 * unless chosen). The choice is offered only with ``turbo_choice``; otherwise the resolved policy is shown read-only.
 * A click is always an explicit choice sent with the request ("use the project default" drops it), so what the person
 * picked is what gets frozen even if the preview missed the real source. ``rerunOf``: the run a rerun repeats
 * (``source`` is that run) with its frozen policy, shown next to the rerun's policy with a notice when the two differ;
 * it is the rerun's source version whatever the preview says, so "use the project default" stays offered when the
 * preview failed. */
export function PolicyField({
  projectId,
  source,
  value,
  onChange,
  disabled,
  variant = 'toggle',
  note,
  rerunOf,
}: {
  projectId: UUID | null | undefined;
  source?: PolicyPreviewSource | null;
  value: ExecutionPolicy | null;
  onChange: (p: ExecutionPolicy | null) => void;
  disabled?: boolean;
  variant?: 'toggle' | 'cards';
  note?: string | null;
  rerunOf?: SourceVersion | null;
}) {
  const { t } = useI18n();
  const policyEnabled = useFeature('turbo_choice');
  const { preview, error, reload } = usePolicyPreview(projectId, source);
  const [confirming, setConfirming] = useState(false);
  const explicit = policyEnabled ? value : null;
  const resolved = effectivePolicy(explicit, preview);
  const known = !!explicit || !projectId || !!preview;
  const rerun = source?.source_type === 'run';
  const confirmSource = confirmSourceFor(preview);
  const sourceVersion = preview?.source_version ?? rerunOf ?? null;
  const original = rerunOf?.execution_policy;
  let differs: string | null = null;
  if (known && original && original !== resolved.policy) {
    const names = { from: t(`me.policy.${original}`), to: t(`me.policy.${resolved.policy}`) };
    differs =
      resolved.source === 'explicit'
        ? t('pol.rerun.differs.explicit', names)
        : [t('pol.rerun.differs.default', names), policyEnabled ? t('pol.rerun.keep', names) : ''].filter(Boolean).join(' ');
  }
  return (
    <div className="stack-sm pol-field">
      {variant === 'cards' ? (
        <PolicySelector value={known ? resolved.policy : null} onChange={onChange} disabled={disabled} note={note} />
      ) : (
        <PolicyToggle value={known ? resolved.policy : null} onChange={onChange} disabled={disabled} />
      )}
      {original && (
        <div className="pol-note">
          <span className="pol-note-line">
            <History aria-hidden />
            <span className="faint">{t('pol.rerun.original')}</span>
            <PolicyChip policy={original} />
          </span>
        </div>
      )}
      {known ? (
        <PolicySourceNote
          resolved={resolved}
          sourceVersion={sourceVersion}
          upstream={preview?.upstream ?? null}
          onConfirm={projectId && confirmSource ? () => setConfirming(true) : undefined}
          onFollow={policyEnabled && value ? () => onChange(null) : undefined}
          label={rerun ? t('pol.rerun.willUse') : undefined}
        />
      ) : error ? (
        <div className="callout warn slim" role="alert">
          <TriangleAlert aria-hidden />
          <span className="grow">{t(rerun ? 'pol.rerun.unknown' : 'pol.unknown')}</span>
          <button type="button" className="btn sm" onClick={reload}>
            <RefreshCw /> {t('common.retry')}
          </button>
        </div>
      ) : (
        <p className="pol-note faint">{t('pol.loading')}</p>
      )}
      {differs && (
        <span className="pol-cons rerun_differs">
          <TriangleAlert aria-hidden />
          <span className="grow">{differs}</span>
        </span>
      )}
      {confirming && projectId && confirmSource && (
        <UpstreamConfirmDialog projectId={projectId} source={confirmSource} onClose={() => setConfirming(false)} onConfirmed={() => reload()} />
      )}
    </div>
  );
}

/** The policy of a rerun (POST /runs/{id}/rerun) before it is sent: the original run's frozen policy next to the one the
 * server will freeze the rerun with (an explicit choice, else the current project default: the same resolution as new
 * work, previewed for ``source_type=run``). The run is the rerun's source version as the server records it
 * (services/execution_policy.py run_source); a run without a known policy has none. */
export function RerunPolicyField({
  run,
  value,
  onChange,
  disabled,
}: {
  run: Pick<RunSummary, 'id' | 'project_id' | 'title' | 'execution_policy'>;
  value: ExecutionPolicy | null;
  onChange: (p: ExecutionPolicy | null) => void;
  disabled?: boolean;
}) {
  return (
    <PolicyField
      projectId={run.project_id}
      source={{ source_type: 'run', source_id: run.id }}
      value={value}
      onChange={onChange}
      disabled={disabled}
      rerunOf={run.execution_policy ? { type: 'run', id: run.id, label: run.title || '', execution_policy: run.execution_policy } : null}
    />
  );
}
