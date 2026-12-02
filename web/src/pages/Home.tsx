// The public Nexurgy homepage keeps its interactive sample separate from engineering records.
import { ArrowDown, ArrowRight, CircleDashed, Crosshair, Hand, Layers3, Maximize2, Menu, Minimize2, Pause, Play, Sparkles, X } from 'lucide-react';
import { motion, useScroll, useSpring } from 'motion/react';
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { paths } from '../app/nav';
import { useAuth } from '../auth/AuthProvider';
import { Wordmark } from '../components/Logo';
import { LanguageToggle, ThemeToggle } from '../components/shell/Prefs';
import { DEFAULT_PARAMS, layout, MATERIALS, metrics } from '../domain/bracket';
import { IsoSketch } from '../features/landing/IsoSketch';
import { Reveal, useLandingReducedMotion } from '../features/landing/motion';
import { RecordSection } from '../features/landing/RecordSection';
import { TeamFlowSection } from '../features/landing/TeamFlowSection';
import type { MessageKey } from '../i18n/en';
import { useI18n } from '../i18n/I18nProvider';
import { useMediaQuery, useReducedMotion } from '../prefs/ThemeProvider';
import type { HeroLabel, HeroScene, HeroStage } from '../three/hero';

const STAGES: { id: HeroStage; n: string }[] = [
  { id: 'design', n: '01' },
  { id: 'drawing', n: '02' },
  { id: 'process', n: '03' },
  { id: 'quote', n: '04' },
];
const STAGE_MS = 6500;
const SAMPLE_METRICS = metrics(DEFAULT_PARAMS, 'AL6061-T651');

/** One full-width frame: the copy sits on the left, the 3D sample fills the frame and is offset to the right. */
function HeroView({ labels, copy }: { labels: HeroLabel[]; copy: ReactNode }) {
  const { t } = useI18n();
  const reduced = useReducedMotion();
  const narrow = useMediaQuery('(max-width: 767px)');
  // Wide screens overlay the copy on the left of the scene, so the model is offset to the right.
  const wide = useMediaQuery('(min-width: 1024px)');
  const hostRef = useRef<HTMLDivElement>(null);
  const labelRef = useRef<HTMLDivElement>(null);
  const sceneRef = useRef<HeroScene | null>(null);
  const [status, setStatus] = useState<'loading' | 'ready' | 'fallback'>('loading');
  const [failReason, setFailReason] = useState<{ key: MessageKey; message?: string } | null>(null);
  const [stage, setStage] = useState<HeroStage>('design');
  const [auto, setAuto] = useState(true);
  const [explode, setExplode] = useState(false);
  const [interactive, setInteractive] = useState(false);
  const [nudge, setNudge] = useState(0);
  const initial = useRef({ reduced, wide });

  useEffect(() => {
    let alive = true;
    let scene: HeroScene | null = null;
    import('../three/hero')
      .then(({ HeroScene, webglAvailable }) => {
        if (!alive || !hostRef.current || !labelRef.current) return;
        if (!webglAvailable() || new URLSearchParams(window.location.search).has('nowebgl')) {
          setFailReason({ key: 'home.hero.noWebgl' });
          setStatus('fallback');
          return;
        }
        try {
          scene = new HeroScene(hostRef.current, labelRef.current, DEFAULT_PARAMS, {
            reducedMotion: initial.current.reduced,
            layout: initial.current.wide ? 'split' : 'stack',
          });
          sceneRef.current = scene;
          setStatus('ready');
        } catch (e) {
          setFailReason({ key: 'home.hero.initFailed', message: (e as Error).message });
          setStatus('fallback');
        }
      })
      .catch(() => {
        if (!alive) return;
        setFailReason({ key: 'home.hero.loadFailed' });
        setStatus('fallback');
      });
    return () => {
      alive = false;
      scene?.dispose();
      sceneRef.current = null;
    };
  }, []);

  useEffect(() => sceneRef.current?.setLabels(labels), [labels, status]);
  useEffect(() => sceneRef.current?.setReducedMotion(reduced || !auto), [reduced, auto, status]);
  useEffect(() => sceneRef.current?.setStage(stage), [stage, status]);
  useEffect(() => sceneRef.current?.setExplode(explode), [explode, status]);
  useEffect(() => sceneRef.current?.setInteractive(!narrow || interactive), [narrow, interactive, status]);
  useEffect(() => sceneRef.current?.setLayout(wide ? 'split' : 'stack'), [wide, status]);

  useEffect(() => {
    if (!auto || reduced || status !== 'ready') return;
    const tm = setTimeout(() => {
      if (document.hidden) return setNudge((n) => n + 1);
      setExplode(false);
      setStage((s) => STAGES[(STAGES.findIndex((x) => x.id === s) + 1) % STAGES.length].id);
    }, STAGE_MS);
    return () => clearTimeout(tm);
  }, [stage, auto, reduced, status, nudge]);

  const pick = (id: HeroStage) => {
    setAuto(false);
    setExplode(false);
    setStage(id);
  };
  const reason = failReason ? t(failReason.key, { message: failReason.message ?? '' }) : '';
  const p = DEFAULT_PARAMS;

  return (
    <div className="hero-showcase" data-stage={stage} data-status={status}>
      <div className="hero-showcase-head">
        <span className="hero-head-title">
          <Layers3 aria-hidden />
          <span>{t('landing.specimen')}</span>
        </span>
        <span className="hero-sample-id">GB-01</span>
      </div>
      <div className="hero-body">
        <div className="hero-copy">{copy}</div>
        <div className="hero-stage-area" role="region" aria-label={t('landing.specimen')}>
          <div className="hero-canvas" ref={hostRef} />
          <div className="hero-scrim" aria-hidden />
          <div className="hero-labels" ref={labelRef} aria-hidden />
          <div className="hero-hud-overlay" aria-hidden>
            <div className="hero-hud-coords">
              <Crosshair />
              <span>{t('landing.hud.coords')}</span>
            </div>
            <div className="hero-hud-readout">
              <span>{MATERIALS['AL6061-T651'].id}</span>
              <span>·</span>
              <span>{`${p.length}×${p.wallHeight}×${p.baseDepth} mm`}</span>
              <span>·</span>
              <span>{`${Math.round(SAMPLE_METRICS.mass)} g`}</span>
            </div>
          </div>
          {status === 'loading' && (
            <div className="hero-loading" role="status">
              <IsoSketch p={DEFAULT_PARAMS} label={t('home.hero.fallbackAlt')} />
              <span>{t('home.hero.loading')}</span>
            </div>
          )}
          {status === 'fallback' && (
            <div className="hero-fallback">
              <IsoSketch p={DEFAULT_PARAMS} label={t('home.hero.fallbackAlt')} />
              <div className="hero-fallback-note" role="status">
                <CircleDashed aria-hidden />
                <span>{t('home.hero.fallbackNote', { reason })}</span>
              </div>
            </div>
          )}
        </div>
      </div>
      <div className="hero-showcase-foot">
        <div className="hero-sample-caption">
          <strong>{t('landing.sampleName')}</strong>
          <span>{t('landing.sampleNote')}{!narrow && ` · ${t('home.hero.dragHint')}`}</span>
        </div>
        <div className="hero-stage-tabs" role="group" aria-label={t('home.stagesLabel')}>
          {STAGES.map((st) => (
            <button key={st.id} type="button" className="hero-stage-tab" aria-pressed={stage === st.id} disabled={status !== 'ready'} onClick={() => pick(st.id)}>
              <span className="hero-stage-tab-n">{st.n}</span>
              <span>{t(`home.stage.${st.id}.h`)}</span>
              {stage === st.id && auto && !reduced && status === 'ready' && <span key={stage} className="stage-progress" style={{ animationDuration: `${STAGE_MS}ms` }} />}
            </button>
          ))}
        </div>
        <div className="hero-tools">
          {status === 'ready' && stage === 'design' && (
            <button type="button" className="btn sm" aria-pressed={explode} onClick={() => { setAuto(false); setExplode((v) => !v); }}>
              {explode ? <Minimize2 /> : <Maximize2 />} {explode ? t('home.hero.assemble') : t('home.hero.explode')}
            </button>
          )}
          {status === 'ready' && narrow && (
            <button type="button" className="btn sm" aria-pressed={interactive} onClick={() => { setAuto(false); setInteractive((v) => !v); }}>
              <Hand /> {interactive ? t('home.hero.done') : t('home.hero.rotate')}
            </button>
          )}
          {status === 'ready' && !reduced && (
            <button type="button" className="btn sm icon" aria-label={t(auto ? 'landing.pause' : 'landing.play')} title={t(auto ? 'landing.pause' : 'landing.play')} onClick={() => setAuto((v) => !v)}>
              {auto ? <Pause /> : <Play />}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

export default function Home() {
  const { t } = useI18n();
  const { status } = useAuth();
  const reduced = useLandingReducedMotion();
  const [menuOpen, setMenuOpen] = useState(false);
  const { scrollYProgress } = useScroll();
  const progress = useSpring(scrollYProgress, { stiffness: 160, damping: 30, mass: 0.3 });
  const signedIn = status === 'signed_in';
  const entry = signedIn ? paths.workbench() : paths.login();
  const entryLabel = t(signedIn ? 'landing.openWorkbench' : 'landing.signIn');

  const goToSection = (id: string) => {
    setMenuOpen(false);
    const section = document.getElementById(id);
    section?.focus({ preventScroll: true });
    section?.scrollIntoView({ behavior: reduced ? 'instant' : 'smooth', block: 'start' });
  };

  const labels = useMemo<HeroLabel[]>(() => {
    const p = DEFAULT_PARAMS;
    const L = layout(p);
    return [
      { id: 'd1', stage: 'design', anchor: [-p.length / 2, p.wallHeight, L.wallZ0], title: t('landing.tag.design'), value: t('landing.tag.designValue'), tone: 'accent' },
      { id: 'g1', stage: 'drawing', anchor: [0, 0, p.baseDepth / 2 + 18], title: t('home.tag.length'), value: `${p.length} mm`, tone: 'measure' },
      { id: 'g2', stage: 'drawing', anchor: [p.length / 2 + 16, p.wallHeight / 2, L.wallZ0], title: t('home.tag.height'), value: `${p.wallHeight} mm`, tone: 'measure' },
      { id: 'g3', stage: 'drawing', anchor: [0, p.wallHeight + 8, L.wallZ1], title: t('home.tag.centers'), value: `${p.centerDist} mm`, tone: 'measure' },
      { id: 'p1', stage: 'process', anchor: [p.pocketLen / 2, p.baseThk, L.pocketCz], title: t('landing.tag.feature'), value: t('landing.tag.featureValue'), tone: 'accent' },
      { id: 'q1', stage: 'quote', anchor: [-p.length / 2, 0, p.baseDepth / 2], title: t('home.tag.material.title'), value: t('home.tag.material.value') },
      { id: 'q2', stage: 'quote', anchor: [0, p.wallHeight, L.wallZ0], title: t('home.tag.machining.title'), value: t('home.tag.machining.value') },
    ];
  }, [t]);

  return (
    <div className="home">
      <header className="home-nav">
        <div className="home-nav-inner">
          <Link to={paths.home()} className="home-brand" aria-label={t('app.name')}><Wordmark size={32} /></Link>
          <nav id="home-navigation" className={`home-nav-links${menuOpen ? ' is-open' : ''}`} aria-label={t('nav.main')}>
            <button type="button" onClick={() => goToSection('flow')}>{t('landing.nav.flow')}</button>
            <button type="button" onClick={() => goToSection('record')}>{t('landing.nav.record')}</button>
          </nav>
          <div className="home-nav-actions">
            <LanguageToggle />
            <ThemeToggle />
            <Link to={entry} className="btn primary home-nav-entry">{entryLabel}<ArrowRight aria-hidden /></Link>
            <button type="button" className="btn ghost icon home-menu-toggle" aria-controls="home-navigation" aria-expanded={menuOpen} aria-label={t(menuOpen ? 'landing.nav.close' : 'landing.nav.open')} onClick={() => setMenuOpen((v) => !v)}>
              {menuOpen ? <X /> : <Menu />}
            </button>
          </div>
        </div>
        {!reduced && <motion.span className="home-nav-progress" style={{ scaleX: progress }} aria-hidden />}
      </header>

      <main id="home-content">
        <section className="home-hero" aria-labelledby="home-title">
          <HeroView
            labels={labels}
            copy={
              <>
                <Reveal immediate delay={0.05}>
                  <span className="home-eyebrow">
                    <Sparkles aria-hidden />
                    <span>{t('landing.eyebrow')}</span>
                  </span>
                </Reveal>
                <Reveal immediate delay={0.15}>
                  <h1 id="home-title">{t('landing.title.first')}<br /><span>{t('landing.title.second')}</span></h1>
                </Reveal>
                <Reveal immediate delay={0.28}>
                  <p>{t('landing.intro')}</p>
                </Reveal>
                <Reveal immediate delay={0.4} className="home-hero-actions">
                  <Link to={entry} className="btn primary">{entryLabel}<ArrowRight aria-hidden /></Link>
                  <button type="button" className="home-text-link" onClick={() => goToSection('flow')}>{t('landing.explore')}<ArrowDown aria-hidden /></button>
                </Reveal>
              </>
            }
          />
        </section>

        <TeamFlowSection />

        <RecordSection entry={entry} entryLabel={entryLabel} />
      </main>

      <footer className="home-foot">
        <div className="home-foot-top"><Wordmark size={28} /><p>{t('landing.footer.line')}</p></div>
        <p className="home-foot-note">{t('landing.footer.data')}</p>
      </footer>
    </div>
  );
}
