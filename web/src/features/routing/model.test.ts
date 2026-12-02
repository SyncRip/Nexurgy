import { describe, expect, it } from 'vitest';
import { LATER_FEATURE_NAMES, type CapabilityState } from '../../api/capabilities';
import type { RoutingKindView, RoutingModel, RoutingSettings } from '../../api/routing';
import {
  addable, addEntry, fallbackBody, fallbackDraft, listBody, listDirty, listDraft, moveEntry, needsReapply, periodStart, positionRole,
  QUIET_HOURS, quietDraft, quietValue, reasonFilter, reasonValue, removeEntry, routeTag, routingEnabled, routingUses, SERVED_PERIODS, slotOwners,
  STEP_OF_RANK, usableKinds,
} from './model';

const caps = (status: CapabilityState['status'], features?: Record<string, unknown>): Pick<CapabilityState, 'status' | 'data'> =>
  ({ status, data: features === undefined ? ({} as CapabilityState['data']) : ({ features } as unknown as CapabilityState['data']) });

const view = (ids: string[], over: Partial<RoutingKindView> = {}) => ({
  owns_slot: null,
  entries: ids.map((config_id, i) => ({ config_id, position: i + 1 })),
  ...over,
}) as unknown as RoutingKindView;

const model = (config_id: string, usable: Partial<RoutingModel['usable_for']>, codes: Partial<RoutingModel['issue_codes_for']> = {}): RoutingModel => ({
  config_id, label: config_id.toUpperCase(), provider: 'openai', model_id: `m-${config_id}`, enabled: true, simulated: false,
  route_id: '0123456789abcdef', usable_for: usable, issue_codes_for: codes,
});

describe('routingEnabled', () => {
  it('is on only when the capabilities are ready and the server names the flag true', () => {
    expect(routingEnabled(caps('ready', { routing: true }))).toBe(true);
  });

  it('is off when the flag is absent, false or not a boolean', () => {
    expect(routingEnabled(caps('ready', { evaluation: true }))).toBe(false);
    expect(routingEnabled(caps('ready'))).toBe(false); // an older server: no feature map at all
    expect(routingEnabled(caps('ready', { routing: false }))).toBe(false);
    expect(routingEnabled(caps('ready', { routing: 'true' }))).toBe(false);
    expect(routingEnabled({ status: 'ready', data: null })).toBe(false);
  });

  it('is off while the capabilities load, refresh or failed, whatever the last map said', () => {
    for (const status of ['idle', 'loading', 'error'] as const) expect(routingEnabled(caps(status, { routing: true }))).toBe(false);
  });

  it('is not one of the later switches that an older server leaves on', () => {
    expect((LATER_FEATURE_NAMES as readonly string[]).includes('routing')).toBe(false);
  });
});

describe('reasonValue', () => {
  it('strips the reason and takes 1 to 500 characters', () => {
    expect(reasonValue('  faster model  ')).toBe('faster model');
    expect(reasonValue('x'.repeat(500))).toBe('x'.repeat(500));
    expect(reasonValue(` ${'x'.repeat(500)} `)).toBe('x'.repeat(500));
  });

  it('refuses an empty, blank or too long reason', () => {
    expect(reasonValue('')).toBeNull();
    expect(reasonValue('   ')).toBeNull();
    expect(reasonValue('x'.repeat(501))).toBeNull();
  });
});

describe('list draft', () => {
  it('starts as the saved order and is dirty only when the order or the members differ', () => {
    const saved = view(['a', 'b', 'c']);
    expect(listDraft(saved)).toEqual(['a', 'b', 'c']);
    expect(listDirty(saved, ['a', 'b', 'c'])).toBe(false);
    expect(listDirty(saved, ['b', 'a', 'c'])).toBe(true);
    expect(listDirty(saved, ['a', 'b'])).toBe(true);
    expect(listDirty(saved, ['a', 'b', 'c', 'd'])).toBe(true);
    expect(listDirty(view([]), [])).toBe(false);
  });

  it('moves an entry one place and leaves the draft as it is at either end', () => {
    const draft = ['a', 'b', 'c'];
    expect(moveEntry(draft, 1, -1)).toEqual(['b', 'a', 'c']);
    expect(moveEntry(draft, 1, 1)).toEqual(['a', 'c', 'b']);
    expect(moveEntry(draft, 0, -1)).toBe(draft);
    expect(moveEntry(draft, 2, 1)).toBe(draft);
    expect(moveEntry(draft, 5, -1)).toBe(draft);
    expect(draft).toEqual(['a', 'b', 'c']); // never changed in place
  });

  it('adds at the end, never twice, never an empty id and never past 32 models', () => {
    expect(addEntry(['a'], 'b')).toEqual(['a', 'b']);
    const draft = ['a'];
    expect(addEntry(draft, 'a')).toBe(draft);
    expect(addEntry(draft, '')).toBe(draft);
    const full = Array.from({ length: 32 }, (_, i) => `m${i}`);
    expect(addEntry(full, 'x')).toBe(full);
    expect(addEntry(full.slice(1), 'x')).toHaveLength(32);
  });

  it('removes one entry by its position', () => {
    expect(removeEntry(['a', 'b', 'c'], 1)).toEqual(['a', 'c']);
    const draft = ['a'];
    expect(removeEntry(draft, 3)).toBe(draft);
    expect(removeEntry(draft, 0)).toEqual([]);
  });

  it('builds the whole list with the version it was made from and the stripped reason', () => {
    expect(listBody(['b', 'a'], 4, '  Beta first ')).toEqual({ expected_version: 4, config_ids: ['b', 'a'], reason: 'Beta first' });
    expect(listBody([], 0, 'remove the list')).toEqual({ expected_version: 0, config_ids: [], reason: 'remove the list' });
  });

  it('builds no body without a reason, with more than 32 models or with a model twice', () => {
    expect(listBody(['a'], 1, ' ')).toBeNull();
    expect(listBody(['a'], 1, 'x'.repeat(501))).toBeNull();
    expect(listBody(Array.from({ length: 33 }, (_, i) => `m${i}`), 1, 'many')).toBeNull();
    expect(listBody(['a', 'a'], 1, 'twice')).toBeNull();
  });
});

describe('positions and the add select', () => {
  it('names position 1 first, 2 fallback and the rest allowed, not in the chain', () => {
    expect([0, 1, 2, 3, 31].map(positionRole)).toEqual(['first', 'fallback', 'allowed', 'allowed', 'allowed']);
  });

  it('offers every configuration not on the draft, with the server’s answer for this kind', () => {
    const models = [model('a', { part_model: true }), model('b', { part_model: false }, { part_model: ['config_disabled'] }), model('c', { main_agent: true })];
    const offered = addable(models, 'part_model', ['a']);
    expect(offered.map((o) => [o.model.config_id, o.usable, o.codes])).toEqual([['b', false, ['config_disabled']], ['c', false, []]]);
  });

  it('names the kind that owns each slot from the kinds the server sent', () => {
    const kinds = [{ kind: 'part_model', owns_slot: 'modeling' }, { kind: 'assembly', owns_slot: null }, { kind: 'main_agent', owns_slot: 'assistant' }] as Pick<RoutingKindView, 'kind' | 'owns_slot'>[];
    expect(slotOwners(kinds)).toEqual({ modeling: 'part_model', assistant: 'main_agent' });
  });

  it('asks to save again only for an owner kind whose slot another model holds', () => {
    const lock = { kind: 'part_model', list_version: 2, config_id: 'a', label: 'A', applied: false } as const;
    const slots = { modeling: lock, assistant: { ...lock, kind: 'main_agent', applied: true } } as RoutingSettings['slots'];
    expect(needsReapply(view([], { owns_slot: 'modeling' }), slots)).toEqual(lock);
    expect(needsReapply(view([], { owns_slot: 'assistant' }), slots)).toBeNull();
    expect(needsReapply(view([], { owns_slot: 'planning' }), slots)).toBeNull();
    expect(needsReapply(view([], { owns_slot: null }), slots)).toBeNull();
    expect(needsReapply(view([], { owns_slot: 'modeling' }), undefined)).toBeNull();
  });

  it('says where routing uses each configuration, and nothing until both replies are read (U10 finding 7)', () => {
    const fallback = { final_fallback: { entry: { config_id: 's' } } } as Pick<RoutingSettings, 'final_fallback'>;
    const lists = { kinds: [
      { kind: 'part_model', entries: [{ config_id: 'f', position: 1, in_chain: true }, { config_id: 'a', position: 2, in_chain: true }] },
      { kind: 'drawing_2d', entries: [{ config_id: 'f', position: 1, in_chain: true }] },
      { kind: 'main_agent', entries: [] },
    ] } as unknown as { kinds: Pick<RoutingKindView, 'kind' | 'entries'>[] };
    expect(routingUses(fallback, lists)).toEqual({
      s: { fallback: true, lists: [] },
      f: { fallback: false, lists: [{ kind: 'part_model', position: 1 }, { kind: 'drawing_2d', position: 1 }] },
      a: { fallback: false, lists: [{ kind: 'part_model', position: 2 }] },
    });
    expect(routingUses({ final_fallback: null }, { kinds: [] })).toEqual({});
    expect(routingUses(fallback, null)).toBeNull();
    expect(routingUses(undefined, lists)).toBeNull();
  });

  it('counts no list position beyond the chain: a configuration only at position 3 or later is not used (U10 review)', () => {
    const lists = { kinds: [
      { kind: 'part_model', entries: [{ config_id: 'f', position: 1, in_chain: true }, { config_id: 'a', position: 2, in_chain: true },
        { config_id: 'l', position: 3, in_chain: false }, { config_id: 's', position: 4, in_chain: false }] },
    ] } as unknown as { kinds: Pick<RoutingKindView, 'kind' | 'entries'>[] };
    const fallback = { final_fallback: { entry: { config_id: 's' } } } as Pick<RoutingSettings, 'final_fallback'>;
    const uses = routingUses(fallback, lists);
    expect(uses).toEqual({
      f: { fallback: false, lists: [{ kind: 'part_model', position: 1 }] },
      a: { fallback: false, lists: [{ kind: 'part_model', position: 2 }] },
      s: { fallback: true, lists: [] }, // still the final fallback; its position 4 is no use
    });
    expect(uses).not.toHaveProperty('l');
  });
});

describe('final fallback', () => {
  it('starts as the saved model, or none', () => {
    expect(fallbackDraft({ final_fallback: null })).toBe('');
    expect(fallbackDraft({ final_fallback: { entry: { config_id: 'a' }, exists: true, usable: true, fit: {} } } as unknown as RoutingSettings)).toBe('a');
  });

  it('sends the chosen model, or null to clear it, always with a reason', () => {
    expect(fallbackBody('a', 3, ' set ')).toEqual({ expected_version: 3, final_fallback_config_id: 'a', reason: 'set' });
    expect(fallbackBody('', 3, 'clear')).toEqual({ expected_version: 3, final_fallback_config_id: null, reason: 'clear' });
    expect(fallbackBody('a', 3, '')).toBeNull();
  });

  it('sends the takeover switch only when the draft changes it (absent, the server keeps the stored value)', () => {
    expect(fallbackBody('a', 3, 'on', true)).toEqual({ expected_version: 3, final_fallback_config_id: 'a', takeover_enabled: true, reason: 'on' });
    expect(fallbackBody('', 3, 'off', false)).toEqual({ expected_version: 3, final_fallback_config_id: null, takeover_enabled: false, reason: 'off' });
    expect(fallbackBody('a', 3, 'same')).not.toHaveProperty('takeover_enabled');
    expect(fallbackBody('a', 3, ' ', true)).toBeNull();
  });

  it('sends the hang-cover switch only when the draft changes it, beside or without the takeover switch (routing R2 part B)', () => {
    expect(fallbackBody('a', 3, 'cover', undefined, true)).toEqual({ expected_version: 3, final_fallback_config_id: 'a', hang_cover_enabled: true, reason: 'cover' });
    expect(fallbackBody('a', 3, 'both', true, false)).toEqual({ expected_version: 3, final_fallback_config_id: 'a', takeover_enabled: true, hang_cover_enabled: false, reason: 'both' });
    expect(fallbackBody('a', 3, 'on', true)).not.toHaveProperty('hang_cover_enabled');
  });

  it('sends the proposal switch and the quiet period only when the draft changes them; a null quiet period is sent (routing R4)', () => {
    expect(fallbackBody('a', 3, 'p', undefined, undefined, { proposals_enabled: true }))
      .toEqual({ expected_version: 3, final_fallback_config_id: 'a', proposals_enabled: true, reason: 'p' });
    expect(fallbackBody('a', 3, 'q', undefined, undefined, { quiet_period_s: 7200 }))
      .toEqual({ expected_version: 3, final_fallback_config_id: 'a', quiet_period_s: 7200, reason: 'q' });
    const windowed = fallbackBody('a', 3, 'w', undefined, undefined, { quiet_period_s: null });
    expect(windowed).toHaveProperty('quiet_period_s', null);
    const same = fallbackBody('a', 3, 'same', undefined, undefined, { proposals_enabled: undefined, quiet_period_s: undefined });
    expect(same).not.toHaveProperty('proposals_enabled');
    expect(same).not.toHaveProperty('quiet_period_s');
    expect(JSON.stringify(same)).toBe('{"expected_version":3,"final_fallback_config_id":"a","reason":"same"}');
  });

  it('shows the quiet period in hours and sends whole hours 1-720 as seconds, empty as the kind\'s window', () => {
    expect(QUIET_HOURS).toEqual({ min: 1, max: 720 });
    expect(quietDraft(null)).toBe('');
    expect(quietDraft(86400)).toBe('24');
    expect(quietDraft(5400)).toBe('1.5');
    expect(quietValue('')).toBeNull();
    expect(quietValue('  ')).toBeNull();
    expect(quietValue('1')).toBe(3600);
    expect(quietValue(' 720 ')).toBe(2592000);
    for (const bad of ['0', '721', '1.5', '-2', 'two']) expect(quietValue(bad), bad).toBeUndefined();
  });

  it('lists the kinds a configuration can serve', () => {
    expect(usableKinds(model('a', { part_model: true, assembly: false, main_agent: true }))).toEqual(['part_model', 'main_agent']);
    expect(usableKinds(model('b', { part_model: false }))).toEqual([]);
  });
});

describe('routeTag', () => {
  it('shows the first six characters of a route id, nothing for none', () => {
    expect(routeTag('0123456789abcdef')).toBe('012345');
    expect(routeTag(null)).toBeNull();
    expect(routeTag('')).toBeNull();
  });
});

describe('takeovers view', () => {
  it('maps the served rank to its chain step', () => {
    expect(STEP_OF_RANK).toEqual({ first: 1, fallback: 2, final: 3 });
  });

  it('offers periods within the server bound of 92 days and computes their start from now', () => {
    expect(SERVED_PERIODS).toEqual([1, 7, 30, 92]);
    expect(periodStart(7, Date.parse('2026-11-23T00:00:00Z'))).toBe('2026-11-16T00:00:00.000Z');
  });

  it('sends a reason filter of 1 to 40 characters, trimmed; anything else is no filter', () => {
    expect(reasonFilter('  timeout ')).toBe('timeout');
    expect(reasonFilter('   ')).toBeNull();
    expect(reasonFilter('x'.repeat(41))).toBeNull();
  });
});

describe('the hourly check outcome codes', () => {
  // Every code the server writes on a check row or the board line (server/app/services/routing_proposal_rule.py OUTCOMES,
  // plus routing_proposals.py's list_changed and MOVED) has its words; routing.zh.ts is typed against these keys, so tsc
  // keeps the two languages equal. A code without a key would show raw on the Proposals view and the scoreboard.
  const SERVER_CODES = [
    'no_list', 'no_clear', 'disagree', 'leader_is_first', 'earlier_version', 'first_not_compared', 'not_listed',
    'not_ready', 'quiet', 'open_exists', 'declined_hold', 'proposal', 'list_changed', 'moved',
  ];

  it('has words for every code the server writes', async () => {
    const { routingEn } = await import('../../i18n/messages/routing.en');
    const missing = SERVER_CODES.filter((code) => !(`routing.outcome.${code}` in routingEn));
    expect(missing).toEqual([]);
  });
});
