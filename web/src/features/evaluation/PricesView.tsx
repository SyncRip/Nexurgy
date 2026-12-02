// Model prices in fen per million tokens. Unknown (null) is shown as "unknown" and is written by leaving a field empty;
// 0 is a real price. A save names the newest price row it was made from (`expected_price_id`).

import { AlertTriangle, Check, Pencil, RefreshCw, Save } from 'lucide-react';
import { useId, useState } from 'react';
import { isApiError } from '../../api/client';
import { getEvalPrices, putEvalPrice, type EvalPrice } from '../../api/evaluation';
import { EmptyState, ErrorNotice, ErrorState, SkeletonRows } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { useEvalLabels } from './labels';
import { MAX_PRICE, parsePrice, priceBody, priceField } from './model';

export function PricesView() {
  const { t, fmt } = useI18n();
  const labels = useEvalLabels();
  const res = useResource((signal) => getEvalPrices({ signal }), []);
  const [editing, setEditing] = useState<string | null>(null);
  const [savedLabel, setSavedLabel] = useState<string | null>(null);
  if (!res.data) return res.error ? <ErrorState error={res.error} onRetry={res.reload} /> : <SkeletonRows rows={3} cols={4} />;
  const rows = res.data;
  const current = rows.find((p) => p.config_id === editing) ?? null;
  return (
    <section className="panel">
      <div className="panel-h"><h2>{t('eval.prices.title')}</h2></div>
      <div className="panel-b stack">
        <p className="ev-note">{t('eval.prices.intro')}</p>
        {savedLabel && <p className="callout ok slim" role="status"><Check aria-hidden /> {t('eval.prices.saved', { label: savedLabel })}</p>}
        {rows.length === 0 ? <EmptyState compact title={t('eval.prices.empty')} /> : (
          <div className="table-wrap">
            <table className="t dense">
              <thead>
                <tr>
                  <th>{t('eval.prices.col.model')}</th>
                  <th>{t('eval.prices.col.in')}</th>
                  <th>{t('eval.prices.col.out')}</th>
                  <th className="hide-sm">{t('eval.prices.col.updated')}</th>
                  <th className="act" />
                </tr>
              </thead>
              <tbody>
                {rows.map((p) => (
                  <tr key={p.config_id} data-eval-price={p.config_id}>
                    <td><div className="ev-wrap">{p.label}</div><div className="mono faint small ev-wrap">{p.model_id}</div></td>
                    <td data-eval-price-in>{labels.price(p.in_fen_per_mtok)}</td>
                    <td data-eval-price-out>{labels.price(p.out_fen_per_mtok)}</td>
                    <td className="hide-sm faint small">{p.created_at ? fmt.dateTime(p.created_at) : t('eval.prices.never')}</td>
                    <td className="act">
                      <button type="button" className="btn sm" aria-label={t('eval.prices.editAria', { label: p.label })} aria-pressed={editing === p.config_id}
                        onClick={() => { setSavedLabel(null); setEditing(editing === p.config_id ? null : p.config_id); }}>
                        <Pencil /> <span className="hide-sm">{t('eval.prices.edit')}</span>
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {current && (
          // A newer price row (saved here or found by a reload) starts a fresh form.
          <PriceEditor key={`${current.config_id}:${current.price_id ?? 'none'}`} price={current} reloading={res.loading} onReload={res.reload}
            onCancel={() => setEditing(null)}
            onSaved={(next) => {
              res.setData((list) => (list ?? []).map((p) => (p.config_id === next.config_id ? next : p)));
              setEditing(null);
              setSavedLabel(next.label);
            }} />
        )}
      </div>
    </section>
  );
}

function PriceEditor({ price, reloading, onSaved, onCancel, onReload }: {
  price: EvalPrice;
  reloading: boolean;
  onSaved: (p: EvalPrice) => void;
  onCancel: () => void;
  onReload: () => void;
}) {
  const { t, fmt } = useI18n();
  const id = useId();
  const [inText, setInText] = useState(() => priceField(price.in_fen_per_mtok));
  const [outText, setOutText] = useState(() => priceField(price.out_fen_per_mtok));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const conflict = isApiError(error) && error.code === 'version_conflict';
  const body = priceBody(price, inText, outText);
  const dirty = inText.trim() !== priceField(price.in_fen_per_mtok) || outText.trim() !== priceField(price.out_fen_per_mtok);
  const save = async () => {
    if (!body || !dirty || busy || conflict) return;
    setBusy(true);
    setError(null);
    try {
      onSaved(await putEvalPrice(price.config_id, body));
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };
  const field = (which: 'in' | 'out', value: string, set: (v: string) => void) => {
    const ok = parsePrice(value).ok;
    return (
      <div className="field">
        <label htmlFor={`${id}-${which}`}>{t(which === 'in' ? 'eval.prices.in' : 'eval.prices.out')}</label>
        <input id={`${id}-${which}`} className="input" inputMode="numeric" autoComplete="off" value={value} disabled={busy} aria-invalid={!ok || undefined}
          aria-describedby={`${id}-${which}-hint`} data-eval-price-field={which} onChange={(e) => set(e.target.value)} />
        <span id={`${id}-${which}-hint`} className={ok ? 'field-hint' : 'field-error'}>{ok ? t('eval.prices.emptyUnknown') : t('eval.prices.invalid', { max: fmt.number(MAX_PRICE) })}</span>
      </div>
    );
  };
  return (
    <form className="ev-editor stack" aria-label={t('eval.prices.editTitle', { label: price.label })} onSubmit={(e) => { e.preventDefault(); void save(); }}>
      <h3>{t('eval.prices.editTitle', { label: price.label })}</h3>
      <div className="form-grid">
        {field('in', inText, setInText)}
        {field('out', outText, setOutText)}
      </div>
      {conflict ? (
        <div className="callout warn" role="alert">
          <AlertTriangle aria-hidden />
          <p className="grow">{t('eval.conflict')}</p>
          <button type="button" className="btn sm" disabled={reloading} onClick={() => { setError(null); onReload(); }}><RefreshCw /> {t('eval.reload')}</button>
        </div>
      ) : <ErrorNotice error={error} />}
      <div className="ev-actions">
        <button type="submit" className="btn primary sm" disabled={!body || !dirty || busy || conflict}><Save /> {t(busy ? 'common.saving' : 'eval.prices.save')}</button>
        <button type="button" className="btn sm" disabled={busy} onClick={onCancel}>{t('common.cancel')}</button>
      </div>
    </form>
  );
}
