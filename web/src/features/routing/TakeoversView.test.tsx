// @vitest-environment jsdom
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/client';
import { ROUTED_KINDS, type RoutingServed, type RoutingServedTotals, type RoutingTakeover } from '../../api/routing';
import { I18nProvider } from '../../i18n/I18nProvider';
import { TakeoversView } from './TakeoversView';

const mocks = vi.hoisted(() => ({ getRoutingServed: vi.fn() }));
vi.mock('../../api/routing', async (original) => ({ ...(await original<typeof import('../../api/routing')>()), ...mocks }));

// Content a newer or faulty server might add to a row; the view renders only the documented fields.
const CANARY = {
  request_text: 'canary request: a flange with seven holes', reply_text: 'canary reply: built', project_name: 'Quokka Project',
  user_name: 'Wombat Requester', conversation_id: '11111111-2222-3333-4444-555555555555', operation_id: '66666666-7777-8888-9999-000000000000',
};

const row = (over: Partial<RoutingTakeover> = {}): RoutingTakeover => ({
  id: 'row-1', outcome_id: 'out-1', at: '2026-11-23T08:00:00+00:00', kind: 'part_model', slot: 'modeling', from_step: 1, to_step: 2,
  at_start: false, from: { label: 'Alpha', model_id: 'gpt-a', route_id: 'aaaaaa1111111111' },
  to: { label: 'Beta', model_id: 'gem-b', route_id: 'bbbbbb2222222222' }, reason_code: 'timeout', failure_class: 'no_response',
  stop_reason: 'deadline', person_stop: false, lost_ms: 31_000, served_rank: 'fallback', duration_ms: 45_500, ...over,
});
const totals = (kind: RoutingServedTotals['kind'], over: Partial<RoutingServedTotals> = {}): RoutingServedTotals => ({
  kind, requests: 0, served: { first: 0, fallback: 0, final: 0 }, started_later: 0, stopped_by_user: 0, exhausted: 0, takeovers: 0,
  person_stops: 0, ...over,
});
const served = (over: Partial<RoutingServed> = {}): RoutingServed => ({
  period: { from: '2026-11-16T08:00:00+00:00', to: '2026-11-23T08:00:00+00:00' }, filters: { kind: null, step: null, reason: null },
  items: [
    { ...row(), ...CANARY } as RoutingTakeover,
    row({ id: 'row-2', kind: 'main_agent', slot: 'assistant', from: { label: null, model_id: null, route_id: null }, to_step: 3,
      to: { label: null, model_id: 'fin-c', route_id: 'cccccc3333333333' }, at_start: true, reason_code: 'config_disabled', failure_class: null,
      stop_reason: null, lost_ms: 0, served_rank: null, duration_ms: null }),
    row({ id: 'row-3', reason_code: 'cancelled', person_stop: true, failure_class: null, stop_reason: null }),
  ],
  total: 3, limit: 50, offset: 0,
  totals: ROUTED_KINDS.map((k) => (k === 'part_model'
    ? totals(k, { requests: 9, served: { first: 3, fallback: 2, final: 1 }, started_later: 1, stopped_by_user: 1, exhausted: 2, takeovers: 3, person_stops: 1 })
    : totals(k))),
  ...over,
});

const renderView = (lang = 'en') => {
  localStorage.setItem('partroute.lang', lang);
  return render(<I18nProvider><TakeoversView /></I18nProvider>);
};
const lastQuery = () => mocks.getRoutingServed.mock.calls.at(-1)?.[0];

beforeEach(() => {
  vi.clearAllMocks();
  mocks.getRoutingServed.mockResolvedValue(served());
});

describe('takeovers view', () => {
  it('shows the totals per kind with a person’s stop and the exhausted requests apart', async () => {
    const { container } = renderView();
    await screen.findByText('Requests per kind');
    const table = container.querySelector('[data-rt-totals]') as HTMLTableElement;
    expect(table.closest('.table-wrap'), 'the totals scroll inside their own box at 375 px').toBeTruthy();
    expect([...table.querySelectorAll('th')].map((th) => th.textContent)).toEqual([
      'Kind', 'Requests', 'Step 1', 'Step 2', 'Step 3', 'Started on a later step', 'Stopped by a person', 'No step could serve',
      'Takeovers', 'Person’s stops (apart)']);
    expect(table.querySelectorAll('tbody tr')).toHaveLength(ROUTED_KINDS.length);
    const part = table.querySelector('[data-rt-total="part_model"]') as HTMLElement;
    expect([...part.querySelectorAll('td')].map((td) => td.textContent)).toEqual(['Part model', '9', '3', '2', '1', '1', '1', '2', '3', '1']);
  });

  it('shows each takeover with both steps, the reason, the time lost and the step that served, and nothing else', async () => {
    const { container } = renderView();
    await screen.findByText('Requests per kind');
    const first = container.querySelector('[data-rt-takeover="row-1"]') as HTMLElement;
    expect(within(first).getByText('Part model')).toBeTruthy();
    expect(within(first).getByText('Alpha')).toBeTruthy();
    expect(within(first).getByText('gpt-a')).toBeTruthy();
    expect(within(first).getByText('route aaaaaa')).toBeTruthy();
    expect(within(first).getByText('gem-b')).toBeTruthy();
    expect(within(first).getByText('Reason timeout')).toBeTruthy();
    expect(within(first).getByText('class no_response')).toBeTruthy();
    expect(within(first).getByText('stop deadline')).toBeTruthy();
    expect(within(first).getByText('Time lost: 31 s')).toBeTruthy();
    expect(within(first).getByText('Served by step 2')).toBeTruthy();
    expect(within(first).getByText('Request took 45.5 s')).toBeTruthy();
    const atStart = container.querySelector('[data-rt-takeover="row-2"]') as HTMLElement;
    expect(within(atStart).getByText('Started on a later step')).toBeTruthy();
    expect(within(atStart).getByText('no model')).toBeTruthy();
    expect(within(atStart).getByText('configuration removed')).toBeTruthy();
    expect(within(atStart).getByText('Step 3')).toBeTruthy();
    expect(within(atStart).getByText('Request not finished yet')).toBeTruthy();
    const person = container.querySelector('[data-rt-takeover="row-3"]') as HTMLElement;
    expect(within(person).getByText('A person’s stop (counted apart)')).toBeTruthy();
    const text = container.textContent ?? '';
    for (const value of Object.values(CANARY)) expect(text, value).not.toContain(value);
    expect(container.querySelectorAll('a')).toHaveLength(0);
  });

  it('filters by period and kind (both parts) and by step and reason (the takeovers), from the first page', async () => {
    const user = userEvent.setup();
    renderView();
    await screen.findByText('Requests per kind');
    expect(lastQuery()).toMatchObject({ kind: null, step: null, reason: null, offset: 0, limit: 50 });
    const week = Date.parse(lastQuery().from);
    expect(Math.abs(Date.now() - 7 * 86_400_000 - week)).toBeLessThan(60_000);
    await user.selectOptions(screen.getByLabelText('Period'), '30');
    await waitFor(() => expect(Math.abs(Date.now() - 30 * 86_400_000 - Date.parse(lastQuery().from))).toBeLessThan(60_000));
    expect([...(screen.getByLabelText('Period') as HTMLSelectElement).options].map((o) => o.textContent))
      .toEqual(['Last 1 day', 'Last 7 days', 'Last 30 days', 'Last 92 days']);
    await user.selectOptions(screen.getByLabelText('Kind'), 'main_agent');
    await waitFor(() => expect(lastQuery()).toMatchObject({ kind: 'main_agent' }));
    await user.selectOptions(screen.getByLabelText('Step that took over'), '3');
    await waitFor(() => expect(lastQuery()).toMatchObject({ kind: 'main_agent', step: 3 }));
    await user.type(screen.getByLabelText('Reason code'), '  rate_limited ');
    await user.click(screen.getByRole('button', { name: 'Filter' }));
    await waitFor(() => expect(lastQuery()).toMatchObject({ kind: 'main_agent', step: 3, reason: 'rate_limited', offset: 0 }));
    await user.clear(screen.getByLabelText('Reason code'));
    await user.click(screen.getByRole('button', { name: 'Filter' }));
    await waitFor(() => expect(lastQuery()).toMatchObject({ reason: null }));
  });

  it('pages newest first and keeps focus on the pager and Refresh while a page loads', async () => {
    mocks.getRoutingServed.mockImplementation(async (q: { offset?: number }) => served({ total: 120, offset: q.offset ?? 0 }));
    const user = userEvent.setup();
    renderView();
    await screen.findByText('Requests per kind');
    expect(screen.getByText('1–3 of 120')).toBeTruthy();
    const next = screen.getByRole('button', { name: 'Next page' });
    next.focus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(lastQuery()).toMatchObject({ offset: 50 }));
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Next page' }));
    await user.keyboard('{Enter}');
    await waitFor(() => expect(lastQuery()).toMatchObject({ offset: 100 }));
    expect(screen.getByRole('button', { name: 'Next page' }).getAttribute('aria-disabled')).toBe('true');
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Next page' }));
    const refresh = screen.getByRole('button', { name: /Refresh/ });
    refresh.focus();
    await user.keyboard('{Enter}');
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /Refresh/ }));
    expect(mocks.getRoutingServed).toHaveBeenCalledTimes(4);
  });

  it('says when nothing was taken over, and shows a failed first load with a retry', async () => {
    mocks.getRoutingServed.mockResolvedValueOnce(served({ items: [], total: 0 }));
    const { unmount } = renderView();
    expect(await screen.findByText('No takeover in this period.')).toBeTruthy();
    expect(screen.queryByRole('navigation')).toBeNull();
    unmount();
    mocks.getRoutingServed.mockRejectedValueOnce(new ApiError(409, 'feature_disabled', 'off', { feature: 'routing' }));
    const user = userEvent.setup();
    renderView();
    await user.click(await screen.findByRole('button', { name: /Retry/ }));
    expect(await screen.findByText('Requests per kind')).toBeTruthy();
  });

  it('has its strings in Chinese', async () => {
    const { container } = renderView('zh');
    expect(await screen.findByText('各类别的请求')).toBeTruthy();
    expect(screen.getByText('接管记录', { selector: 'h2' })).toBeTruthy();
    expect(within(container.querySelector('[data-rt-takeover="row-1"]') as HTMLElement).getByText('由第 2 步处理')).toBeTruthy();
    expect(screen.getByRole('button', { name: '筛选' })).toBeTruthy();
  });
});
