// RC10: the client's server clock and the request clock (server: services/run_progress.py). 11-27-ux-first-minutes A
// (AC1, AC3): a main-agent request's usual steps above the clock and the server's estimate under it, in both languages,
// and no percentage or progress bar in the progress and stage surfaces.
import { createElement, type ReactElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
// @ts-expect-error no @types/node in this browser-only project (as drafting/recognition.test.ts)
import { readdirSync, readFileSync } from 'node:fs';
import { getAgentExecution } from '../../api/agentExecutions';
import type { AiConversationDetail, AiOperation, AiRequestTiming, OrchestratorStep } from '../../api/assistant';
import type { RunProgress } from '../../api/progress';
import { clockOffsetMs, noteServerNow, resetServerClock, serverNow } from '../../api/serverClock';
import { DICTS } from '../../i18n/core';
import { I18nProvider } from '../../i18n/I18nProvider';
import { mergeDetail } from '../assistant/model';
import { PartList } from '../assistant/stage/PartList';
import { partRows } from '../assistant/stage/partRows';
import { durationBetween, formatDuration } from '../workflow/model';
import { estimateLine, requestClock, requestTimingOf } from './model';
import { PartHeader } from './PartHeader';
import { RequestClock } from './RequestClock';
import { run, stage, unit } from './test-fixtures';

const SERVER = Date.parse('2026-11-07T10:00:00Z');
const iso = (ms: number) => new Date(ms).toISOString();
const html = (element: ReactElement) => {
  vi.stubGlobal('localStorage', { getItem: () => 'zh' });
  return renderToStaticMarkup(createElement(I18nProvider, null, element)).replace(/<[^>]+>/g, ' ');
};

const timing = (over: Partial<AiRequestTiming> = {}): AiRequestTiming => ({
  accepted_at: iso(SERVER - 130_000),
  terminal_at: null,
  chain: { attempt: 1, first_operation_id: 'root', accepted_at: iso(SERVER - 130_000) },
  activity: { kind: 'model_call', detail: 'orchestrator', since: iso(SERVER - 40_000), source: 'turn' },
  ...over,
});

beforeEach(() => {
  resetServerClock();
  vi.useFakeTimers();
  vi.setSystemTime(SERVER + 10_000); // this client's clock runs 10 s ahead of the server
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  resetServerClock();
});

describe('server clock (RC10-A02)', () => {
  it('corrects a +10 s client skew to within 1 s from the responses it receives', () => {
    noteServerNow(iso(SERVER - 3_000)); // a slow response: answered 3 s before it arrived
    noteServerNow(iso(SERVER - 80)); // a quick one
    expect(Math.abs(serverNow() - SERVER)).toBeLessThan(1000);
    expect(clockOffsetMs()).toBe(-10_080);
    // an open server interval is measured at the server's time, not the client's
    expect(Math.abs(durationBetween(iso(SERVER - 60_000), null)! - 60_000)).toBeLessThan(1000);
    noteServerNow(undefined);
    noteServerNow('not a time');
    expect(clockOffsetMs()).toBe(-10_080);
  });

  it('AC03: a running attempt counts from its own start, even beside an earlier attempt\'s end', () => {
    noteServerNow(iso(SERVER));
    const started = iso(SERVER - 5 * 60_000);
    // the earlier attempt finished before this one started: never a running "0 ms"
    expect(Math.abs(durationBetween(started, iso(SERVER - 20 * 60_000))! - 5 * 60_000)).toBeLessThan(1000);
    expect(durationBetween(started, iso(SERVER - 60_000))).toBe(4 * 60_000); // its own end
  });

  it('AC03: whole seconds are rounded once, never "60 s" or "1 min 60 s"', () => {
    expect([59_999, 60_000, 119_999, 120_000, 1_139_600].map(formatDuration)).toEqual(
      ['1 min 0 s', '1 min 0 s', '2 min 0 s', '2 min 0 s', '19 min 0 s']);
    expect([999, 9_949, 9_950, 59_400].map(formatDuration)).toEqual(['999 ms', '9.9 s', '10 s', '59 s']);
  });

  it('takes a sample from a direct load of the agent-execution page', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ id: 'x', server_now: iso(SERVER) }), { status: 200 })));
    await getAgentExecution('x');
    expect(Math.abs(clockOffsetMs() + 10_000)).toBeLessThan(1000);
  });
});

describe('request clock (RC10-A02..A04, A08)', () => {
  it('shows what the request does and its time from server events, the same after a reload', () => {
    noteServerNow(iso(SERVER));
    const clock = requestClock(timing(), serverNow());
    expect(clock).toMatchObject({ elapsedMs: 130_000, totalMs: null, stopped: false, activity: { kind: 'model_call', forMs: 40_000 } });
    // a reload starts with no client state: the same server fields and the server's time give the same clock
    resetServerClock();
    noteServerNow(iso(SERVER));
    expect(requestClock(timing(), serverNow())).toEqual(clock);
    const text = html(createElement(RequestClock, { timing: timing() }));
    expect(text).toContain('模型调用中 · 项目经理 · 已 40 s');
    expect(text).toContain('请求已用 2 min 10 s');
  });

  it('keeps the cumulative time of a retry chain next to the attempt and stops at the terminal', () => {
    noteServerNow(iso(SERVER));
    const retried = timing({ chain: { attempt: 2, first_operation_id: 'first', accepted_at: iso(SERVER - 600_000) } });
    expect(requestClock(retried, serverNow())).toMatchObject({ elapsedMs: 130_000, totalMs: 600_000, attempt: 2 });
    const ended = { ...retried, terminal_at: iso(SERVER - 30_000) };
    const later = requestClock(ended, serverNow() + 120_000);
    expect(later).toEqual(requestClock(ended, serverNow()));
    expect(later).toMatchObject({ elapsedMs: 100_000, totalMs: 570_000, activity: null, stopped: true });
    expect(html(createElement(RequestClock, { timing: ended }))).toContain('请求用时 1 min 40 s');
  });

  it('finds the clock of the request an operation counts for and never lets a late poll overwrite a cancelled request', () => {
    const root = { id: 'root', timing: timing({ terminal_at: iso(SERVER - 5_000), activity: null }) } as unknown as AiOperation;
    const child = { id: 'child', request_operation_id: 'root', timing: null } as unknown as AiOperation;
    expect(requestTimingOf(child, [root, child])).toBe(root.timing);
    // the person's Retry of a child is a request of its own: the turn its completion woke shows the retry's live clock,
    // the agent's own redraw keeps the person's clock
    const retry = { id: 'retry', timing: timing() } as unknown as AiOperation;
    const woken = { id: 'woken', request_operation_id: 'retry', timing: null } as unknown as AiOperation;
    const redraw = { id: 'redraw', request_operation_id: 'root', timing: null } as unknown as AiOperation;
    expect(requestTimingOf(woken, [root, retry, woken])).toBe(retry.timing);
    expect(requestTimingOf(redraw, [root, retry, redraw])).toBe(root.timing);
    const cancelled = { ...root, status: 'cancelled', generation: 1, updated_at: iso(SERVER - 5_000) } as AiOperation;
    const late = { ...root, status: 'running', generation: 1, updated_at: iso(SERVER - 20_000), timing: timing() } as AiOperation;
    const shown = { conversation: { id: 'c', version: 1 }, messages: [], operations: [cancelled], composer: {} } as unknown as AiConversationDetail;
    const merged = mergeDetail(shown, { ...shown, operations: [late] }, { incremental: true });
    expect(merged.operations[0]).toMatchObject({ status: 'cancelled', timing: { terminal_at: iso(SERVER - 5_000), activity: null } });
  });
});

// ─── 11-27-ux-first-minutes A: the usual steps above the clock (AC1) and no percentage anywhere (AC3) ───────────────

const toolStep = (index: number, tool: string, status: OrchestratorStep['status']): OrchestratorStep => ({
  index, tool, title: tool, args: {}, status, message: '', refs: {}, started_at: iso(SERVER - 100_000),
  finished_at: status === 'running' ? null : iso(SERVER - 90_000),
});
/** A main-agent request's root turn as the send response and the conversation detail return it. */
const turn = (status: AiOperation['status'], steps: OrchestratorStep[] = [], over: Partial<AiOperation> = {}): AiOperation => ({
  id: 'root', conversation_id: 'c', message_id: 'm', kind: 'ask', status,
  request: { text: '设计一个小型支架', operation: 'ask', requested_operation: 'auto', target: null, references: [], constraints: [],
    task_id: null, model_config_id: null, client_request_id: 'crid', runtime: 'orchestrator', trigger: { type: 'request' } },
  task: null, part: null, run: null, question: null,
  result: steps.length ? ({ kind: 'orchestrator', steps, trigger: { type: 'request' }, simulated: true } as unknown as AiOperation['result']) : null,
  error: null, simulated: true, retry_of: null, context_build: null, created_at: iso(SERVER - 130_000), updated_at: iso(SERVER),
  finished_at: null, timing: timing(), request_operation_id: 'root', ...over,
});
/** The assembly child of `root`, its clock its request's. */
const assemblyChild = (): AiOperation => ({
  ...turn('running'), id: 'asm', kind: 'assembly_create', timing: null, parent_operation_id: 'root',
  request: { ...turn('running').request, operation: 'assembly_create', runtime: 'tool_agent', trigger: undefined },
  run: { id: 'run-asm', status: 'running', title: 'assembly' }, created_at: iso(SERVER - 60_000),
});
/** That child's run progress: the assembly step running with every part built. */
const placing = (): RunProgress => ({ ...run('running', [stage('spec', 'succeeded', [], { node_type: 'engineering_spec' }),
  stage('assembly', 'running', [unit('definition:D-01', 'built', { title: 'Base plate', quantity: 1 }),
    unit('definition:D-02', 'built', { title: 'Column', quantity: 2 })], { node_type: 'assembly_from_spec' })]), run_id: 'run-asm' });
const markup = (element: ReactElement, lang: 'zh' | 'en') => {
  vi.stubGlobal('localStorage', { getItem: () => lang });
  return renderToStaticMarkup(createElement(I18nProvider, null, element));
};
const plain = (m: string) => m.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
const chips = (m: string) => [...m.matchAll(/data-step="(\w+)" data-state="(\w+)"/g)].map(([, id, state]) => `${id}:${state}`);
const clockOf = (op: AiOperation, operations: AiOperation[], progress: RunProgress | null = null) =>
  createElement(RequestClock, { timing: requestTimingOf(op, operations), op, operations, progress });

describe('request skeleton above the clock (11-27-ux-first-minutes AC1)', () => {
  it('shows the usual steps from the send response, all planned and labelled as usual, above the clock line (zh, en)', () => {
    noteServerNow(iso(SERVER));
    // the send response: the root queued 2 s ago, nothing of it ran yet
    const sentAt = iso(SERVER - 2_000);
    const sent = turn('pending', [], { timing: timing({ accepted_at: sentAt, chain: { attempt: 1, first_operation_id: 'root', accepted_at: sentAt },
      activity: { kind: 'queued', detail: null, since: sentAt, source: 'queue' } }) });
    const d = formatDuration(2_000);
    const zh = markup(clockOf(sent, [sent]), 'zh');
    expect(chips(zh)).toEqual(['understand:planned', 'design:planned', 'parts:planned', 'assemble:planned', 'deliver:planned']);
    expect(zh.indexOf('req-skeleton')).toBeLessThan(zh.indexOf('"req-clock"'));
    expect(plain(zh)).toBe(`通常步骤 理解需求 · 已规划 设计 · 已规划 建零件 · 已规划 装配与检查 · 已规划 交付 · 已规划 排队等待 · 已 ${d} 请求已用 ${d}`
      + ' 暂无估计（同类请求不足 5 个）'); // this deployment has no 5 finished requests of the kind yet (AC3)
    expect(plain(markup(clockOf(sent, [sent]), 'en'))).toBe('Usual steps Understand · planned Design · planned Build parts · planned '
      + `Assemble and check · planned Deliver · planned Queued · ${d} request time ${d} No estimate yet (fewer than 5 similar requests finished)`);
  });

  it("marks a step current only from a server event, on the turn's card and on its child's, and shows none for other requests", () => {
    noteServerNow(iso(SERVER));
    const scoping = turn('running', [toolStep(0, 'declare_scope', 'running')]);
    const m = markup(clockOf(scoping, [scoping]), 'en');
    expect(chips(m)).toEqual(['understand:current', 'design:planned', 'parts:planned', 'assemble:planned', 'deliver:planned']);
    expect(m).toContain('data-state="current" aria-current="step"');
    // the assembly child's card shows its request's steps, refined by the run progress that card polls
    const root = turn('succeeded', [toolStep(0, 'declare_scope', 'ok'), toolStep(1, 'create_assembly', 'ok')]);
    const asm = assemblyChild();
    expect(chips(markup(clockOf(asm, [root, asm], placing()), 'zh'))).toEqual(
      ['understand:done', 'design:skipped', 'parts:done', 'assemble:current', 'deliver:planned']);
    expect(chips(markup(clockOf(asm, [root, asm]), 'zh'))).toEqual(
      ['understand:done', 'design:skipped', 'parts:current', 'assemble:planned', 'deliver:planned']);
    // not a main-agent request, or no operation given: the clock alone
    const direct = { ...asm, timing: timing(), request_operation_id: 'asm' };
    expect(markup(clockOf(direct, [direct]), 'en')).not.toContain('req-skeleton');
    expect(markup(createElement(RequestClock, { timing: timing() }), 'en')).not.toContain('req-skeleton');
  });

  it("lists the adopted design's parts as planned under the chips until the assembly step starts (AC8, zh, en)", () => {
    noteServerNow(iso(SERVER));
    const definitions = [{ key: 'D-00', name: '支架总成', kind: 'assembly', count: 1 }, { key: 'D-01', name: '底板', kind: 'part', count: 1 },
      { key: 'D-02', name: '立柱', kind: 'part', count: 2 }];
    const plan = (over: Record<string, unknown> = {}) => ({ ref: { plan_id: 'p', version_id: 'v', version: 1, sha256: 'x' }, title: '支架',
      summary: '', status: 'adopted', structure: { root: 'D-00', definitions: 3, part_definitions: 2, assembly_definitions: 1, instances: 3 },
      decisions: [], questions: [], definitions, last_response: null, ...over });
    const designed = (p: Record<string, unknown> = plan(), status: AiOperation['status'] = 'running', over: Partial<AiOperation> = {}) => {
      const r = turn(status, [toolStep(0, 'declare_scope', 'ok'), toolStep(1, 'plan_design', 'ok')], over);
      return { ...r, result: { ...r.result, design_plan: p } } as unknown as AiOperation;
    };
    const rows = (m: string) => [...m.matchAll(/data-part-key="([^"]+)" data-state="(\w+)"/g)].map(([, k, s]) => `${k}:${s}`);
    // adopted, no assembly step yet: "零件 0/2 · 已规划" under the chips, above the clock, the assembly root not a row
    const root = designed();
    const zh = markup(clockOf(root, [root]), 'zh');
    expect(chips(zh)).toEqual(['understand:done', 'design:done', 'parts:planned', 'assemble:planned', 'deliver:planned']);
    expect(zh.indexOf('req-skeleton-steps')).toBeLessThan(zh.indexOf('req-skeleton-plan'));
    expect(zh.indexOf('req-skeleton-plan')).toBeLessThan(zh.indexOf('"req-clock"'));
    expect(plain(zh)).toContain('零件 0/2 · 已规划 底板 ×1 已规划 立柱 ×2 已规划');
    expect(rows(zh)).toEqual(['D-01:planned', 'D-02:planned']);
    expect(plain(markup(clockOf(root, [root]), 'en'))).toContain('Parts 0/2 · Planned');
    // the request ended before an assembly step (it failed while designing on): still planned, never modelling
    const failed = designed(plan(), 'failed', { timing: timing({ terminal_at: iso(SERVER - 5_000), activity: null }) });
    expect(rows(markup(clockOf(failed, [failed]), 'en'))).toEqual(['D-01:planned', 'D-02:planned']);
    // from the assembly child on, its card lists the parts: neither card shows the planned list
    const asm = assemblyChild();
    expect(markup(clockOf(asm, [root, asm], placing()), 'zh')).not.toContain('req-skeleton-plan');
    expect(markup(clockOf(root, [root, asm]), 'zh')).not.toContain('req-skeleton-plan');
    // none while the design awaits the person's choice, for a single-part design, or for an older summary without them
    const single = plan({ definitions: [{ key: 'D-01', name: '底板', kind: 'part', count: 1 }], structure: { ...plan().structure, root: 'D-01' } });
    for (const p of [plan({ status: 'awaiting_choice' }), single, plan({ definitions: undefined })]) {
      expect(markup(clockOf(designed(p), [designed(p)]), 'zh')).not.toContain('req-skeleton-plan');
    }
  });

  it('renders no percentage and no progress bar: the clock, the steps in every state, the part header and list (zh, en)', () => {
    noteServerNow(iso(SERVER));
    const root = turn('succeeded', [toolStep(0, 'declare_scope', 'ok'), toolStep(1, 'create_assembly', 'ok')]);
    const asm = assemblyChild();
    const retried = turn('running', [], { timing: timing({ chain: { attempt: 2, first_operation_id: 'first', accepted_at: iso(SERVER - 600_000) } }) });
    const stopped = turn('cancelled', [toolStep(0, 'declare_scope', 'ok'), toolStep(1, 'plan_design', 'running')],
      { timing: timing({ terminal_at: iso(SERVER - 5_000), activity: null }) });
    const progress: RunProgress = { ...run('running', [stage('assembly', 'running', [
      unit('definition:D-01', 'built', { title: 'Base plate', quantity: 1 }),
      unit('definition:D-02', 'failed', { title: 'Column', quantity: 2, error: { code: 'cad_timeout', message: 'timed out' } }),
      unit('definition:D-03', 'pending', { title: 'Cap', quantity: 1, budget: { cap_s: 600, extended_s: 0, used_s: 0, remaining_s: 600,
        window_s: null, bound: null, running_since: iso(SERVER - 40_000), extensions: [] } })], { node_type: 'assembly_from_spec' })]), run_id: 'run-asm' };
    const estimated = (low_s: number, high_s: number, accepted = SERVER - 130_000) => turn('running', [], { timing: timing({
      accepted_at: iso(accepted), estimate: { low_s, high_s, n: 7, basis: { policy: 'turbo' } } }) });
    const [minutes, over, seconds] = [estimated(185, 330), estimated(60, 125), estimated(20, 100, SERVER - 30_000)];
    const surfaces = [clockOf(retried, [retried]), clockOf(asm, [root, asm], placing()), clockOf(stopped, [stopped]),
      clockOf(minutes, [minutes]), clockOf(over, [over]), clockOf(seconds, [seconds]),
      createElement(PartHeader, { planned: null, progress, running: true }),
      createElement(PartList, { rows: partRows([{ key: 'D-04', name: 'Pin', kind: 'part', count: 4 }], progress, SERVER).rows })];
    for (const lang of ['zh', 'en'] as const) {
      const all = surfaces.map((s) => markup(s, lang)).join('\n');
      expect(all).toContain(lang === 'zh' ? '已停止' : 'stopped');
      expect([...all.matchAll(/data-estimate="(\w+)"/g)].map(([, k]) => k)).toEqual(['none', 'none', 'range', 'over', 'range']);
      expect(plain(all)).not.toContain('%');
      expect(all).not.toMatch(/role="progressbar"|<progress/);
    }
  });

  it('keeps the strings of these surfaces free of percentages', () => {
    for (const lang of ['en', 'zh'] as const) {
      expect(Object.entries(DICTS[lang]).filter(([key, text]) => /^(fm\.|ms\.parts\.|as\.clock\.)/.test(key) && String(text).includes('%'))).toEqual([]);
    }
  });

  it('keeps progress bars and percentages out of the progress and stage sources, the drawing zoom label allow-listed by name', () => {
    const allowed = [{ file: 'ProgressDrawingResults.tsx', name: 'zoom' }];
    const found: string[] = [];
    const scanned: string[] = [];
    let allowedHits = 0;
    for (const dir of ['./', '../assistant/stage/']) {
      for (const file of readdirSync(new URL(dir, import.meta.url)) as string[]) {
        if (!/\.tsx?$/.test(file) || /\.test\.tsx?$/.test(file)) continue;
        scanned.push(file);
        (readFileSync(new URL(dir + file, import.meta.url), 'utf8') as string).split('\n').forEach((line, i) => {
          if (/role=["']progressbar|<progress\b/.test(line)) found.push(`${file}:${i + 1} progress bar`);
          if (!line.includes('%')) return;
          if (allowed.some((a) => a.file === file && line.includes(a.name))) allowedHits += 1;
          else found.push(`${file}:${i + 1} %`);
        });
      }
    }
    expect(scanned).toEqual(expect.arrayContaining(['RequestClock.tsx', 'requestSkeleton.ts', 'PartHeader.tsx', 'ProgressDrawingResults.tsx',
      'PartList.tsx', 'partRows.ts', 'ModelStage.tsx']));
    expect(allowedHits).toBeGreaterThan(0); // the allow-list still names a line that exists (the zoom label)
    expect(found).toEqual([]);
  });
});

// ─── 11-27-ux-first-minutes A: the server's estimate under the clock (AC3) ──────────────────────────────────────────

const estimate = (low_s: number, high_s: number, n = 12): AiRequestTiming['estimate'] =>
  ({ low_s, high_s, n, basis: { policy: 'turbo', input: 'text', structure: 'assembly', components: '2-4' } });
/** The estimate line's kind and text on a card. */
const estimateText = (m: string) => {
  const found = m.match(/<span class="req-estimate is-(\w+)" data-estimate="\w+">([^<]*)<\/span>/);
  return found ? `${found[1]}: ${found[2]}` : null;
};

describe('request estimate under the clock (11-27-ux-first-minutes AC3)', () => {
  it('reads the range in minutes, in seconds while the upper bound is under 2 min, and never moves the clock', () => {
    noteServerNow(iso(SERVER));
    const now = serverNow(); // timing() was accepted 130 s ago
    expect(estimateLine(timing({ estimate: estimate(185, 330) }), now)).toEqual({ kind: 'range', unit: 'min', low: 3, high: 6, n: 12 });
    expect(estimateLine(timing({ estimate: estimate(20, 150) }), now)).toEqual({ kind: 'range', unit: 'min', low: 1, high: 3, n: 12 });
    const early = { accepted_at: iso(SERVER - 20_000) };
    expect(estimateLine(timing({ ...early, estimate: estimate(120, 140) }), now)).toEqual({ kind: 'range', unit: 'min', low: 2, high: 2, n: 12 });
    expect(estimateLine(timing({ ...early, estimate: estimate(40, 115, 5) }), now)).toEqual({ kind: 'range', unit: 's', low: 40, high: 115, n: 5 });
    expect(estimateLine(timing({ ...early, estimate: estimate(40, 120, 5) }), now)).toMatchObject({ unit: 'min', low: 1, high: 2 });
    // past the upper bound only once elapsed is beyond it; the clock is the same with or without an estimate
    expect(estimateLine(timing({ estimate: estimate(60, 170) }), now)).toMatchObject({ kind: 'range', high: 3 });
    expect(estimateLine(timing({ estimate: estimate(60, 125) }), now)).toEqual({ kind: 'over' });
    expect(requestClock(timing({ estimate: estimate(60, 125) }), now)).toEqual(requestClock(timing(), now));
    // in minutes the bound is the one shown when it comes first: "2 min" for 140 s or 149 s is over at 2 min 10 s,
    // not 20-30 s later; a bound rounded up (150 s shows "3 min") is still over just past high_s
    expect(estimateLine(timing({ estimate: estimate(120, 140) }), now)).toEqual({ kind: 'over' });
    expect(estimateLine(timing({ estimate: estimate(60, 149) }), now)).toEqual({ kind: 'over' });
    expect(estimateLine(timing({ accepted_at: iso(SERVER - 119_000), estimate: estimate(60, 149) }), now)).toMatchObject({ kind: 'range', low: 1, high: 2 });
    expect(estimateLine(timing({ accepted_at: iso(SERVER - 149_500), estimate: estimate(60, 150) }), now)).toMatchObject({ kind: 'range', high: 3 });
    expect(estimateLine(timing({ accepted_at: iso(SERVER - 150_500), estimate: estimate(60, 150) }), now)).toEqual({ kind: 'over' });
    // none while it works without one; no line while it waits for the person or once it ended
    expect(estimateLine(timing(), now)).toEqual({ kind: 'none' });
    expect(estimateLine(timing({ activity: null }), now)).toBeNull();
    expect(estimateLine(timing({ terminal_at: iso(SERVER - 1_000), activity: null, estimate: estimate(60, 600) }), now)).toBeNull();
  });

  it('labels the range as an estimate with the count it rests on, says when it takes longer and why there is none (zh, en)', () => {
    noteServerNow(iso(SERVER));
    const card = (over: Partial<AiRequestTiming>) => {
      const op = turn('running', [], { timing: timing(over) });
      return clockOf(op, [op]);
    };
    const cases: [Partial<AiRequestTiming>, string, string][] = [
      [{ estimate: estimate(185, 330) }, 'range: 预计 3–6 分钟 · 依据 12 个同类请求', 'range: Estimated 3–6 min · based on 12 similar requests'],
      [{ accepted_at: iso(SERVER - 30_000), estimate: estimate(120, 140, 6) }, 'range: 预计 2 分钟 · 依据 6 个同类请求', 'range: Estimated 2 min · based on 6 similar requests'],
      [{ accepted_at: iso(SERVER - 30_000), estimate: estimate(40, 115, 5) }, 'range: 预计 40–115 秒 · 依据 5 个同类请求',
        'range: Estimated 40–115 s · based on 5 similar requests'],
      [{ estimate: estimate(60, 125) }, 'over: 比预估久 · 正在：模型调用中 · 项目经理',
        'over: Taking longer than estimated · now: Model request · Project manager'],
      [{ estimate: estimate(60, 125), activity: null }, 'over: 比预估久', 'over: Taking longer than estimated'],
      [{}, 'none: 暂无估计（同类请求不足 5 个）', 'none: No estimate yet (fewer than 5 similar requests finished)'],
    ];
    for (const [over, zh, en] of cases) {
      expect(estimateText(markup(card(over), 'zh'))).toBe(zh);
      expect(estimateText(markup(card(over), 'en'))).toBe(en);
    }
    // under the clock line, after it
    const m = markup(card({ estimate: estimate(185, 330) }), 'en');
    expect(m.indexOf('"req-clock"')).toBeLessThan(m.indexOf('req-estimate'));
    // "no estimate" only where the request is known to be a main agent's; an estimate the server sent always shows
    const asm = { ...assemblyChild(), timing: timing(), request_operation_id: 'asm' };
    expect(markup(clockOf(asm, [asm]), 'en')).not.toContain('req-estimate');
    expect(markup(createElement(RequestClock, { timing: timing() }), 'en')).not.toContain('req-estimate');
    expect(estimateText(markup(createElement(RequestClock, { timing: timing({ estimate: estimate(185, 330) }) }), 'en')))
      .toBe('range: Estimated 3–6 min · based on 12 similar requests');
    // none once the request ended or while it waits for the person
    expect(markup(card({ terminal_at: iso(SERVER - 1_000), activity: null }), 'zh')).not.toContain('req-estimate');
    expect(markup(card({ activity: null }), 'zh')).not.toContain('req-estimate');
  });
});
