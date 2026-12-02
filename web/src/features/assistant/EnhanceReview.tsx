// The prompt enhancer's review (task 11-05-prompt-enhancer, PE-R05): while reviewing it replaces the composer's text
// area. The rewritten prompt shows the person's words plain, added text underlined and assumed values highlighted (each
// with its note); the quick choices are chips (the server rewrites only the sentences a choice affects): the selected
// chip is the value the text states, tagged as the AI's suggestion until the person picks one (it is accepted only by
// sending), and a choice the text states no option of says "not chosen yet" (RC-06 D11; an AI estimate unlike the
// text's size is noted beside it); "Use and edit"
// puts the prompt in the text area, "Use original" (or Esc) keeps the text as typed. Nothing here sends. WP10: the
// capability (verdict, missing / unconfirmed stages of the pipeline) and the overall size with its basis are shown; a
// size without a source drawing is the AI's proposal, not adopted, and its chip says what choosing it does (C42 / C43).

import { Sparkles } from 'lucide-react';
import { useEffect, useRef } from 'react';
import type { AiEnhancement, AiScopeChoices } from '../../api/assistant';
import { useCapabilities, type CapabilityState } from '../../api/capabilities';
import { hasKey } from '../../i18n/core';
import { useI18n } from '../../i18n/I18nProvider';
import './enhance.css';

/** The `prompt_enhancer` switch, read from the raw capability map like the other 11-05 switches: off unless the server
 * names it on (an older server omits it). */
export function enhancerEnabled(state: Pick<CapabilityState, 'status' | 'data'>): boolean {
  const raw = state.data?.features as Partial<Record<string, unknown>> | undefined;
  return state.status === 'ready' && raw?.prompt_enhancer === true;
}

export function useEnhancer(): boolean {
  return enhancerEnabled(useCapabilities());
}

export interface EnhanceSegment { text: string; kind: 'kept' | 'added' | 'assumption'; note: string }

/** The prompt cut along its spans (they cover it in order). */
export function enhanceSegments(e: Pick<AiEnhancement, 'prompt' | 'spans'>): EnhanceSegment[] {
  return e.spans.map((s) => ({ text: e.prompt.slice(s.start, s.end), kind: s.kind, note: s.note }));
}

/** Later choices win; deliverables merge per item. Null when nothing is chosen. */
export function mergeScopeChoices(a: AiScopeChoices | null | undefined, b: AiScopeChoices | null | undefined): AiScopeChoices | null {
  const { deliverables: _a, ...fromA } = a ?? {};
  const { deliverables: _b, ...fromB } = b ?? {};
  const deliverables = { ...a?.deliverables, ...b?.deliverables };
  const out: AiScopeChoices = { ...fromA, ...fromB, ...(Object.keys(deliverables).length ? { deliverables } : {}) };
  return Object.keys(out).length ? out : null;
}

interface PreviewCapability { verdict?: string; missing?: string[]; unknown?: string[] }
interface PreviewScale { overall_mm?: number[]; basis?: string; adopted?: boolean; declared_mm?: number[] }

export function EnhanceReview({ enhancement, busy, onChoose, onUse, onOriginal }: {
  enhancement: AiEnhancement; busy: boolean; onChoose: (choiceId: string, value: string) => void; onUse: () => void; onOriginal: () => void;
}) {
  const { t } = useI18n();
  const box = useRef<HTMLDivElement>(null);
  // WP10 (C42 / C43): what the pipeline can do for this request, and the overall size with where it comes from.
  const { capability: cap, scale } = enhancement.scope_preview as { capability?: PreviewCapability; scale?: PreviewScale };
  const declared = scale?.declared_mm ?? [];
  const sourceless = scale?.basis === 'no_source';
  const known = (key: string, fallback: string) => hasKey(key) ? t(key) : fallback;
  const stages = (needs: string[] = []) => needs.map((n) => {
    const [stage, format] = n.split(':');
    return known(`enhance.stage.${stage}`, stage) + (format ? ` (${format.toUpperCase()})` : '');
  }).join(', ');
  const mm = (size: number[]) => size.join(' × ');
  const basis = scale?.basis ? known(`enhance.basis.${scale.basis}`, scale.basis) : '';
  const capability = cap?.verdict ? [known(`enhance.capability.${cap.verdict}`, cap.verdict),
    ...(cap.missing?.length ? [t('enhance.capability.missing', { stages: stages(cap.missing) })] : []),
    ...(cap.unknown?.length ? [t('enhance.capability.unconfirmed', { stages: stages(cap.unknown) })] : [])].join(' · ') : '';
  const size = !basis ? '' : scale?.overall_mm?.length ? t('enhance.size.value', { size: mm(scale.overall_mm), basis })
    : declared.length ? t('enhance.size.proposal', { size: mm(declared), basis }) : t('enhance.size.none', { basis });
  useEffect(() => { box.current?.focus(); }, [enhancement.id]); // Esc works at once
  return <div ref={box} className="as-enhance" role="group" aria-label={t('enhance.title')} tabIndex={-1} aria-busy={busy || undefined}
    onKeyDown={(e) => { if (e.key === 'Escape') { e.preventDefault(); onOriginal(); } }}>
    <div className="as-enhance-head">
      <Sparkles aria-hidden /><strong>{t('enhance.title')}</strong>
      {enhancement.model?.simulated && <span className="tag">{t('enhance.simulated')}</span>}
      <span className="grow" />
      <span className="as-enhance-legend small"><mark className="as-enh-added">{t('enhance.legend.added')}</mark><mark className="as-enh-assumption">{t('enhance.legend.assumption')}</mark></span>
    </div>
    <p className="as-enhance-prompt">{enhanceSegments(enhancement).map((s, i) => s.kind === 'kept'
      ? <span key={i}>{s.text}</span>
      : <mark key={i} className={`as-enh-${s.kind}`} data-kind={s.kind} title={s.note || undefined}>{s.text}</mark>)}</p>
    {enhancement.warnings.length > 0 && <ul className="as-enhance-warn small" role="status">{enhancement.warnings.map((w) => <li key={w}>{w}</li>)}</ul>}
    {capability && <p className="as-enhance-capability small" role="note" aria-label={t('enhance.capability.label')} data-verdict={cap?.verdict}>{capability}</p>}
    {size && <p className="as-enhance-size small" role="note" aria-label={t('enhance.size.label')} data-basis={scale?.basis}>{size}</p>}
    {enhancement.choices.length > 0 && <div className="as-enhance-choices" aria-label={t('enhance.choices')}>
      {enhancement.choices.map((c) => <div key={c.id} className="as-enhance-choice" role="group" aria-label={c.question} data-choice={c.id}>
        <span className="small faint">{c.question}</span>
        {c.options.map((o) => <button key={o.value} type="button" className={`btn sm ${o.value === c.default ? '' : 'ghost'}`} aria-pressed={o.value === c.default}
          disabled={busy} onClick={() => { if (o.value !== c.default) onChoose(c.id, o.value); }}>{o.label}</button>)}
        {c.default === ''
          ? <span className="small" role="note">{t('enhance.pending')}</span>
          : !enhancement.spans.some((s) => s.choice === c.id) && <span className="tag" title={t('enhance.suggested.title')}>{t('enhance.suggested')}</span>}
        {c.id === 'scale' && declared.length > 0 && !sourceless && <span className="small faint" role="note">{t('enhance.declared', { size: declared.join(' × ') })}</span>}
        {c.id === 'scale' && sourceless && <span className="small" role="note">{t('enhance.size.impact')}</span>}
      </div>)}
    </div>}
    <div className="as-enhance-actions">
      <button type="button" className="btn sm" onClick={onUse} disabled={busy}>{t('enhance.use')}</button>
      <button type="button" className="btn sm ghost" onClick={onOriginal} disabled={busy}>{t('enhance.original')}</button>
      <span className="small faint">{t('enhance.hint')}</span>
    </div>
  </div>;
}
