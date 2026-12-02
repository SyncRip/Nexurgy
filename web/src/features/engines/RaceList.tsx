// The worker races of a modeling record (parent design §6.6): per race its members and how each ended, the agreement
// groups of the reviewed candidates, the winner with its rule (single source when its group is one candidate), and
// under Turbo the AI decision with its basis — or why its answer was not used. Then its heal steps (§7: H1 / H2 / H3
// on ocp, accepted or why not, input → output hash) and diagnoses (§7A: helper states and the top findings of the full
// report). Each list shows only when the record has entries.

import { Bot, Trophy } from 'lucide-react';
import type {
  DiagnosisRecord, EntityKind, Finding, FindingKind, HealRecord, ModelingRecord, Race, RaceDecision, RaceRule,
} from '../../api/cadTools';
import { Chip, type Tone } from '../../components/ui/Badges';
import { useI18n, type TFunction } from '../../i18n/I18nProvider';
import { attemptFailureLabel, executorLabel, failureLabel, fallbackLabel, findingLabel, healReasonLabel, reviewText, strategyLabel, toolLabel } from './labels';

const RULE_TONE: Record<RaceRule, Tone> = { standard: 'ok', turbo_ai: 'ok', turbo_single: 'ok', turbo_fallback: 'warn' };
const FINDING_TONE: Record<FindingKind, Tone> = {
  invalid_topology: 'err', open_edges: 'err', boolean_argument: 'err', fillet_failure: 'err',
  requirement: 'warn', tolerance: 'pending', small_entity: 'pending',
};
/** Findings shown per diagnosis (ranked most severe first; the record keeps all of them). */
const TOP_FINDINGS = 3;
/** Entity indices shown per finding (an open-edges finding names every free edge). */
const TOP_ENTITIES = 8;
const short = (sha: string) => sha.slice(0, 8);

export function RaceList({ record }: { record: ModelingRecord }) {
  const { t } = useI18n();
  const { heals, diagnoses } = record;
  return (
    <>
      {record.races.length > 0 && (
        <ol className="ct-ops small" aria-label={t('ct.races')}>
          {record.races.map((r) => <RaceRow key={r.n} race={r} record={record} />)}
        </ol>
      )}
      {heals.length > 0 && (
        <ol className="ct-ops small" aria-label={t('ct.heals')}>
          {heals.map((h) => <HealRow key={h.n} heal={h} record={record} />)}
        </ol>
      )}
      {diagnoses.length > 0 && (
        <ol className="ct-ops small" aria-label={t('ct.diagnoses')}>
          {diagnoses.map((d) => <DiagnosisRow key={d.n} diagnosis={d} record={record} />)}
        </ol>
      )}
    </>
  );
}

/** A candidate by who built it, else its id. */
function candidateLabel(t: TFunction, record: ModelingRecord, id: string): string {
  const c = record.candidates.find((x) => x.g === id);
  return c ? executorLabel(t, c.tool, c.executor) : id;
}

function RaceRow({ race, record }: { race: Race; record: ModelingRecord }) {
  const { t } = useI18n();
  const label = (id: string) => candidateLabel(t, record, id);
  const members = race.members.map((tool) => {
    const a = record.attempts.find((x) => race.attempts.includes(x.id) && x.tool === tool);
    const category = a?.error ? attemptFailureLabel(t, a.error) : a && a.status !== 'ok' ? failureLabel(t, a.status) : null;
    return category ? t('ct.attempt.failed', { tool: toolLabel(t, tool), category }) : toolLabel(t, tool);
  });
  const groups = race.groups.filter((g) => g.length > 0).map((g) => g.map(label).join(' = '));
  const head = [t('ct.race.head', { n: race.n, round: race.round, window: Math.round(race.window_s) }),
    race.waited_s >= 0.5 && t('ct.race.waited', { s: Math.round(race.waited_s) })].filter(Boolean).join(' · ');
  return (
    <li>
      <span>{head}</span>
      {race.winner && race.rule ? (
        <Chip tone={RULE_TONE[race.rule]} icon={<Trophy aria-hidden />}>
          {t('ct.race.winner', { tool: label(race.winner) })}{race.single_source && ` · ${t('ct.race.single')}`}
        </Chip>
      ) : <Chip tone="err">{t('ct.race.noWinner')}</Chip>}
      <span className="faint ct-detail">{t('ct.race.members', { list: members.join(t('ct.sep')) })}</span>
      {groups.length > 0 && <span className="faint ct-detail">{t('ct.race.groups', { groups: groups.join(' · ') })}</span>}
      {race.rule && <span className="ct-detail">{t(`ct.race.rule.${race.rule}`)}</span>}
      {race.decision && <span className="ct-detail ct-decision"><Bot aria-hidden /> {decisionText(t, race.decision)}</span>}
    </li>
  );
}

function decisionText(t: TFunction, decision: RaceDecision): string {
  if (decision.fallback) return t('ct.race.fallback', { reason: fallbackLabel(t, decision.fallback.code) });
  return t('ct.race.decision', { basis: decision.basis });
}

/** One heal job: why it was not used comes from the worker's report, else from the job's failure (timeout, crash). */
function HealRow({ heal: h, record }: { heal: HealRecord; record: ModelingRecord }) {
  const { t } = useI18n();
  const error = record.attempts.find((a) => a.id === h.attempt)?.error;
  const reasons = h.report?.rejected_reason?.map((r) => healReasonLabel(t, r)) ?? (error ? [attemptFailureLabel(t, error)] : []);
  const facts = [
    t('ct.round', { round: h.round }),
    h.op && t('ct.atOp', { op: h.op }),
    h.step === 'H2' && t('ct.heal.strategy', { strategy: h.strategy ? strategyLabel(t, h.strategy) : t('ct.heal.strategyNone') }),
    t('ct.heal.sha', { input: short(h.input_sha256), output: h.output_sha256 ? short(h.output_sha256) : t('ct.heal.noOutput') }),
  ];
  return (
    <li>
      <span className="mono faint">{h.step}</span>
      <span>{t(`ct.heal.step.${h.step}`)}</span>
      <span>{toolLabel(t, h.tool)}</span>
      <Chip tone={h.accepted ? 'ok' : 'warn'}>{t(h.accepted ? 'ct.op.accepted' : 'ct.heal.rejected')}</Chip>
      <span className="faint ct-detail">{facts.filter(Boolean).join(' · ')}</span>
      {!h.accepted && reasons.length > 0 && <span className="ct-detail">{t('ct.heal.why', { reasons: reasons.join(t('ct.sep')) })}</span>}
      {h.review && <span className="faint ct-detail">{reviewText(t, h.review)}</span>}
    </li>
  );
}

function DiagnosisRow({ diagnosis: d, record }: { diagnosis: DiagnosisRecord; record: ModelingRecord }) {
  const { t, tn } = useI18n();
  const helpers = Object.entries(d.helpers).map(([tool, state]) => t('ct.diag.helper', { tool: toolLabel(t, tool), state: t(`ct.diag.helper.${state}`) }));
  const more = d.findings.length - TOP_FINDINGS;
  return (
    <li>
      <span>{t('ct.diag.head', { n: d.n, round: d.round })}</span>
      <span>{d.candidate ? t('ct.diag.of', { candidate: candidateLabel(t, record, d.candidate) }) : t('ct.diag.prefix')}</span>
      <span className="faint">{t(`ct.diag.used.${d.used_by}`)}</span>
      {helpers.length > 0 && <span className="faint ct-detail">{t('ct.diag.helpers', { list: helpers.join(t('ct.sep')) })}</span>}
      {d.findings.length === 0 && <span className="faint ct-detail">{t('ct.diag.none')}</span>}
      {d.findings.slice(0, TOP_FINDINGS).map((f) => <FindingLine key={f.id} finding={f} />)}
      {more > 0 && <span className="faint ct-detail">{tn('ct.diag.more', more)}</span>}
    </li>
  );
}

function FindingLine({ finding: f }: { finding: Finding }) {
  const { t } = useI18n();
  const ids = (list: number[]) => (list.length > TOP_ENTITIES ? [...list.slice(0, TOP_ENTITIES), '…'] : list).join(t('ct.sep'));
  const where = (Object.entries(f.entities) as [EntityKind, number[]][]).map(([kind, list]) => t(`ct.entity.${kind}`, { list: ids(list) }));
  return (
    <span className="ct-detail">
      <Chip tone={FINDING_TONE[f.kind] ?? 'pending'}>{findingLabel(t, f.kind)}</Chip>{' '}
      {[f.op && t('ct.atOp', { op: f.op }), ...where, f.detail].filter(Boolean).join(' · ')}
    </span>
  );
}
