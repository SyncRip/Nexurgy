import { describe, expect, it } from 'vitest';
import { LATER_FEATURE_NAMES, type CapabilityState } from '../../api/capabilities';
import type { EvalKind, EvalSettings } from '../../api/evaluation';
import {
  cancellable, clampOffset, durationParts, EVALUATION_VIEWS, evaluationEnabled, evaluationView, kindBody, kindDirty, kindDraft,
  parsePrice, parseWhole, priceBody, priceField, priceKnown, settingsBody, settingsDirty, settingsDraft, settingsInvalid, splitWorkers,
  stopPending, TAB_NAMES, tabTopic, VIEW_FLAG, visibleViews,
  barGeometry, scoreReason, variantText, windowBody, windowDirty, windowDraft, windowInvalid, lowerBoundBar, testTokens,
} from './model';

const caps = (status: CapabilityState['status'], features?: Record<string, unknown>): Pick<CapabilityState, 'status' | 'data'> =>
  ({ status, data: features === undefined ? ({} as CapabilityState['data']) : ({ features } as unknown as CapabilityState['data']) });

const settings = (over: Partial<EvalSettings> = {}): EvalSettings => ({
  version: 3, mode: 'primary_and_fallback', parallel_limit: 2, reviewers_per_result: 2, max_wait_redo_s: 21600, max_wait_review_s: 86400,
  detail_days: 14, expiry_dry_run: true, author: null, created_at: null, inactive: [],
  worker: null, ...over,
});

describe('evaluationEnabled', () => {
  it('is on only when the capabilities are ready and the server names the flag true', () => {
    expect(evaluationEnabled(caps('ready', { evaluation: true }))).toBe(true);
  });

  it('is off when the flag is absent, false or not a boolean', () => {
    expect(evaluationEnabled(caps('ready', { prompt_enhancer: true }))).toBe(false);
    expect(evaluationEnabled(caps('ready'))).toBe(false); // an older server: no feature map at all
    expect(evaluationEnabled(caps('ready', { evaluation: false }))).toBe(false);
    expect(evaluationEnabled(caps('ready', { evaluation: 'true' }))).toBe(false);
    expect(evaluationEnabled({ status: 'ready', data: null })).toBe(false);
  });

  it('is off while the capabilities load, refresh or failed, whatever the last map said', () => {
    for (const status of ['idle', 'loading', 'error'] as const) expect(evaluationEnabled(caps(status, { evaluation: true }))).toBe(false);
  });

  it('is not one of the later switches that an older server leaves on', () => {
    expect((LATER_FEATURE_NAMES as readonly string[]).includes('evaluation')).toBe(false);
  });
});

describe('views', () => {
  it('lists the views in order, settings first, reviewers after the runs and the routing views (lists, takeovers, then proposals) last', () => {
    expect(EVALUATION_VIEWS).toEqual(['settings', 'models', 'prices', 'queue', 'scoreboard', 'runs', 'reviewers', 'lists-order', 'takeovers', 'proposals']);
  });

  it('puts the seven evaluation views behind the evaluation flag and the three routing views behind the routing flag', () => {
    expect(VIEW_FLAG).toEqual({ settings: 'evaluation', models: 'evaluation', prices: 'evaluation', queue: 'evaluation', scoreboard: 'evaluation', runs: 'evaluation', reviewers: 'evaluation', 'lists-order': 'routing', takeovers: 'routing', proposals: 'routing' });
  });

  it('shows the views whose flag is on, in tab order', () => {
    expect(visibleViews({ evaluation: true, routing: true })).toEqual([...EVALUATION_VIEWS]);
    expect(visibleViews({ evaluation: true, routing: false })).toEqual(['settings', 'models', 'prices', 'queue', 'scoreboard', 'runs', 'reviewers']);
    expect(visibleViews({ evaluation: false, routing: true })).toEqual(['lists-order', 'takeovers', 'proposals']);
    expect(visibleViews({ evaluation: false, routing: false })).toEqual([]);
  });

  it('reads ?view=, falling back to the first view', () => {
    for (const v of EVALUATION_VIEWS) expect(evaluationView(v)).toBe(v);
    expect(evaluationView(null)).toBe('settings');
    expect(evaluationView('')).toBe('settings');
    expect(evaluationView('leaderboard')).toBe('settings');
  });

  it('falls back to the first visible view for a view whose flag is off', () => {
    const routingOnly = visibleViews({ evaluation: false, routing: true });
    expect(evaluationView('queue', routingOnly)).toBe('lists-order');
    expect(evaluationView(null, routingOnly)).toBe('lists-order');
    expect(evaluationView('lists-order', routingOnly)).toBe('lists-order');
    expect(evaluationView('proposals', routingOnly)).toBe('proposals');
    const evaluationOnly = visibleViews({ evaluation: true, routing: false });
    expect(evaluationView('lists-order', evaluationOnly)).toBe('settings');
    expect(evaluationView('proposals', evaluationOnly)).toBe('settings');
    expect(evaluationView('prices', evaluationOnly)).toBe('prices');
  });

  it('names the tab after routing only while it holds routing views alone, else after evaluation', () => {
    expect(tabTopic({ evaluation: false, routing: true })).toBe('routing');
    expect(tabTopic({ evaluation: true, routing: true })).toBe('evaluation');
    expect(tabTopic({ evaluation: true, routing: false })).toBe('evaluation');
    expect(tabTopic({ evaluation: false, routing: false })).toBe('evaluation'); // no tab then; the name is never shown
    expect(TAB_NAMES).toEqual({ evaluation: { tab: 'eval.tab', views: 'eval.views' }, routing: { tab: 'routing.tab', views: 'routing.views' } });
  });
});

describe('parseWhole', () => {
  it('takes plain digits within the bounds', () => {
    expect(parseWhole('0', 0, 16)).toBe(0);
    expect(parseWhole(' 16 ', 0, 16)).toBe(16);
    expect(parseWhole('007', 0, 16)).toBe(7);
  });

  it('refuses empty, signed, decimal, exponent and out-of-range text instead of writing 0', () => {
    for (const s of ['', ' ', '-1', '+1', '1.5', '1e1', '17', 'abc', '1 2']) expect(parseWhole(s, 0, 16)).toBeNull();
  });
});

describe('settings form', () => {
  it('round-trips the saved values into the PUT body with the version the draft was made from', () => {
    const d = settingsDraft(settings());
    expect(settingsDirty(settings(), d)).toBe(false);
    expect(settingsInvalid(d)).toEqual([]);
    expect(d.expiry_dry_run).toBe(true);
    expect(settingsBody(d, settings())).toEqual({
      expected_version: 3, mode: 'primary_and_fallback', parallel_limit: 2, reviewers_per_result: 2, max_wait_redo_s: 21600,
      max_wait_review_s: 86400, detail_days: 14,
    });
  });

  it('marks a change dirty, ignores surrounding spaces and sends expiry_dry_run only when it changed', () => {
    const d = { ...settingsDraft(settings()), parallel_limit: ' 2 ' };
    expect(settingsDirty(settings(), d)).toBe(false);
    const changed = { ...d, mode: 'with_evaluations' as const, parallel_limit: '4' };
    expect(settingsDirty(settings(), changed)).toBe(true);
    const body = settingsBody(changed, settings());
    expect(body).toMatchObject({ mode: 'with_evaluations', parallel_limit: 4 });
    expect(body).not.toHaveProperty('expiry_dry_run');
    // unticked: dirty on its own, and the body turns the dry run off (deletion on); ticked again: absent once more
    const off = { ...d, expiry_dry_run: false };
    expect(settingsDirty(settings(), off)).toBe(true);
    expect(settingsBody(off, settings())).toMatchObject({ expected_version: 3, expiry_dry_run: false });
    expect(settingsBody({ ...off, expiry_dry_run: true }, settings())).not.toHaveProperty('expiry_dry_run');
    // from a saved "off", ticking it sends true
    const savedOff = settings({ version: 5, expiry_dry_run: false });
    const on = { ...settingsDraft(savedOff), expiry_dry_run: true };
    expect(settingsDirty(savedOff, on)).toBe(true);
    expect(settingsBody(on, savedOff)).toMatchObject({ expected_version: 5, expiry_dry_run: true });
  });

  it('names each field outside its bounds and builds no body while one is invalid', () => {
    const d = { ...settingsDraft(settings()), parallel_limit: '17', max_wait_redo_s: '299', detail_days: '' };
    expect(settingsInvalid(d)).toEqual(['parallel_limit', 'max_wait_redo_s', 'detail_days']);
    expect(settingsBody(d, settings())).toBeNull();
    expect(settingsInvalid({ ...settingsDraft(settings()), max_wait_review_s: '604800', reviewers_per_result: '3' })).toEqual([]);
    expect(settingsInvalid({ ...settingsDraft(settings()), max_wait_review_s: '604801' })).toEqual(['max_wait_review_s']);
  });
});

describe('durationParts', () => {
  it('uses the largest unit that fits and the next one, leaving zero parts out', () => {
    expect(durationParts(0)).toEqual([{ unit: 's', n: 0 }]);
    expect(durationParts(12.4)).toEqual([{ unit: 's', n: 12 }]);
    expect(durationParts(59.6)).toEqual([{ unit: 'min', n: 1 }]);
    expect(durationParts(90)).toEqual([{ unit: 'min', n: 1 }, { unit: 's', n: 30 }]);
    expect(durationParts(300)).toEqual([{ unit: 'min', n: 5 }]);
    expect(durationParts(3601)).toEqual([{ unit: 'h', n: 1 }]);
    expect(durationParts(21600)).toEqual([{ unit: 'h', n: 6 }]);
    expect(durationParts(86400)).toEqual([{ unit: 'd', n: 1 }]);
    expect(durationParts(90061)).toEqual([{ unit: 'd', n: 1 }, { unit: 'h', n: 1 }]);
    expect(durationParts(604800)).toEqual([{ unit: 'd', n: 7 }]);
  });

  it('is unknown for a missing, negative or unreadable value', () => {
    for (const v of [null, undefined, -1, Number.NaN, Number.POSITIVE_INFINITY]) expect(durationParts(v)).toBeNull();
  });
});

describe('prices', () => {
  it('reads an empty field as unknown and 0 as a real price', () => {
    expect(parsePrice('')).toEqual({ ok: true, value: null });
    expect(parsePrice('  ')).toEqual({ ok: true, value: null });
    expect(parsePrice('0')).toEqual({ ok: true, value: 0 });
    expect(parsePrice('1250')).toEqual({ ok: true, value: 1250 });
    for (const s of ['-1', '1.5', '2000000001', 'x']) expect(parsePrice(s)).toEqual({ ok: false });
  });

  it('starts an unknown price as an empty field and never shows it as 0', () => {
    expect(priceField(null)).toBe('');
    expect(priceField(0)).toBe('0');
    expect(priceKnown(null)).toBe(false);
    expect(priceKnown(undefined)).toBe(false);
    expect(priceKnown(0)).toBe(true);
  });

  it('names the newest price row it was made from', () => {
    expect(priceBody({ price_id: null }, '', '30')).toEqual({ expected_price_id: null, in_fen_per_mtok: null, out_fen_per_mtok: 30 });
    expect(priceBody({ price_id: 'p1' }, '10', '')).toEqual({ expected_price_id: 'p1', in_fen_per_mtok: 10, out_fen_per_mtok: null });
    expect(priceBody({ price_id: 'p1' }, '1.5', '')).toBeNull();
  });
});

describe('kind lists', () => {
  const kind: Pick<EvalKind, 'models' | 'version'> = {
    version: 4,
    models: [
      { config_id: 'a', label: 'A', provider: 'openai', model_id: 'm-a', takes_part: true, priority_position: null, enabled: true, simulated: false, ready: { modeling: true } },
      { config_id: 'b', label: 'B', provider: 'gemini', model_id: 'm-b', takes_part: false, priority_position: null, enabled: false, simulated: true, ready: { modeling: false } },
    ],
  };

  it('sends the whole desired list with the kind version', () => {
    const draft = { ...kindDraft(kind), b: true };
    expect(kindDirty(kind, kindDraft(kind))).toBe(false);
    expect(kindDirty(kind, draft)).toBe(true);
    expect(kindBody(kind, draft)).toEqual({ expected_version: 4, models: [{ config_id: 'a', takes_part: true }, { config_id: 'b', takes_part: true }] });
    expect(kindBody(kind, { a: false })).toEqual({ expected_version: 4, models: [{ config_id: 'a', takes_part: false }, { config_id: 'b', takes_part: false }] });
  });

  it('keeps the saved value of a configuration the draft does not know yet', () => {
    expect(kindDirty(kind, {})).toBe(false);
    expect(kindBody(kind, {}).models).toEqual([{ config_id: 'a', takes_part: true }, { config_id: 'b', takes_part: false }]);
  });
});

describe('queue', () => {
  it('offers a cancel for queued jobs and running jobs not yet asked to stop', () => {
    expect(cancellable({ status: 'queued', cancel_requested: false })).toBe(true);
    expect(cancellable({ status: 'running', cancel_requested: false })).toBe(true);
    expect(cancellable({ status: 'running', cancel_requested: true })).toBe(false);
    for (const status of ['succeeded', 'failed', 'cancelled', 'not_run'] as const) expect(cancellable({ status, cancel_requested: false })).toBe(false);
  });

  it('reads a stop as pending only while the job runs', () => {
    expect(stopPending({ status: 'running', cancel_requested: true })).toBe(true);
    expect(stopPending({ status: 'running', cancel_requested: false })).toBe(false);
    for (const status of ['queued', 'succeeded', 'failed', 'cancelled', 'not_run'] as const) expect(stopPending({ status, cancel_requested: true })).toBe(false);
  });

  it('splits the workers by the freshness window, keeping the server order in each part', () => {
    const w = (id: string, seen_s: number) => ({ id, seen_s });
    expect(splitWorkers([w('a', 0), w('b', 59.9), w('c', 60), w('d', 3600)], 60)).toEqual({
      running: [w('a', 0), w('b', 59.9)], stopped: [w('c', 60), w('d', 3600)],
    });
    expect(splitWorkers([], 60)).toEqual({ running: [], stopped: [] });
  });

  it('moves past-the-end offsets to the start of the last page', () => {
    expect(clampOffset(120, 50, 50)).toBe(50);
    expect(clampOffset(100, 50, 100)).toBe(50);
    expect(clampOffset(101, 50, 150)).toBe(100);
    expect(clampOffset(0, 50, 50)).toBe(0);
  });
});

describe('scoreboard window draft', () => {
  const saved = { window_s: 2592000, min_results: 20 };
  it('starts from the board, sends only what changed with the kind version, and nothing while unchanged or invalid', () => {
    const draft = windowDraft(saved);
    expect(draft).toEqual({ window_s: '2592000', min_results: '20' });
    expect(windowDirty(saved, draft)).toBe(false);
    expect(windowBody(saved, draft, 4)).toBeNull();
    expect(windowBody(saved, { ...draft, min_results: '5' }, 4)).toEqual({ expected_version: 4, min_results: 5 });
    expect(windowBody(saved, { window_s: '3600', min_results: ' 20 ' }, 4)).toEqual({ expected_version: 4, window_s: 3600 });
  });

  it('refuses a window outside 1 hour to 30 days and a minimum outside 1 to 1000', () => {
    for (const bad of ['3599', '2592001', '1.5', '-3600', '']) {
      expect(windowInvalid({ window_s: bad, min_results: '20' })).toEqual(['window_s']);
      expect(windowBody(saved, { window_s: bad, min_results: '20' }, 4)).toBeNull();
    }
    expect(windowInvalid({ window_s: '3600', min_results: '0' })).toEqual(['min_results']);
    expect(windowInvalid({ window_s: '3600', min_results: '1001' })).toEqual(['min_results']);
    expect(windowInvalid({ window_s: '3600', min_results: '1000' })).toEqual([]);
  });
});

describe('scores', () => {
  it('takes a reason of 1 to 500 characters once trimmed', () => {
    expect(scoreReason('  model update  ')).toBe('model update');
    expect(scoreReason('   ')).toBeNull();
    expect(scoreReason('x'.repeat(500))).toHaveLength(500);
    expect(scoreReason('x'.repeat(501))).toBeNull();
  });

  it('places an interval on its bar, clamped, with zero marked only inside the range', () => {
    expect(barGeometry([-0.5, 0.5], -1, 1)).toEqual({ left: 25, width: 50, zero: 50 });
    expect(barGeometry([0.25, 0.75], 0, 1)).toEqual({ left: 25, width: 50, zero: null });
    expect(barGeometry([-2, 3], -1, 1)).toEqual({ left: 0, width: 100, zero: 50 });
    expect(barGeometry([0.5, -0.5], -1, 1)).toEqual({ left: 25, width: 50, zero: 50 });
  });
});

describe('benchmark runs', () => {
  it('writes a variant as name: value entries joined by ", " (values as JSON), none when empty', () => {
    expect(variantText({})).toBeNull();
    expect(variantText({ prompt_cache: true })).toBe('prompt_cache: true');
    expect(variantText({ base_facts: true, repair_feedback: false, steps: 2, note: 'a b', extra: null }))
      .toBe('base_facts: true, repair_feedback: false, steps: 2, note: "a b", extra: null');
    // every break point is a space: no entry is one long unbreakable JSON word
    expect(variantText({ a: 1, b: 2 })!.split(' ')).toEqual(['a:', '1,', 'b:', '2']);
  });
});

describe('reviewers', () => {
  it('reads the tokens of a test as unknown, never 0, when either count is missing', () => {
    expect(testTokens({ tokens_in: 1200, tokens_out: 300 })).toEqual({ in: 1200, out: 300, status: 'known' });
    expect(testTokens({ tokens_in: 0, tokens_out: 0 })).toEqual({ in: 0, out: 0, status: 'known' });
    expect(testTokens({ tokens_in: null, tokens_out: 300 }).status).toBe('unknown');
    expect(testTokens({ tokens_in: 1200, tokens_out: null }).status).toBe('unknown');
  });

  it('draws the lower bound from 0 with the pass mark at 0.70 (P17), none without a bound', () => {
    const bar = lowerBoundBar(0.8389)!;
    expect(bar.width).toBeCloseTo(83.89, 6);
    expect(bar.mark).toBeCloseTo(70, 6);
    // 18 of 20 caught gives 0.699: short of the mark
    expect(lowerBoundBar(0.699)!.width).toBeLessThan(lowerBoundBar(0.699)!.mark);
    expect(lowerBoundBar(0)!.width).toBe(0);
    expect(lowerBoundBar(1.2)!.width).toBe(100);
    expect(lowerBoundBar(null)).toBeNull();
    expect(lowerBoundBar(undefined)).toBeNull();
    expect(lowerBoundBar(Number.NaN)).toBeNull();
  });
});
