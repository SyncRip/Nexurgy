import { RotateCw } from 'lucide-react';
import { useState } from 'react';
import { useFeature } from '../../../api/capabilities';
import type { ExecutionPolicy } from '../../../api/engineering';
import type { RerunRequest, RunSummary } from '../../../api/types';
import { Dialog } from '../../../components/ui/Dialog';
import { useI18n } from '../../../i18n/I18nProvider';
import { RerunPolicyField } from '../../turbo/PolicySource';

/** Rerun of a part workflow run on the workflow's current graph. Before the run starts it shows the original run's
 * frozen policy next to the one the rerun will be frozen with (the person's explicit choice, else the current project
 * default) and says when they differ; an explicit choice is sent only where the deployment offers one (turbo_choice). */
export function RerunOwnDialog({
  run,
  onClose,
  onSubmit,
}: {
  run: Pick<RunSummary, 'id' | 'project_id' | 'title' | 'execution_policy'>;
  onClose: () => void;
  onSubmit: (body: Pick<RerunRequest, 'execution_policy'>) => Promise<void>;
}) {
  const { t } = useI18n();
  const policyEnabled = useFeature('turbo_choice');
  const [policy, setPolicy] = useState<ExecutionPolicy | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try {
      await onSubmit(policyEnabled && policy ? { execution_policy: policy } : {});
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog
      title={t('tpl.rerun.title')}
      subtitle={run.title || t('wf.run.untitled')}
      onClose={onClose}
      busy={busy}
      onSubmit={() => void submit()}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} disabled={busy}>
            {t('common.cancel')}
          </button>
          <button type="submit" className="btn primary" disabled={busy}>
            <RotateCw /> {busy ? t('wf.runDialog.starting') : t('tpl.rerun.submit')}
          </button>
        </>
      }
    >
      <p className="muted small">{t('tpl.rerun.explain')}</p>
      <RerunPolicyField run={run} value={policy} onChange={setPolicy} disabled={busy} />
    </Dialog>
  );
}
