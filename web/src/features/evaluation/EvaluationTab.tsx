// Settings → Evaluation (administrators, the `evaluation` or the `routing` flag on): sub-navigation over the views whose
// flag is on (`visibleViews`), with `?section=evaluation&view=<id>`. Holding only routing views, the tab is named
// "Routing" (`tabTopic`, `TAB_NAMES`: the Settings tab bar and this view bar's name); its URL stays the same. A later slice
// adds a view by appending its id to `EVALUATION_VIEWS`, its flag to `VIEW_FLAG`, and its label and component to the two
// maps below. Every view gets the flags (the Proposals view disables approve while `evaluation` is off); `?proposal=`
// belongs to the Proposals view and is dropped by the links to the others.

import type { ComponentType } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import type { MessageKey } from '../../i18n/en';
import { useI18n } from '../../i18n/I18nProvider';
import { ListsView } from '../routing/ListsView';
import { ProposalsView } from '../routing/ProposalsView';
import { TakeoversView } from '../routing/TakeoversView';
import { evaluationView, TAB_NAMES, tabTopic, VIEW_FLAG, visibleViews, type EvaluationView, type ViewFlags } from './model';
import { ModelsView } from './ModelsView';
import { PricesView } from './PricesView';
import { QueueView } from './QueueView';
import { ReviewersView } from './ReviewersView';
import { RunsView } from './RunsView';
import { ScoreboardView } from './ScoreboardView';
import { SettingsView } from './SettingsView';
import './evaluation.css';

const VIEW_LABELS: Record<EvaluationView, MessageKey> = {
  settings: 'eval.view.settings',
  models: 'eval.view.models',
  prices: 'eval.view.prices',
  queue: 'eval.view.queue',
  scoreboard: 'eval.view.scoreboard',
  runs: 'eval.view.runs',
  reviewers: 'eval.view.reviewers',
  'lists-order': 'eval.view.listsOrder',
  takeovers: 'eval.view.takeovers',
  proposals: 'eval.view.proposals',
};

const VIEWS: Record<EvaluationView, ComponentType<{ flags: ViewFlags }>> = {
  settings: SettingsView,
  models: ModelsView,
  prices: PricesView,
  queue: QueueView,
  scoreboard: ScoreboardView,
  runs: RunsView,
  reviewers: ReviewersView,
  'lists-order': ListsView,
  takeovers: TakeoversView,
  proposals: ProposalsView,
};

/** `flags`: the switches as the page's gate reads them (the administrator is checked there). */
export function EvaluationTab({ flags }: { flags: ViewFlags }) {
  const { t } = useI18n();
  const [params] = useSearchParams();
  const visible = visibleViews(flags);
  if (!visible.length) return null;
  const view = evaluationView(params.get('view'), visible);
  const search = (id: EvaluationView) => {
    const next = new URLSearchParams(params);
    next.set('section', 'evaluation');
    next.set('view', id);
    if (id !== 'proposals') next.delete('proposal');
    return `?${next}`;
  };
  const View = VIEWS[view];
  return (
    <div className="span-2 ev-tab" data-eval-view={view}>
      <nav className="ev-views" aria-label={t(TAB_NAMES[tabTopic(flags)].views)}>
        {visible.map((id) => (
          <Link key={id} className="seg-btn" to={{ search: search(id) }} aria-current={id === view ? 'page' : undefined}>{t(VIEW_LABELS[id])}</Link>
        ))}
      </nav>
      {VIEW_FLAG[view] === 'evaluation' && <p className="ev-note">{t('eval.intro')}</p>}
      <View key={view} flags={flags} />
    </div>
  );
}
