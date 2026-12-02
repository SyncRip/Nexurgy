// "Every result lands in one engineering record": a revision walk-through that shows the three
// record principles at work, closed by the page's final call to action.
// Change one parameter -> downstream deliverables are flagged for review -> the human confirms -> Rev B applies.
import { AlertTriangle, ArrowRight, Check, GitBranch, History, ShieldCheck, type LucideIcon } from 'lucide-react';
import { motion, useInView } from 'motion/react';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { DEFAULT_PARAMS } from '../../domain/bracket';
import type { MessageKey } from '../../i18n/en';
import { useI18n } from '../../i18n/I18nProvider';
import { EASE_OUT, Reveal, useLandingReducedMotion } from './motion';
import { REV_B, revisionDelta } from './sample';

type Phase = 0 | 1 | 2;
type DepId = 'drawing' | 'process' | 'quote';

const PRINCIPLES: { key: 'version' | 'change' | 'review'; Icon: LucideIcon }[] = [
  { key: 'version', Icon: GitBranch },
  { key: 'change', Icon: History },
  { key: 'review', Icon: ShieldCheck },
];
const PHASE_MS: Record<Phase, number> = { 0: 2400, 1: 3400, 2: 0 };

function RecordDemo({ phase }: { phase: Phase }) {
  const { t } = useI18n();
  const reduced = useLandingReducedMotion();
  const d = revisionDelta(DEFAULT_PARAMS, REV_B);
  const modelRev = phase === 0 ? 'Rev A' : 'Rev B';
  const depRev = phase === 2 ? 'Rev B' : 'Rev A';
  const stale = phase === 1;
  const deps: { id: DepId; detail: string }[] = [
    { id: 'drawing', detail: t('landing.record.dep.drawing', { from: d.wall[0], to: d.wall[1] }) },
    { id: 'process', detail: t('landing.record.dep.process', { from: d.stock[0], to: d.stock[1] }) },
    { id: 'quote', detail: t('landing.record.dep.quote', { from: d.stockMass[0], to: d.stockMass[1] }) },
  ];
  // Re-keyed chips replay a short flip whenever their state changes.
  const flip = (i: number) =>
    reduced ? {} : { initial: { opacity: 0, y: 6 }, animate: { opacity: 1, y: 0 }, transition: { duration: 0.35, delay: 0.12 + i * 0.14, ease: EASE_OUT } };
  const gateKey: MessageKey = phase === 0 ? 'landing.record.gate.done' : phase === 1 ? 'landing.record.gate.wait' : 'landing.record.gate.applied';

  return (
    <div className="record-card" data-phase={phase}>
      <div className="record-card-head">
        <History aria-hidden />
        <span>{t('landing.record.card')}</span>
        <span className="record-card-name">{t('landing.sampleName')}</span>
        <span className="pipe-artifact-demo">{t('landing.art.demo')}</span>
      </div>

      <div className="record-revs" aria-hidden>
        <span className="record-rev" data-on>Rev A</span>
        <span className="record-rev-line"><motion.i style={{ originX: 0 }} animate={{ scaleX: phase === 0 ? 0 : 1 }} transition={reduced ? { duration: 0 } : { duration: 0.6, ease: EASE_OUT }} /></span>
        <span className="record-rev" data-on={phase > 0 || undefined}>Rev B</span>
      </div>

      <div className="record-row record-model" data-changed={phase > 0 || undefined}>
        <span className="record-row-name">{t('home.stage.design.h')}</span>
        <motion.span key={modelRev} className="record-chip rev" {...flip(0)}>{modelRev}</motion.span>
        <span className="record-row-detail">
          {phase === 0 ? t('landing.record.model.base', { wall: d.wall[0], mass: d.mass[0] }) : (
            <motion.span key="change" {...flip(0)}>{t('landing.record.model.change', { from: d.wall[0], to: d.wall[1], massFrom: d.mass[0], massTo: d.mass[1] })}</motion.span>
          )}
        </span>
      </div>

      <ul className="record-deps">
        {deps.map((dep, i) => (
          <li key={dep.id} className="record-row" data-stale={stale || undefined}>
            <span className="record-row-name">{t(`home.stage.${dep.id}.h`)}</span>
            <motion.span key={`${depRev}-${stale}`} className="record-chip" data-tone={stale ? 'warn' : 'ok'} {...flip(i + 1)}>
              {stale ? <AlertTriangle aria-hidden /> : <Check aria-hidden />}
              {stale ? t('landing.record.stale') : t('landing.record.ok')}
            </motion.span>
            <span className="record-row-detail">
              <span className="record-based">{t('landing.record.basedOn', { rev: depRev })}</span>
              {phase > 0 && <motion.span key="detail" className="record-diff" {...flip(i + 1)}>{dep.detail}</motion.span>}
            </span>
          </li>
        ))}
      </ul>

      <motion.div key={phase} className="record-gate" data-state={phase === 1 ? 'wait' : 'done'} {...flip(4)}>
        <ShieldCheck aria-hidden />
        <span>{t(gateKey, { rev: phase === 2 ? 'Rev B' : 'Rev A' })}</span>
        {phase === 1 && <span className="art-review-pulse" aria-hidden />}
      </motion.div>
    </div>
  );
}

export function RecordSection({ entry, entryLabel }: { entry: string; entryLabel: string }) {
  const { t } = useI18n();
  const reduced = useLandingReducedMotion();
  const [phase, setPhase] = useState<Phase>(0);
  const [auto, setAuto] = useState(true);
  const demoRef = useRef<HTMLDivElement>(null);
  const inView = useInView(demoRef, { amount: 0.45 });

  // Plays version -> change -> review once while visible; picking a principle takes over.
  useEffect(() => {
    if (!auto || reduced || !inView || phase === 2) return;
    const tm = setTimeout(() => setPhase((p) => (p + 1) as Phase), PHASE_MS[phase]);
    return () => clearTimeout(tm);
  }, [auto, reduced, inView, phase]);

  const pick = (i: Phase) => {
    setAuto(false);
    setPhase(i);
  };

  return (
    <section className="home-section home-record" id="record" tabIndex={-1} aria-labelledby="home-record-title">
      <Reveal className="home-section-heading">
        <h2 id="home-record-title">{t('landing.record.title')}</h2>
        <p>{t('landing.record.body')}</p>
      </Reveal>

      <div className="record-layout">
        <Reveal className="record-demo">
          <div ref={demoRef}>
            <RecordDemo phase={phase} />
          </div>
        </Reveal>
        <div className="record-side">
          <div className="record-principles" role="group" aria-label={t('landing.record.principles')}>
            {PRINCIPLES.map(({ key, Icon }, i) => (
              <Reveal key={key} delay={0.08 * i} y={16}>
                <button type="button" className="record-principle" aria-pressed={phase === i} onClick={() => pick(i as Phase)}>
                  <Icon aria-hidden />
                  <span>
                    <strong>{t(`landing.trust.${key}`)}</strong>
                    <span>{t(`landing.trust.${key}Body`)}</span>
                  </span>
                  {phase === i && auto && !reduced && i < 2 && inView && (
                    <span key={phase} className="record-principle-progress" style={{ animationDuration: `${PHASE_MS[i as Phase]}ms` }} aria-hidden />
                  )}
                </button>
              </Reveal>
            ))}
          </div>
          <Reveal y={16} delay={0.24} className="record-cta">
            <Link to={entry} className="btn primary">{entryLabel}<ArrowRight aria-hidden /></Link>
          </Reveal>
        </div>
      </div>
    </section>
  );
}
