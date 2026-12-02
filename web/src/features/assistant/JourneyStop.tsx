import { Square } from 'lucide-react';
import { useRef, useState } from 'react';
import { isOrchestratorTurn } from '../../api/assistant';
import { useI18n } from '../../i18n/I18nProvider';
import { useAssistantSession } from './AssistantProvider';
import { AsError } from './common';
import type { GenerationJourney } from './journey';

/** The saved human request is the stop entry; the server resolves its frozen task tree. */
export function JourneyStop({ journey, archived }: { journey: GenerationJourney; archived: boolean }) {
  const { t } = useI18n();
  const { store } = useAssistantSession();
  const [requested, setRequested] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const inFlight = useRef(false);
  if (!isOrchestratorTurn(journey.root) || !['running', 'waiting'].includes(journey.status)) return null;
  const stopping = requested || journey.operations.some((op) => isOrchestratorTurn(op) && !!op.result?.task_stop);
  const stop = async () => {
    if (archived || stopping || inFlight.current) return;
    inFlight.current = true;
    setRequested(true);
    setError(null);
    try {
      await store.cancel(journey.root.id);
    } catch (e) {
      setRequested(false);
      setError(e);
    } finally {
      inFlight.current = false;
    }
  };
  return <div className="as-journey-stop">
    <button type="button" className="btn sm" onClick={() => void stop()} disabled={archived || stopping}>
      <Square aria-hidden /> {stopping ? t('as.op.cancelling') : t('as.journey.stop')}
    </button>
    {stopping && <p className="faint small" role="status">{t('as.op.cancelAsked')}</p>}
    <AsError error={error} />
  </div>;
}
