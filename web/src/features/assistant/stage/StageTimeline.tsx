// The stage timeline: one row per lane, one chip per event in loop order (column = order), and the replay controls
// (step back, play / pause, step forward, scrub, follow live). Replay walks the same ordered events the live view
// appended; it never refetches the record.

import { CheckCircle2, ChevronLeft, ChevronRight, Pause, Play, Radio, XCircle } from 'lucide-react';
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { useI18n, type TFunction } from '../../../i18n/I18nProvider';
import { failureLabel, toolLabel } from '../../engines/labels';
import type { Lane, StageEvent } from './events';

const STEP_MS = 1200;
const SHORT: Record<string, string> = { cadquery: 'CQ', build123d: 'B123d', ocp: 'OCP', simplecadapi: 'SCA' };

export interface Replay {
  index: number;
  follow: boolean;
  playing: boolean;
  select: (i: number) => void;
  toggle: () => void;
  followLive: () => void;
}

/** Live: the newest event unless the person picked one. A pick is held by the event's key, so live events added before
 * or after it never move it (AC35: only "follow live" resumes); slider, step and chip all pick through `select`. Play
 * advances one event every STEP_MS and stops at the end. */
export function useReplay(keys: readonly string[]): Replay {
  const [picked, setPicked] = useState<string | null>(null);
  const [playing, setPlaying] = useState(false);
  const last = Math.max(0, keys.length - 1);
  const at = useRef({ index: 0, keys });
  const found = picked === null ? -1 : keys.indexOf(picked);
  const index = picked === null ? last : found >= 0 ? found : Math.min(at.current.index, last); // a vanished key: stay put
  at.current = { index, keys };
  const pick = useCallback((i: number) => setPicked(at.current.keys[Math.max(0, Math.min(i, at.current.keys.length - 1))] ?? null), []);
  useEffect(() => {
    if (!playing) return;
    const id = setInterval(() => {
      if (at.current.index >= last) setPlaying(false);
      else pick(at.current.index + 1);
    }, STEP_MS);
    return () => clearInterval(id);
  }, [playing, last, pick]);
  const select = useCallback((i: number) => { setPlaying(false); pick(i); }, [pick]);
  const toggle = useCallback(() => {
    if (!playing) pick(at.current.index >= last ? 0 : at.current.index);
    setPlaying((p) => !p);
  }, [playing, last, pick]);
  const followLive = useCallback(() => { setPlaying(false); setPicked(null); }, []);
  return { index, follow: picked === null, playing, select, toggle, followLive };
}

export function eventText(t: TFunction, e: StageEvent): string {
  switch (e.kind) {
    case 'plan': return t('ms.ev.plan', { round: e.round });
    case 'operation': return t('ms.ev.operation', { n: e.n, purpose: t(`ct.purpose.${e.purpose as 'create'}`) });
    case 'member': return t('ms.ev.member', { race: e.race, tool: toolLabel(t, e.tool),
      result: e.status === 'ok' ? t('ms.ev.built') : failureLabel(t, e.category ?? e.status) });
    case 'review': return e.winner
      ? t('ms.ev.review', { race: e.race, tool: e.tool ? toolLabel(t, e.tool) : e.winner, candidates: e.candidates, groups: e.groups })
      : t('ms.ev.reviewNone', { race: e.race, candidates: e.candidates });
    case 'heal': return t('ms.ev.heal', { step: e.step, name: t(`ct.heal.step.${e.step}`),
      result: t(e.accepted ? 'ct.op.accepted' : 'ct.heal.rejected') }) + (e.op ? ` · ${t('ct.atOp', { op: e.op })}` : '');
    case 'diagnosis': return t('ms.ev.diagnosis', { n: e.n, count: e.findings.length });
    case 'saved': { // RC08-A02: "meets the generated requirements" always says the scope of its check
      const status = t(`ct.status.${e.status}`) + (e.status === 'fully_conformant' ? t(`ct.scope.${e.scope}`) : '');
      return e.revision ? t('ms.ev.savedRev', { status, rev: e.revision }) : t('ms.ev.saved', { status });
    }
    case 'part': return t(e.reused ? 'ms.ev.partReused' : 'ms.ev.part', { title: e.title });
    case 'assembly': return t('ms.ev.assembly', { label: e.label });
  }
}

function chipText(e: StageEvent, i: number): ReactNode {
  switch (e.kind) {
    case 'plan': return `R${e.round}`;
    case 'operation': return `#${e.n}`;
    case 'member': return SHORT[e.tool] ?? e.tool;
    case 'review': return e.tool ? SHORT[e.tool] ?? e.tool : '—';
    case 'heal': return e.step;
    case 'diagnosis': return `D${e.n}·${e.findings.length}`;
    case 'saved': return e.status === 'fully_conformant' ? <CheckCircle2 aria-hidden /> : <XCircle aria-hidden />;
    case 'part': return `P${i + 1}`;
    case 'assembly': return 'ASM';
  }
}

export function StageTimeline({ events, lanes, replay, running, children }: {
  events: readonly StageEvent[];
  lanes: readonly Lane[];
  replay: Replay;
  running: boolean;
  children?: ReactNode;
}) {
  const { t } = useI18n();
  const strip = useRef<HTMLDivElement>(null);
  const n = events.length;
  useEffect(() => {
    strip.current?.querySelector<HTMLElement>('.ms-ev.on')?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }, [replay.index, n]);
  return (
    <section className="ms-tl" aria-label={t('ms.tl.label')}>
      <div className="ms-tl-controls">
        <button type="button" className="btn sm ghost icon ms-prev" disabled={!n || replay.index <= 0} onClick={() => replay.select(replay.index - 1)}
          aria-label={t('ms.tl.prev')} title={t('ms.tl.prev')}><ChevronLeft /></button>
        <button type="button" className="btn sm icon ms-play" disabled={n < 2} onClick={replay.toggle}
          aria-label={t(replay.playing ? 'ms.tl.pause' : 'ms.tl.play')} title={t(replay.playing ? 'ms.tl.pause' : 'ms.tl.play')}>
          {replay.playing ? <Pause /> : <Play />}
        </button>
        <button type="button" className="btn sm ghost icon ms-next" disabled={!n || replay.index >= n - 1} onClick={() => replay.select(replay.index + 1)}
          aria-label={t('ms.tl.next')} title={t('ms.tl.next')}><ChevronRight /></button>
        <input type="range" className="ms-scrub" min={0} max={Math.max(0, n - 1)} step={1} value={replay.index} disabled={n < 2}
          onChange={(e) => replay.select(Number(e.target.value))} aria-label={t('ms.tl.scrub')}
          aria-valuetext={n ? `${replay.index + 1} / ${n}${events[replay.index] ? ` · ${eventText(t, events[replay.index])}` : ''}` : undefined} />
        <span className="mono faint small ms-pos">{n ? t('ms.tl.pos', { i: replay.index + 1, n }) : '–'}</span>
        {running && !replay.follow && (
          <button type="button" className="btn sm ghost" onClick={replay.followLive}><Radio aria-hidden /> {t('ms.tl.live')}</button>
        )}
      </div>
      {n === 0 ? <p className="faint small ms-tl-empty">{t(running ? 'ms.tl.waiting' : 'ms.tl.none')}</p> : (
        <div className="ms-lanes" ref={strip} style={{ gridTemplateColumns: `var(--ms-lane-w) repeat(${n}, max-content)` }}>
          {lanes.map((lane, r) => (
            <span key={lane} className="ms-lane-label small faint" style={{ gridRow: r + 1, gridColumn: 1 }}>{t(`ms.lane.${lane}`)}</span>
          ))}
          {events.map((e, i) => {
            const text = eventText(t, e);
            return (
              <button key={e.key} type="button" className={`ms-ev ${e.tone} ${i === replay.index ? 'on' : ''} ${e.kind === 'part' && e.reused ? 'reused' : ''}`}
                style={{ gridRow: Math.max(0, lanes.indexOf(e.lane)) + 1, gridColumn: i + 2 }}
                aria-pressed={i === replay.index} aria-label={text} title={text} onClick={() => replay.select(i)}>
                {chipText(e, i)}
              </button>
            );
          })}
        </div>
      )}
      {children}
    </section>
  );
}
