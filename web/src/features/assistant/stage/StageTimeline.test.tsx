// @vitest-environment jsdom
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { createElement as h } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AiConversationDetail, AiOperation } from '../../../api/assistant';
import type { ModelingRecord } from '../../../api/cadTools';
import { ApiError } from '../../../api/client';
import { getEnginePreview } from '../../../api/modelStage';
import type { ProgressUnit, RunProgress } from '../../../api/progress';
import { I18nProvider } from '../../../i18n/I18nProvider';
import type { StageEvent } from './events';
import ModelStage from './ModelStage';
import { StageTimeline, useReplay } from './StageTimeline';
import { useModelStage } from './useModelStage';
import { useStagePreview } from './useStagePreview';

// three.js needs WebGL: the viewer is a box that says what it would show
vi.mock('../../part/model/Viewport', () => ({ Viewport: ({ mesh, empty }: { mesh: unknown; empty?: string }) => h('div', { 'data-testid': 'viewport' }, mesh ? 'mesh' : empty) }));
vi.mock('../../../api/modelStage', async (orig) => ({ ...(await orig<typeof import('../../../api/modelStage')>()), getEnginePreview: vi.fn() }));
const caps = vi.hoisted(() => ({ status: 'ready', data: { features: { model_stage: true } } }));
vi.mock('../../../api/capabilities', async (orig) => ({ ...(await orig<typeof import('../../../api/capabilities')>()), useCapabilities: () => caps }));
// an assembly request's run progress, and a part revision that never loads (the stage only names which one it shows)
const runProgress = vi.hoisted(() => ({ current: null as RunProgress | null }));
vi.mock('../../progress/useRunProgress', () => ({
  useRunProgress: () => ({ progress: runProgress.current, error: null, reload: vi.fn(), expanded: false, setExpanded: vi.fn() }),
}));
// the parameter panel beside an assembly (11-27-ux-first-minutes E) reads the session's drafts and sends through its store
vi.mock('../AssistantProvider', async () => {
  const { createDesignChoiceDrafts } = await import('../designChoices');
  const session = { designDrafts: createDesignChoiceDrafts(null, 'user'), store: { send: vi.fn(), refresh: vi.fn() } };
  return { useAssistantSession: () => session };
});
const shownRevision = vi.hoisted(() => ({ ids: [] as string[] }));
vi.mock('../../../api/endpoints', async (orig) => ({ ...(await orig<typeof import('../../../api/endpoints')>()),
  getRevision: (id: string) => { shownRevision.ids.push(id); return new Promise(() => {}); } }));

const events: StageEvent[] = [
  { key: 'plan:1', lane: 'plan', kind: 'plan', round: 1, tone: 'pending', preview: null },
  { key: 'member:a', lane: 'race', kind: 'member', race: 1, tool: 'ocp', status: 'ok', category: null, tone: 'ok', preview: null },
  { key: 'review:1', lane: 'review', kind: 'review', race: 1, winner: 'G0', tool: 'ocp', groups: 1, candidates: 1, tone: 'ok', preview: null },
  { key: 'saved', lane: 'saved', kind: 'saved', status: 'fully_conformant', revision: null, scope: 'full', tone: 'ok', preview: null },
];

function Harness({ count, list = events.slice(0, count), running }: { count?: number; list?: StageEvent[]; running: boolean }) {
  const replay = useReplay(list.map((e) => e.key));
  return h(StageTimeline, { events: list, lanes: ['plan', 'race', 'review', 'heal', 'diagnosis', 'saved'], replay, running });
}

const pressed = () => screen.getAllByRole('button', { pressed: true }).map((b) => b.getAttribute('aria-label'));
const chips = () => screen.getAllByRole('button').filter((b) => b.classList.contains('ms-ev'));
const on = () => chips().findIndex((b) => b.getAttribute('aria-pressed') === 'true');

describe('StageTimeline', () => {
  beforeEach(() => { vi.useFakeTimers(); localStorage.setItem('partroute.lang', 'en'); });
  afterEach(() => vi.useRealTimers());

  it('follows the newest event live, keeps a picked one, and replays the run in order', () => {
    const view = render(h(I18nProvider, null, h(Harness, { count: 3, running: true })));
    expect(pressed()).toEqual([expect.stringContaining('Race 1 review')]);
    fireEvent.click(screen.getByRole('button', { name: /Round 1/ }));
    view.rerender(h(I18nProvider, null, h(Harness, { count: 4, running: true })));
    expect(pressed()).toEqual([expect.stringContaining('Round 1')]); // a picked event stays while new ones arrive
    fireEvent.click(screen.getByRole('button', { name: 'Follow live' }));
    expect(pressed()).toEqual([expect.stringContaining('Result')]);

    view.rerender(h(I18nProvider, null, h(Harness, { count: 4, running: false })));
    fireEvent.click(screen.getByRole('button', { name: 'Replay' })); // at the end: starts again from the first event
    const seen = [pressed()[0]];
    for (let i = 0; i < 4; i++) {
      act(() => { vi.advanceTimersByTime(1200); });
      seen.push(pressed()[0]);
    }
    expect(seen.map((s) => s?.split(':')[0])).toEqual(['Round 1', 'Race 1 · OCP 7.9', 'Race 1 review', 'Result', 'Result']);
    expect(screen.getByRole('button', { name: 'Replay' })).toBeTruthy(); // stopped at the end
    fireEvent.click(screen.getByRole('button', { name: 'Previous step' }));
    expect(pressed()).toEqual([expect.stringContaining('Race 1 review')]);
  });

  it('holds a picked event by identity while live events land before it; chip, slider and steps pick the same (AC35)', () => {
    const [plan, a, review] = events;
    const b: StageEvent = { ...a, key: 'member:b', tool: 'cadquery' } as StageEvent;
    const part = (rev: string, reused: boolean | null): StageEvent => ({ key: `part:${rev}`, lane: 'saved', kind: 'part', partId: `p-${rev}`,
      revisionId: rev, title: `Part ${rev}`, reused, tone: 'ok', preview: null });
    const at = (list: StageEvent[]) => h(I18nProvider, null, h(Harness, { list, running: true }));
    const slider = () => screen.getByRole('slider') as HTMLInputElement;
    const step = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement;
    const view = render(at([plan, a, review]));
    fireEvent.click(chips()[2]); // the review, picked by the person
    view.rerender(at([plan, a, b, review, part('r9', true)])); // a member lands BEFORE it, a reused part after it
    expect([on(), slider().value, screen.getByText('4 / 5').textContent]).toEqual([3, '3', '4 / 5']);
    fireEvent.click(step('Previous step'));
    expect([on(), slider().value]).toEqual([2, '2']); // the step and the slider name the same event
    fireEvent.change(slider(), { target: { value: '0' } });
    expect([on(), step('Previous step').disabled, step('Next step').disabled]).toEqual([0, true, false]);
    fireEvent.click(step('Next step'));
    expect([on(), slider().value]).toEqual([1, '1']);
    fireEvent.change(slider(), { target: { value: '4' } });
    expect([on(), step('Next step').disabled]).toEqual([4, true]);
    expect(chips()[4].getAttribute('aria-label')).toMatch(/^Part reused: Part r9/);
    expect(chips()[4].classList.contains('reused') && !chips()[3].classList.contains('reused')).toBe(true);
    view.rerender(at([plan, a, b, review, part('r9', true), part('r10', false)])); // the newest saved part arrives live
    expect([on(), step('Next step').disabled]).toEqual([4, false]); // the last pick is still held: no jump to live
    fireEvent.click(step('Follow live'));
    expect([on(), screen.queryByRole('button', { name: 'Follow live' })]).toEqual([5, null]);
    view.rerender(at([plan, a, b, review, part('r9', true), part('r10', false), part('r11', null)]));
    expect(on()).toBe(6); // following live again
  });
});

/** A finished model request: one race of two members, the review, the saved result (revision R3). */
const record = {
  v: 3, status: 'fully_conformant', stage: 'complete', error: null, facts: {}, policy: {}, ledger: { limits: {}, used: {} }, tools_used: [],
  policy_changes: [], best: null, heals: [], diagnoses: [], operations: [], acceptance: { final_step_sha256: 's0' },
  attempts: [{ id: 'a1', tool: 'ocp', status: 'ok', error: null }, { id: 'a2', tool: 'cadquery', status: 'ok', error: null }],
  candidates: [{ g: 'G0', attempt: 'a1', tool: 'ocp', executor: 'worker', step_sha256: 's0' }],
  races: [{ n: 1, round: 1, attempts: ['a1', 'a2'], candidates: ['G0'], groups: [['G0']], winner: 'G0' }],
} as unknown as ModelingRecord;
const stageOp = (id: string, label: string) => ({
  id, kind: 'model_create', status: 'succeeded', created_at: '2026-11-07T00:00:00Z', part: null, request: { cad_tools: { v: 2 } },
  result: { kind: 'model', items: [], engine: record, cad_result: { object_type: 'part_model', object_id: 'p1', version_id: `v-${id}`, version_label: label } },
}) as unknown as AiOperation;

describe('ModelStage', () => {
  beforeEach(() => localStorage.setItem('partroute.lang', 'en'));
  const stage = (op: AiOperation) => h(I18nProvider, null, h(ModelStage, { op, chatOpen: false, onToggleChat: vi.fn(), onClose: vi.fn(), auto: true, onAuto: vi.fn() }));

  it('names the revision its request saved and starts another request on its own live frame', () => {
    const view = render(stage(stageOp('A', 'R3')));
    expect(pressed()).toEqual([expect.stringMatching(/^Result: .* · saved as R3$/)]);
    fireEvent.click(screen.getByRole('button', { name: /^Round 1/ })); // replay op A back to its first frame
    expect(pressed()).toEqual([expect.stringMatching(/^Round 1/)]);
    view.rerender(stage(stageOp('B', 'R4'))); // another request auto-opens on the same stage
    expect(pressed()).toEqual([expect.stringMatching(/^Result: .* · saved as R4$/)]);
  });

  it('says the scope of the check with "meets the generated requirements", ok only for a full check (RC08-A02)', () => {
    const checked = (result: string, scope?: string) => ({ ...stageOp('C', 'R5'),
      result_state: { stages: [{ stage: 'checked', result, ...(scope ? { scope: { scope, reasons: [] } } : {}) }] } }) as unknown as AiOperation;
    const saved = () => screen.getByRole('button', { pressed: true });
    const view = render(stage(checked('passed_limited', 'limited')));
    expect(saved().getAttribute('aria-label')).toBe('Result: Meets the generated requirements (limited check) · saved as R5');
    expect(saved().classList.contains('warn')).toBe(true);
    view.rerender(stage(checked('passed')));
    expect(saved().getAttribute('aria-label')).toBe('Result: Meets the generated requirements (full check) · saved as R5');
    expect(saved().classList.contains('ok')).toBe(true);
  });
});

describe('ModelStage: an assembly request (B1, AC7)', () => {
  beforeEach(() => localStorage.setItem('partroute.lang', 'en'));
  afterEach(() => { runProgress.current = null; shownRevision.ids = []; });
  const rev = (id: string) => ({ id, part_id: `p-${id}`, label: 'R1', status: 'ready', size: null, operations: [] });
  const def = (key: string, title: string, status: string, extra: Partial<ProgressUnit> = {}): ProgressUnit => ({
    key: `definition:${key}`, kind: 'definition', title, quantity: 1, status, attempts: null, revision: null, calls: null, decisions: [], error: null,
    ...extra });
  const asmOp = { id: 'asm', kind: 'assembly_create', status: 'running', created_at: '2026-11-28T10:00:00Z', updated_at: '2026-11-28T10:00:00Z',
    part: null, request: {}, run: { id: 'run-1', status: 'running', title: 'Bracket' }, result: null } as unknown as AiOperation;
  const open = (op: AiOperation) => h(I18nProvider, null, h(ModelStage, { op, chatOpen: false, onToggleChat: vi.fn(), onClose: vi.fn(), auto: true, onAuto: vi.fn() }));

  it('lists every part row beside the view, pending ones included; a built row shows its part', () => {
    runProgress.current = { run_id: 'run-1', status: 'running', policy: 'turbo', simulated: true, started_at: '2026-11-28T10:00:00Z', finished_at: null,
      totals: { calls: 0, failed_calls: 0, tokens_in: 0, tokens_out: 0, usage: { known_in: 0, known_out: 0, unknown_calls: 0, estimated_calls: 0 },
        assumptions: 0, units: 4, units_built: 2 }, truncated: false,
      stages: [{ node_id: 'assembly', node_type: 'assembly_from_spec', label: null, status: 'running', attempt: 1, started_at: '2026-11-28T10:00:00Z',
        finished_at: null, units_truncated: false, decisions: [], error: null,
        calls: { count: 0, failed: 0, repairs: 0, tokens_in: 0, tokens_out: 0, usage: { known_in: 0, known_out: 0, unknown_calls: 0, estimated_calls: 0 },
          latency_ms: 0, started_at: null, purposes: [], last_error: null, details: [] },
        units: [def('D-01', 'Base plate', 'built', { revision: rev('r-base') }), def('D-02', 'Column', 'built', { quantity: 2, revision: rev('r-col') }),
          def('D-03', 'Cap', 'pending'), def('D-04', 'Pin', 'pending', { budget: { cap_s: 600, extended_s: 0, used_s: 0, remaining_s: 600,
            window_s: null, bound: null, running_since: '2026-11-28T10:01:00Z', extensions: [] } })] }] };
    render(open(asmOp));
    const list = screen.getByRole('complementary', { name: 'Parts of this assembly' });
    expect(list.querySelector('.ms-parts-head')!.textContent).toBe('Parts 2/4 · building parts');
    expect([...list.querySelectorAll('.pl-row')].map((r) => [r.getAttribute('data-part-key'), r.getAttribute('data-state')])).toEqual([
      ['D-01', 'built'], ['D-02', 'built'], ['D-03', 'queued'], ['D-04', 'modelling'],
    ]);
    expect(list.compareDocumentPosition(document.querySelector('.ms-view')!) & Node.DOCUMENT_POSITION_FOLLOWING, 'the list comes first (stacks above)').toBeTruthy();
    expect([...list.querySelectorAll('button.pl-open')].map((b) => b.textContent), 'only built rows open a part').toEqual(['Base plate ×1', 'Column ×2']);
    expect(pressed()).toEqual([null, expect.stringMatching(/^Part saved: Column/)]); // live: the newest saved part, its row pressed
    expect(shownRevision.ids.at(-1)).toBe('r-col');
    fireEvent.click(screen.getByRole('button', { name: 'Base plate ×1' }));
    expect(pressed()).toEqual([null, expect.stringMatching(/^Part saved: Base plate/)]);
    expect(screen.getByRole('button', { name: 'Base plate ×1' }).getAttribute('aria-pressed')).toBe('true');
    expect(shownRevision.ids.at(-1)).toBe('r-base');
  });

  it('shows the design parameter panel beside the view when the request adopted the current design (E, AC21)', () => {
    const parameters = [{ index: 0, key: 'bt', label: 'Plate thickness', value: 10, unit: 'mm', min: 5, max: 30, drives: 3,
      moves_parts: true, check: 'not_checked' as const }];
    const plan = { ref: { schema_version: 1, plan_id: 'plan', version_id: 'v1', version: 1, sha256: 'a'.repeat(64) }, title: 'Stack',
      summary: '', status: 'adopted', structure: { root: 'D-00', definitions: 3, part_definitions: 2, assembly_definitions: 1, instances: 2 },
      decisions: [], questions: [], parameters, parameters_hidden: { count: 0, idle: [] }, last_response: null };
    const root = { id: 'root', kind: 'ask', conversation_id: 'c1', status: 'succeeded', created_at: '2026-11-28T09:59:00Z',
      request: { text: 'Design a stack', runtime: 'orchestrator', root_op_id: 'root', trigger: { type: 'request' }, references: [] },
      result: { kind: 'orchestrator', steps: [], design_plan: plan } } as unknown as AiOperation;
    const built = { ...asmOp, status: 'succeeded', conversation_id: 'c1', request: { root_op_id: 'root' } } as unknown as AiOperation;
    const detail = { conversation: { id: 'c1', archived: false }, operations: [root, built] } as unknown as AiConversationDetail;
    const staged = (d: AiConversationDetail) => h(I18nProvider, null, h(ModelStage, { op: built, chatOpen: false, onToggleChat: vi.fn(),
      onClose: vi.fn(), auto: true, onAuto: vi.fn(), detail: d }));
    const view = render(staged(detail));
    const aside = screen.getByRole('complementary', { name: 'Adjustable dimensions' });
    expect(aside.className).toBe('ms-params');
    expect(document.querySelector('.ms-asm.ms-asm-solo.ms-asm-params > .ms-view + .ms-params')).toBe(aside);
    expect((screen.getByLabelText('Plate thickness') as HTMLInputElement).value).toBe('10');
    expect((screen.getByRole('button', { name: 'Apply changes' }) as HTMLButtonElement).disabled).toBe(true);
    const bare = { ...root, result: { kind: 'orchestrator', steps: [], design_plan: { ...plan, parameters: [] } } } as unknown as AiOperation;
    view.rerender(staged({ ...detail, operations: [bare, built] }));  // no editable parameter: no column (the chat says so)
    expect(screen.queryByRole('complementary', { name: 'Adjustable dimensions' })).toBeNull();
    expect(document.querySelector('.ms-asm-params')).toBeNull();
  });

  it('shows no list before the run has part rows', () => {
    render(open(asmOp));
    expect(screen.queryByRole('complementary')).toBeNull();
    expect(document.querySelector('.ms-asm.ms-asm-solo > .ms-view')).not.toBeNull();
  });
});

describe('useStagePreview', () => {
  it('reports an expired or failed preview and shows no geometry in its place', async () => {
    const ref = { sha256: 'e'.repeat(64), status: 'ready' as const };
    for (const [status, error] of [[404, 'expired'], [500, 'error']] as const) {
      vi.mocked(getEnginePreview).mockRejectedValueOnce(new ApiError(status, 'x', 'x'));
      const { result } = renderHook(() => useStagePreview(`op-${status}`, ref));
      await waitFor(() => expect(result.current.error).toBe(error));
      expect(result.current.doc).toBeNull();
    }
  });
});

describe('useModelStage', () => {
  const detail = { conversation: { id: 'c1' }, operations: [{ ...stageOp('A', 'R3'), status: 'running', result: null }] } as unknown as AiConversationDetail;

  it('stages only in the full assistant: the dock never does, even with the flag on', () => {
    const dock = renderHook(() => useModelStage(detail, false));
    expect(dock.result.current.op).toBeNull();
    expect(dock.result.current.open).toBeNull();
    const full = renderHook(() => useModelStage(detail, true));
    expect(full.result.current.op?.id).toBe('A');
    expect(full.result.current.open).not.toBeNull();
    caps.data.features.model_stage = false; // the default-off flag: nothing stages
    const off = renderHook(() => useModelStage(detail, true));
    expect([off.result.current.op, off.result.current.open]).toEqual([null, null]);
    caps.data.features.model_stage = true;
  });
});

