// Settings → Evaluation → Lists and order (administrators, `routing` flag): the final fallback, then one panel per routed
// kind. A save replaces the panel's data with the server's answer and reads both again in the background, because a list
// of a slot's owner kind moves that slot's default (other kinds' chain previews and the slots a list sets change with it);
// a background read that finds the same version keeps every open draft.

import { getRoutingKinds, getRoutingSettings, type RoutingKindView, type RoutingSettings } from '../../api/routing';
import { ErrorState, SkeletonRows } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { FallbackPanel } from './FallbackPanel';
import { KindListPanel } from './KindListPanel';
import { needsReapply, slotOwners } from './model';
import './routing.css';

export function ListsView() {
  const { t } = useI18n();
  const settings = useResource((signal) => getRoutingSettings({ signal }), []);
  const kinds = useResource((signal) => getRoutingKinds({ signal }), []);
  if (!settings.data || !kinds.data) {
    const error = settings.error ?? kinds.error;
    const retry = () => { settings.reload(); kinds.reload(); };
    return error ? <ErrorState error={error} onRetry={retry} /> : <SkeletonRows rows={4} cols={3} />;
  }
  const owners = slotOwners(kinds.data.kinds);
  const listed = new Set(kinds.data.kinds.filter((k) => k.entries.length > 0).map((k) => k.kind));
  const savedKind = (next: RoutingKindView) => {
    kinds.setData((data) => ({ models: data?.models ?? [], kinds: (data?.kinds ?? []).map((k) => (k.kind === next.kind ? next : k)) }));
    kinds.reload();
    settings.reload();
  };
  const savedSettings = (next: RoutingSettings) => {
    settings.setData(next);
    kinds.reload();
  };
  return (
    <div className="stack rt-view" data-rt-view>
      <p className="ev-note">{t('routing.intro')}</p>
      <FallbackPanel settings={settings.data} models={kinds.data.models} reloading={settings.loading} onSaved={savedSettings} onReload={settings.reload} />
      {kinds.data.kinds.map((k) => (
        <KindListPanel key={k.kind} view={k} models={kinds.data!.models} owners={owners} listed={listed} lock={needsReapply(k, settings.data!.slots)}
          reloading={kinds.loading} onSaved={savedKind} onReload={() => { kinds.reload(); settings.reload(); }} />
      ))}
    </div>
  );
}
