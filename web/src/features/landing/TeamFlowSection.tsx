// "An AI team carries one part through the chain": the project manager breaks the brief down,
// each specialist owns one stage and hands its deliverable to the next, and the human reviews last.
// Desktop pins the deliverable panel beside the steps; narrow screens show each deliverable inline.
import { ArrowRight, Check, ShieldCheck, Sparkles } from 'lucide-react';
import { AnimatePresence, motion, useInView, useScroll, useSpring, useTransform } from 'motion/react';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { paths } from '../../app/nav';
import { DEFAULT_PARAMS } from '../../domain/bracket';
import type { MessageKey } from '../../i18n/en';
import { useI18n } from '../../i18n/I18nProvider';
import { useMediaQuery } from '../../prefs/ThemeProvider';
import { AgentRoleIcon } from '../agent-team/AgentRole';
import { AgentMark } from './AgentMark';
import { Artifact, ARTIFACT_TITLE, STAGE_ROLE, type ArtifactStage, type FlowRole } from './artifacts';
import { EASE_OUT, Reveal, useLandingReducedMotion } from './motion';

const STEPS: ArtifactStage[] = ['brief', 'design', 'drawing', 'process', 'quote'];
/** Who receives the baton after each stage; the last hand-off goes to the human reviewer. */
const NEXT: Record<ArtifactStage, FlowRole | 'you'> = { brief: 'modeling', design: 'drawing', drawing: 'process', process: 'quote', quote: 'you' };
const DONE_KEY: Record<ArtifactStage, MessageKey> = {
  brief: 'landing.flow.status.assigned',
  design: 'landing.flow.status.delivered',
  drawing: 'landing.flow.status.delivered',
  process: 'landing.flow.status.delivered',
  quote: 'landing.flow.status.review',
};
/** Roughly when each deliverable finishes drawing in, so the status flips as the work "completes". */
const WORK_MS: Record<ArtifactStage, number> = { brief: 1100, design: 1500, drawing: 2000, process: 1200, quote: 1300 };

const stageLabel = (stage: ArtifactStage): MessageKey => (stage === 'brief' ? 'landing.flow.brief' : `home.stage.${stage}.h`);
const roleLink = (role: FlowRole) => `${paths.flows('team')}?role=${role}`;

/**
 * True once the employee has "finished" the stage: WORK_MS after `start`, re-armed whenever the stage changes.
 * Shared by the status chip, the panel avatar and the rail marker so they flip together.
 */
function useWorkDone(stage: ArtifactStage, start: boolean, extraMs = 0): boolean {
  const reduced = useLandingReducedMotion();
  const [doneFor, setDoneFor] = useState<ArtifactStage | null>(null);
  useEffect(() => {
    if (!start || reduced) return;
    const tm = setTimeout(() => setDoneFor(stage), WORK_MS[stage] + extraMs);
    return () => clearTimeout(tm);
  }, [stage, start, reduced, extraMs]);
  return reduced || doneFor === stage;
}

function WorkStatus({ stage, done }: { stage: ArtifactStage; done: boolean }) {
  const { t } = useI18n();
  const state = !done ? 'working' : stage === 'quote' ? 'review' : 'done';
  return (
    <span className="flow-status" data-state={state}>
      {done ? state === 'review' ? <ShieldCheck aria-hidden /> : <Check aria-hidden /> : <span className="flow-status-dots" aria-hidden><i /><i /><i /></span>}
      {t(done ? DONE_KEY[stage] : 'landing.flow.status.working')}
    </span>
  );
}

function Deliverable({ stage, done }: { stage: ArtifactStage; done: boolean }) {
  const { t } = useI18n();
  const role = STAGE_ROLE[stage];
  const next = NEXT[stage];
  return (
    <div className="pipe-artifact" data-stage={stage}>
      <div className="pipe-artifact-head">
        <span className="flow-avatar" data-role={role}><AgentMark role={role} working={!done} /></span>
        <span className="pipe-artifact-who">
          <strong>{t(`team.role.${role}`)}</strong>
          <span>{t(ARTIFACT_TITLE[stage])}</span>
        </span>
        <WorkStatus stage={stage} done={done} />
      </div>
      <div className="pipe-artifact-body">
        <Artifact stage={stage} p={DEFAULT_PARAMS} />
      </div>
      <div className="pipe-artifact-foot">
        <span className="pipe-artifact-demo">{t('landing.art.demo')}</span>
        <span className="flow-next" data-done={done || undefined}>
          <span>{t('landing.flow.next')}</span>
          {/* Hand-off: once delivered, a light runs along the link to the next employee. */}
          <span className="flow-beam" aria-hidden><i /></span>
          <ArrowRight aria-hidden />
          {next === 'you' ? <ShieldCheck aria-hidden /> : <AgentRoleIcon role={next} />}
          <strong>{next === 'you' ? t('landing.flow.you') : t(`team.role.${next}`)}</strong>
        </span>
      </div>
    </div>
  );
}

function Step({ stage, index, active, working, inline, onActive }: { stage: ArtifactStage; index: number; active: boolean; working: boolean; inline: boolean; onActive: (i: number) => void }) {
  const { t } = useI18n();
  const role = STAGE_ROLE[stage];
  const ref = useRef<HTMLLIElement>(null);
  // The step crossing the middle band of the viewport drives the pinned panel.
  const inBand = useInView(ref, { margin: '-45% 0px -45% 0px' });
  const seen = useInView(ref, { once: true, amount: 0.2 });
  useEffect(() => {
    if (inBand) onActive(index);
  }, [inBand, index, onActive]);
  const inlineDone = useWorkDone(stage, inline && seen);
  const markerWorking = inline ? seen && !inlineDone : working;
  return (
    <li ref={ref} className="pipe-step" data-active={active || undefined} data-role={role}>
      <span className="pipe-step-marker" aria-hidden><AgentMark role={role} working={markerWorking} /></span>
      <div className="pipe-step-copy">
        <span className="pipe-step-kicker">{t(stageLabel(stage))}</span>
        <h3>{t(`landing.pipe.${stage}.title`)}</h3>
        <p>{t(`landing.pipe.${stage}.body`)}</p>
        <div className="flow-agent">
          <span className="flow-agent-name">
            <strong>{t(`team.role.${role}`)}</strong>
            <span className="flow-agent-ai"><Sparkles aria-hidden />AI</span>
          </span>
          <span className="flow-agent-duty">{t(`landing.team.${role}`)}</span>
          <Link className="home-text-link flow-agent-link" to={roleLink(role)}>
            {t('landing.flow.roleLink')}
            <ArrowRight aria-hidden />
          </Link>
        </div>
      </div>
      {inline && seen && <Deliverable stage={stage} done={inlineDone} />}
    </li>
  );
}

/**
 * Desktop-only pinned deliverable. Its in-view hook mounts with the panel, so a section that first
 * rendered narrow (or was narrowed and widened again) still notices the panel; `seen` latches in the parent.
 */
function PinnedStage({ active, seen, done, onSeen }: { active: number; seen: boolean; done: boolean; onSeen: (seen: true) => void }) {
  const reduced = useLandingReducedMotion();
  const ref = useRef<HTMLDivElement>(null);
  // Mount the pinned deliverable only once it is on screen so its draw-in is actually seen.
  const inView = useInView(ref, { once: true, amount: 0.3 });
  useEffect(() => {
    if (inView) onSeen(true);
  }, [inView, onSeen]);
  const stage = STEPS[active];
  return (
    <div className="pipe-stage" ref={ref}>
      <div className="pipe-stage-dots" aria-hidden>
        {STEPS.map((s, i) => <span key={s} data-on={i === active || undefined} />)}
      </div>
      <AnimatePresence mode="wait" initial={false}>
        {seen && (
          <motion.div
            key={stage}
            className="pipe-stage-slot"
            initial={reduced ? false : { opacity: 0, y: 18, scale: 0.985 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={reduced ? { opacity: 0, transition: { duration: 0 } } : { opacity: 0, y: -14, scale: 0.985 }}
            transition={{ duration: 0.4, ease: EASE_OUT }}
          >
            <Deliverable stage={stage} done={done} />
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

export function TeamFlowSection() {
  const { t } = useI18n();
  const reduced = useLandingReducedMotion();
  const narrow = useMediaQuery('(max-width: 1023px)');
  const [active, setActive] = useState(0);
  const listRef = useRef<HTMLOListElement>(null);
  const [stageSeen, setStageSeen] = useState(false);
  const { scrollYProgress } = useScroll({ target: listRef, offset: ['start center', 'end center'] });
  const rail = useSpring(scrollYProgress, { stiffness: 140, damping: 28, mass: 0.4 });
  // The bright head of the rail rides on the scroll progress: the baton moving down the team.
  const railHead = useTransform(rail, (v) => `${(v - 1) * 100}%`);
  const stage = STEPS[active];
  // Desktop deliverables mount after the previous one's 0.4 s exit, hence the extra delay.
  const deskDone = useWorkDone(stage, stageSeen && !narrow, 400);

  return (
    <section className="home-section home-pipeline" id="flow" tabIndex={-1} aria-labelledby="home-flow-title">
      <Reveal className="home-section-heading">
        <h2 id="home-flow-title">{t('landing.flow.title')}</h2>
        <p>{t('landing.flow.body')}</p>
      </Reveal>
      <div className="pipe-layout">
        <div className="pipe-steps-wrap">
          <div className="pipe-rail" aria-hidden>
            <motion.span className="pipe-rail-fill" style={reduced ? { scaleY: 1 } : { scaleY: rail }} />
            {!reduced && <motion.span className="pipe-rail-head" style={{ y: railHead }} />}
          </div>
          <ol className="pipe-steps" ref={listRef}>
            {STEPS.map((s, i) => (
              <Step key={s} stage={s} index={i} active={i === active} working={i === active && stageSeen && !narrow && !deskDone} inline={narrow} onActive={setActive} />
            ))}
          </ol>
          <Reveal className="flow-close">
            <span className="flow-close-mark" aria-hidden><ShieldCheck /></span>
            <div>
              <strong>{t('landing.flow.close.title')}</strong>
              <p>{t('landing.flow.close.body')}</p>
            </div>
          </Reveal>
        </div>
        {!narrow && <PinnedStage active={active} seen={stageSeen} done={deskDone} onSeen={setStageSeen} />}
      </div>
    </section>
  );
}
