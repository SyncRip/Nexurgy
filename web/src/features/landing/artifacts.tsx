// What each AI employee hands over for the sample part, rendered from its parameters.
import { CircleDashed, ShieldCheck } from 'lucide-react';
import { motion } from 'motion/react';
import { useEffect, useId, useState, type ReactNode } from 'react';
import { layout, MATERIALS } from '../../domain/bracket';
import { templateFeatures } from '../../domain/engineering';
import type { BracketParams, FeatureRef } from '../../domain/types';
import type { MessageKey } from '../../i18n/en';
import { useI18n } from '../../i18n/I18nProvider';
import { AgentMark } from './AgentMark';
import { FeatureView } from './FeatureView';
import { CountUp, EASE_OUT, useLandingReducedMotion } from './motion';
import { SAMPLE_MATERIAL, sampleEstimate, sampleFeatures, sampleProcess, type SampleFeatureGroup } from './sample';

/** "H-01 ~ H-04" for a run, "B-01, B-02" for a pair (locale-neutral). */
const idSpan = (ids: string[]) => (ids.length > 2 ? `${ids[0]} ~ ${ids[ids.length - 1]}` : ids.join(', '));

export type ArtifactStage = 'brief' | 'design' | 'drawing' | 'process' | 'quote';
export type FlowRole = 'manager' | 'modeling' | 'drawing' | 'process' | 'quote';

/** The AI employee accountable for each stage of the flow. */
export const STAGE_ROLE: Record<ArtifactStage, FlowRole> = {
  brief: 'manager',
  design: 'modeling',
  drawing: 'drawing',
  process: 'process',
  quote: 'quote',
};

/** Staggered list item entrance shared by the artifact lists. */
function useItem(reduced: boolean) {
  return (i: number, base = 0.15) =>
    reduced
      ? {}
      : {
          initial: { opacity: 0, x: 14 },
          animate: { opacity: 1, x: 0 },
          transition: { duration: 0.45, delay: base + i * 0.07, ease: EASE_OUT },
        };
}

/** The project manager's breakdown: one task per specialist, then the human review. */
function BriefArtifact({ p }: { p: BracketParams }) {
  const { t } = useI18n();
  const reduced = useLandingReducedMotion();
  const item = useItem(reduced);
  const holes = templateFeatures(p).filter((f) => f.kind === 'cbore_hole').length;
  const tasks = ['design', 'drawing', 'process', 'quote'] as const;
  return (
    <div className="art-brief">
      <motion.div className="art-brief-input" {...item(0, 0.05)}>
        <span className="art-caption">{t('landing.art.brief.input')}</span>
        <p>{t('landing.art.brief.summary', { material: SAMPLE_MATERIAL, bore: p.boreDia, center: p.centerDist, holes })}</p>
      </motion.div>
      <span className="art-caption">{t('landing.art.brief.tasks')}</span>
      <ol className="art-task-list">
        {tasks.map((s, i) => (
          <motion.li key={s} {...item(i, 0.35)}>
            <span className="art-task-icon"><AgentMark role={STAGE_ROLE[s]} /></span>
            <span className="art-task-name">{t(`home.stage.${s}.h`)}</span>
            <span className="art-task-who">{t(`team.role.${STAGE_ROLE[s]}`)}</span>
            <span className="art-task-state">{t('landing.flow.status.assigned')}</span>
          </motion.li>
        ))}
        <motion.li className="is-human" {...item(tasks.length, 0.35)}>
          <span className="art-task-icon"><ShieldCheck aria-hidden /></span>
          <span className="art-task-name">{t('landing.art.brief.review')}</span>
          <span className="art-task-who">{t('landing.flow.you')}</span>
          <span className="art-task-state">{t('landing.art.brief.waiting')}</span>
        </motion.li>
      </ol>
    </div>
  );
}

const GROUP_REF: Record<SampleFeatureGroup, FeatureRef> = { cbore: 'cbores', bore: 'bores', tap: 'taps', pocket: 'pocket' };
const HIGHLIGHT_START_MS = 1300;
const HIGHLIGHT_STEP_MS = 1700;

/** Steps through the feature groups once the list has drawn in; hovering a row takes over. */
function useFeatureCycle(count: number, reduced: boolean, paused: boolean) {
  const [index, setIndex] = useState<number | null>(null);
  useEffect(() => {
    if (reduced || paused) return;
    const tm = setTimeout(() => setIndex((i) => (i === null ? 0 : (i + 1) % count)), index === null ? HIGHLIGHT_START_MS : HIGHLIGHT_STEP_MS);
    return () => clearTimeout(tm);
  }, [index, count, reduced, paused]);
  return index;
}

function ModelArtifact({ p }: { p: BracketParams }) {
  const { t } = useI18n();
  const reduced = useLandingReducedMotion();
  const item = useItem(reduced);
  const est = sampleEstimate(p);
  const groups = sampleFeatures(p);
  const [hover, setHover] = useState<number | null>(null);
  const cycled = useFeatureCycle(groups.length, reduced, hover !== null);
  const hot = hover ?? cycled;
  return (
    <div className="art-model">
      <FeatureView p={p} highlight={hot === null ? null : GROUP_REF[groups[hot].group]} label={t('home.hero.fallbackAlt')} reduced={reduced} />
      <div className="art-model-side">
        <ul className="art-feature-list" onMouseLeave={() => setHover(null)}>
          {groups.map((f, i) => (
            <motion.li key={f.group} data-hot={hot === i || undefined} onMouseEnter={() => setHover(i)} {...item(i, 0.35)}>
              <span className="art-feature-name">{t(`landing.art.feature.${f.group}`)}</span>
              <span className="art-feature-ids">{f.ids.length > 1 ? `${f.ids.length} × ${idSpan(f.ids)}` : f.ids[0]}</span>
              <span className="art-feature-spec">{f.spec}</span>
            </motion.li>
          ))}
        </ul>
        <dl className="art-stats">
          <div><dt>{t('landing.art.volume')}</dt><dd><CountUp value={est.volumeCm3} decimals={1} /> cm³</dd></div>
          <div><dt>{t('landing.hud.mass')}</dt><dd><CountUp value={est.netMassG} /> g</dd></div>
        </dl>
      </div>
    </div>
  );
}

/**
 * First-angle drawing: front view, top view below it, and section A-A (cut on the symmetry
 * plane, showing the pocket depth) on the right. Every number comes from the template parameters.
 */
function DrawingArtifact({ p }: { p: BracketParams }) {
  const { t } = useI18n();
  const reduced = useLandingReducedMotion();
  const hatchId = `dwg-hatch-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const L = layout(p);
  const T = p.baseThk;
  const Hh = p.wallHeight;
  const D = p.baseDepth;
  const fx = 34;
  const fy = 48;
  const ty = fy + Hh + 40;
  const sx = fx + p.length + 42;
  const W = sx + D + 38;
  const H = ty + D + 50;
  const X = (x: number) => fx + x + p.length / 2;
  const FY = (y: number) => fy + Hh - y;
  const TZ = (z: number) => ty + z + D / 2;
  const SZ = (z: number) => sx + z + D / 2;
  const feats = templateFeatures(p);
  const bores = feats.filter((f) => f.kind === 'bore');
  const taps = feats.filter((f) => f.kind === 'tapped_hole');
  const cbores = feats.filter((f) => f.kind === 'cbore_hole');
  const cr = p.cboreDia / 2;
  const hr = p.mountHoleDia / 2;
  const cd = p.cboreDepth;
  const boreR = p.boreDia / 2;
  const tapR = taps[0]?.dia / 2 || 1.65;

  let n = 0;
  const stroke = () => {
    const i = n++;
    return reduced ? {} : { initial: { pathLength: 0 }, animate: { pathLength: 1 }, transition: { duration: 0.7, delay: 0.1 + i * 0.05, ease: EASE_OUT } };
  };
  const fade = (delay: number) => (reduced ? {} : { initial: { opacity: 0 }, animate: { opacity: 1 }, transition: { duration: 0.4, delay } });
  const DIM_DELAY = 1;

  const hDim = (x1: number, x2: number, y: number, from: number, label: string) => (
    <g>
      <line x1={x1} y1={from} x2={x1} y2={y + (from > y ? -3 : 3)} className="ext" />
      <line x1={x2} y1={from} x2={x2} y2={y + (from > y ? -3 : 3)} className="ext" />
      <line x1={x1} y1={y} x2={x2} y2={y} />
      <path d={`M${x1} ${y} l3 -1.2 v2.4 z M${x2} ${y} l-3 -1.2 v2.4 z`} className="arrow" />
      <text x={(x1 + x2) / 2} y={y - 2} textAnchor="middle">{label}</text>
    </g>
  );
  const vDim = (y1: number, y2: number, x: number, from: number, label: string) => (
    <g>
      <line x1={from} y1={y1} x2={x + (from > x ? -3 : 3)} y2={y1} className="ext" />
      <line x1={from} y1={y2} x2={x + (from > x ? -3 : 3)} y2={y2} className="ext" />
      <line x1={x} y1={y1} x2={x} y2={y2} />
      <path d={`M${x} ${y1} l-1.2 3 h2.4 z M${x} ${y2} l-1.2 -3 h2.4 z`} className="arrow" />
      <text x={x - 2} y={(y1 + y2) / 2} textAnchor="middle" transform={`rotate(-90 ${x - 2} ${(y1 + y2) / 2})`}>{label}</text>
    </g>
  );
  const pts = (q: [number, number][]) => q.map(([z, y]) => `${SZ(z)},${FY(y)}`).join(' ');

  // Section A-A on the symmetry plane: the L profile with the pocket cut into the base.
  const zF = L.holeZFront;
  const pz0 = L.pocketCz - p.pocketWidth / 2;
  const pz1 = L.pocketCz + p.pocketWidth / 2;
  const pd = p.pocketDepth;
  const section: [number, number][] = [
    [L.wallZ0, 0], [D / 2, 0], [D / 2, T], [pz1, T], [pz1, T - pd], [pz0, T - pd], [pz0, T], [L.wallZ1, T], [L.wallZ1, Hh], [L.wallZ0, Hh],
  ];

  const boreLeader = { x: X(p.centerDist / 2) + boreR * Math.SQRT1_2, y: FY(p.boreHeight) - boreR * Math.SQRT1_2 };
  const tapRef = taps[1] ?? taps[0];
  const tapLeader = { x: X(tapRef.pos[0]) - 1.5, y: FY(tapRef.pos[1]) - 1.5 };
  const cbRef = cbores.find((f) => f.id === 'H-01') ?? cbores[0];
  const cbLeader = { x: X(cbRef.pos[0]) + cr * Math.SQRT1_2, y: TZ(cbRef.pos[1]) + cr * Math.SQRT1_2 };
  const cutX = X(0);

  return (
    <svg className="art-drawing" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={t('landing.art.drawing.title')}>
      <defs>
        <pattern id={hatchId} patternUnits="userSpaceOnUse" width="2.6" height="2.6" patternTransform="rotate(45)">
          <line x1="0" y1="0" x2="0" y2="2.6" className="dwg-hatch-line" />
        </pattern>
      </defs>

      <g className="dwg-solid">
        {/* Front view: outline, base step, rib edges, bearing bores */}
        <motion.rect x={X(-p.length / 2)} y={FY(Hh)} width={p.length} height={Hh} {...stroke()} />
        <motion.line x1={X(-p.length / 2)} y1={FY(T)} x2={X(p.length / 2)} y2={FY(T)} {...stroke()} />
        {[-1, 1].map((sgn) => (
          <motion.line key={sgn} x1={X(sgn * (p.length / 2 - p.ribThk))} y1={FY(T)} x2={X(sgn * (p.length / 2 - p.ribThk))} y2={FY(T + L.ribHeight)} {...stroke()} />
        ))}
        {bores.map((f) => (
          <motion.circle key={f.id} cx={X(f.pos[0])} cy={FY(f.pos[1])} r={f.dia / 2} className="accent" {...stroke()} />
        ))}
        {/* Top view: outline, wall face, ribs, pocket */}
        <motion.rect x={X(-p.length / 2)} y={TZ(-D / 2)} width={p.length} height={D} {...stroke()} />
        <motion.line x1={X(-p.length / 2)} y1={TZ(L.wallZ1)} x2={X(p.length / 2)} y2={TZ(L.wallZ1)} {...stroke()} />
        {[-1, 1].map((sgn) => (
          <motion.rect key={sgn} x={sgn > 0 ? X(p.length / 2 - p.ribThk) : X(-p.length / 2)} y={TZ(L.wallZ1)} width={p.ribThk} height={L.ribDepth} {...stroke()} />
        ))}
        <motion.rect x={X(-p.pocketLen / 2)} y={TZ(L.pocketCz - p.pocketWidth / 2)} width={p.pocketLen} height={p.pocketWidth} rx={p.pocketR} className="accent" {...stroke()} />
        {/* Section A-A: hatched cut, rib edge beyond the cutting plane */}
        <motion.polygon points={pts(section)} fill={`url(#${hatchId})`} {...stroke()} />
        <motion.line x1={SZ(L.wallZ1)} y1={FY(T + L.ribHeight)} x2={SZ(L.wallZ1 + L.ribDepth)} y2={FY(T)} {...stroke()} />
      </g>

      {/* Small round features fade in: their circles are too short for a draw-in */}
      <motion.g className="dwg-solid" {...fade(0.55)}>
        {taps.map((f) => (
          <g key={f.id}>
            <circle cx={X(f.pos[0])} cy={FY(f.pos[1])} r={tapR} />
            <path className="thin" d={`M${X(f.pos[0]) + 2} ${FY(f.pos[1])} A2 2 0 1 1 ${X(f.pos[0])} ${FY(f.pos[1]) + 2}`} fill="none" />
          </g>
        ))}
        {cbores.map((f) => (
          <g key={f.id}>
            <circle cx={X(f.pos[0])} cy={TZ(f.pos[1])} r={cr} />
            <circle cx={X(f.pos[0])} cy={TZ(f.pos[1])} r={hr} className="thin" />
          </g>
        ))}
      </motion.g>

      {/* Hidden edges in the front view: pocket and counterbores */}
      <motion.g className="dwg-hidden" {...fade(0.7)}>
        <path d={`M${X(-p.pocketLen / 2)} ${FY(T)} V${FY(T - p.pocketDepth)} H${X(p.pocketLen / 2)} V${FY(T)}`} />
        {[-1, 1].map((sgn) => {
          const x = sgn * L.holeX;
          return <path key={sgn} d={`M${X(x - hr)} ${FY(0)} V${FY(T - cd)} H${X(x - cr)} V${FY(T)} M${X(x + hr)} ${FY(0)} V${FY(T - cd)} H${X(x + cr)} V${FY(T)}`} />;
        })}
      </motion.g>

      <motion.g className="dwg-center" {...fade(0.2)}>
        <line x1={X(-p.centerDist / 2 - boreR - 5)} y1={FY(p.boreHeight)} x2={X(p.centerDist / 2 + boreR + 5)} y2={FY(p.boreHeight)} />
        {bores.map((f) => (
          <g key={f.id}>
            <line x1={X(f.pos[0])} y1={FY(p.boreHeight + boreR + 5)} x2={X(f.pos[0])} y2={FY(p.boreHeight - boreR - 5)} />
            <circle cx={X(f.pos[0])} cy={FY(f.pos[1])} r={L.tapRadius} fill="none" />
          </g>
        ))}
        <line x1={X(0)} y1={fy - 4} x2={X(0)} y2={FY(0) + 4} />
        <line x1={X(0)} y1={TZ(-D / 2) - 4} x2={X(0)} y2={TZ(D / 2) + 4} />
      </motion.g>

      {/* Cutting plane A-A on the top view */}
      <motion.g className="dwg-cut" {...fade(0.8)}>
        {[TZ(-D / 2) - 9, TZ(D / 2) + 3].map((y) => (
          <g key={y}>
            <line x1={cutX} y1={y} x2={cutX} y2={y + 6} />
            <path d={`M${cutX} ${y + 3} h6`} fill="none" />
            <path d={`M${cutX + 8} ${y + 3} l-2.6 -1.4 v2.8 z`} className="arrow" />
            <text x={cutX + 10} y={y + 5}>A</text>
          </g>
        ))}
      </motion.g>

      <motion.g className="dwg-dim" {...fade(DIM_DELAY)}>
        {/* front view */}
        {vDim(FY(0), FY(Hh), fx - 14, X(-p.length / 2) - 2, String(Hh))}
        {hDim(X(-p.centerDist / 2), X(p.centerDist / 2), fy - 12, FY(p.boreHeight + boreR + 6), String(p.centerDist))}
        {vDim(FY(0), FY(p.boreHeight), X(p.length / 2) + 14, X(p.centerDist / 2) + boreR + 6, String(p.boreHeight))}
        <path d={`M${boreLeader.x} ${boreLeader.y} L${boreLeader.x + 12} ${boreLeader.y - 12} h22`} fill="none" />
        <text x={boreLeader.x + 14} y={boreLeader.y - 14}>{`2×Ø${p.boreDia}`}</text>
        <path d={`M${tapLeader.x} ${tapLeader.y} L${fx + 40} ${fy - 20} H${fx}`} fill="none" />
        <text x={fx} y={fy - 22}>{`${taps.length}×M4-6H ↧10`}</text>
        {/* top view */}
        {hDim(X(-L.holeX), X(L.holeX), TZ(D / 2) + 18, TZ(zF) + cr + 1, String(2 * L.holeX))}
        {hDim(X(-p.length / 2), X(p.length / 2), TZ(D / 2) + 32, TZ(D / 2) + 2, String(p.length))}
        <path d={`M${cbLeader.x} ${cbLeader.y} L${X(p.length / 2) + 6} ${cbLeader.y + 7} h28`} fill="none" />
        <text x={X(p.length / 2) + 7} y={cbLeader.y + 5}>{`${cbores.length}×Ø${p.mountHoleDia}`}</text>
        <text x={X(p.length / 2) + 7} y={cbLeader.y + 13}>{`⌴Ø${p.cboreDia} ↧${p.cboreDepth}`}</text>
        <text x={X(0)} y={TZ(L.pocketCz) + 2} textAnchor="middle">{`${p.pocketLen}×${p.pocketWidth} ↧${p.pocketDepth} R${p.pocketR}`}</text>
        {/* section */}
        {hDim(SZ(-D / 2), SZ(D / 2), FY(0) + 16, FY(0) + 2, String(D))}
        {hDim(SZ(L.wallZ0), SZ(L.wallZ1), FY(Hh) - 9, FY(Hh) - 2, String(p.wallThk))}
        {vDim(FY(0), FY(T), SZ(D / 2) + 12, SZ(D / 2) + 2, String(T))}
      </motion.g>

      <motion.g className="dwg-label" {...fade(0.3)}>
        <text x={fx} y={fy - 36}>{t('landing.art.drawing.front')}</text>
        <text x={fx} y={ty - 12}>{t('landing.art.drawing.top')}</text>
        <text x={sx} y={fy - 36}>{t('landing.art.drawing.section')}</text>
      </motion.g>

      <motion.g className="dwg-title" {...fade(DIM_DELAY + 0.2)}>
        <rect x={sx} y={ty + 18} width={D} height={40} />
        <line x1={sx} y1={ty + 32} x2={sx + D} y2={ty + 32} />
        <line x1={sx} y1={ty + 45} x2={sx + D} y2={ty + 45} />
        <text x={sx + 4} y={ty + 28} className="strong">{t('landing.sampleName')}</text>
        <text x={sx + 4} y={ty + 41}>{SAMPLE_MATERIAL}</text>
        <text x={sx + 4} y={ty + 54}>GB-01 · 1:1 · mm</text>
      </motion.g>
    </svg>
  );
}

function ProcessArtifact({ p }: { p: BracketParams }) {
  const { t } = useI18n();
  const reduced = useLandingReducedMotion();
  const item = useItem(reduced);
  const ops = sampleProcess(p);
  return (
    <div className="art-process">
      <ol className="art-op-list">
        {ops.map((op, i) => (
          <motion.li key={op.id} {...item(i, 0.1)}>
            <span className="art-op-no">{op.no}</span>
            <span className="art-op-name">{t(`landing.art.op.${op.id}`)}</span>
            <span className="art-op-spec">{op.spec}</span>
            {op.features.length > 0 && <span className="art-op-refs">{idSpan(op.features)}</span>}
          </motion.li>
        ))}
      </ol>
    </div>
  );
}

function QuoteArtifact({ p }: { p: BracketParams }) {
  const { t } = useI18n();
  const reduced = useLandingReducedMotion();
  const item = useItem(reduced);
  const est = sampleEstimate(p);
  const stats: { key: MessageKey; node: ReactNode }[] = [
    { key: 'landing.hud.mass', node: <><CountUp value={est.netMassG} /> g</> },
    { key: 'landing.art.stockMass', node: <><CountUp value={est.stockMassKg} decimals={2} /> kg</> },
    { key: 'landing.art.removal', node: <><CountUp value={est.removalPct} decimals={1} /> %</> },
    { key: 'landing.art.surface', node: <><CountUp value={est.surfaceDm2} decimals={2} /> dm²</> },
  ];
  return (
    <div className="art-quote">
      <div className="art-quote-material">
        <span>{t('landing.art.quote.material')}</span>
        <strong>{MATERIALS[SAMPLE_MATERIAL].id}</strong>
      </div>
      <dl className="art-quote-grid">
        {stats.map((s, i) => (
          <motion.div key={s.key} {...item(i, 0.1)}>
            <dt>{t(s.key)}</dt>
            <dd>{s.node}</dd>
          </motion.div>
        ))}
      </dl>
      <div className="art-pending">
        <span className="art-caption">{t('landing.art.pending')}</span>
        <div className="art-pending-chips">
          {(['qty', 'finish', 'lead'] as const).map((k, i) => (
            <motion.span key={k} className="art-pending-chip" {...item(i, 0.5)}>
              <CircleDashed aria-hidden />
              {t(`landing.art.pending.${k}`)}
            </motion.span>
          ))}
        </div>
      </div>
      <motion.div className="art-review" {...item(0, 0.8)}>
        <ShieldCheck aria-hidden />
        <span>{t('landing.art.review')}</span>
        <span className="art-review-pulse" aria-hidden />
      </motion.div>
    </div>
  );
}

export function Artifact({ stage, p }: { stage: ArtifactStage; p: BracketParams }) {
  switch (stage) {
    case 'brief':
      return <BriefArtifact p={p} />;
    case 'design':
      return <ModelArtifact p={p} />;
    case 'drawing':
      return <DrawingArtifact p={p} />;
    case 'process':
      return <ProcessArtifact p={p} />;
    case 'quote':
      return <QuoteArtifact p={p} />;
  }
}

export const ARTIFACT_TITLE: Record<ArtifactStage, MessageKey> = {
  brief: 'landing.art.brief.title',
  design: 'landing.art.model.title',
  drawing: 'landing.art.drawing.title',
  process: 'landing.art.process.title',
  quote: 'landing.art.quote.title',
};
