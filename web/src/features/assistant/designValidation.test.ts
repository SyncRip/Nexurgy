import { createElement as h } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { I18nProvider } from '../../i18n/I18nProvider';
import { DesignValidationFailure } from './DesignValidationFailure';
import { designValidationIssues, type ConstraintFailure, type DesignIssueField } from './designValidation';

const error = (details: unknown) => ({ code: 'invalid_design_plan', message: 'the authored design did not validate', details });
const legacy = (code: string, message: string, details: Record<string, unknown>) => error(JSON.stringify({
  problems: `${code}: ${message}; ${JSON.stringify(details)}`,
}));
// A hard-constraint refusal as design_spec reports it: id, failed, field_path, value, the cause's key, source_quote last.
const refusal = (failed: unknown, extra: Record<string, unknown> = {}, message = 'length constraint differs from its source') => ({
  code: failed === 'unsupported_field' ? 'design_constraint_unsupported' : 'design_constraint_mismatch', message,
  details: { id: 'c1', failed, field_path: ['definitions', 'base', 'size_mm', 0], value: 100, ...extra, source_quote: '底板 100×60×10' },
});
const QUOTED = [{ field: 'source_quote', value: '底板 100×60×10' }, { field: 'id', value: 'c1' },
  { field: 'field_path', value: 'definitions, base, size_mm, 0' }, { field: 'value', value: '100' }];
const render = (lang: 'en' | 'zh', details: unknown) => {
  vi.stubGlobal('localStorage', { getItem: () => lang });
  return renderToStaticMarkup(h(I18nProvider, null, h(DesignValidationFailure, { error: error(details) })));
};
afterEach(() => vi.unstubAllGlobals());

describe('design validation diagnostics', () => {
  it('decodes the historical JSON-string details and retains pattern copy identifiers', () => {
    const parsed = designValidationIssues(legacy('design_relations_missing', 'multi-component design assembly needs connected required relations', {
      definition: 'D-00', unconnected: ['I-03.1', 'I-03.2'], fix: 'internal model repair instructions',
    }));
    expect(parsed?.issues).toMatchObject([{ code: 'design_relations_missing', reason: 'relations', context: [
      { field: 'definition', value: 'D-00' }, { field: 'unconnected', value: 'I-03.1, I-03.2' },
    ] }]);
    expect(JSON.stringify(parsed)).not.toContain('internal model repair instructions');
  });

  it('distinguishes the source quantity mismatch from other source constraints', () => {
    expect(designValidationIssues(legacy('design_constraint_mismatch', 'quantity constraint differs from its source', { id: 'p' }))?.issues[0])
      .toMatchObject({ reason: 'quantity', context: [{ field: 'id', value: 'p' }] });
    expect(designValidationIssues(legacy('design_constraint_mismatch', 'material constraint differs from its source', {}))?.issues[0].reason)
      .toBe('constraint');
  });

  it('decodes physical-axis context without guessing a geometric correction', () => {
    expect(designValidationIssues(legacy('design_axis_unsupported', 'design axis interface needs a matching cylindrical surface or hole requirement', {
      definition: 'D-01', interface: 'arms',
    }))?.issues[0]).toMatchObject({ reason: 'axis', context: [{ field: 'definition', value: 'D-01' }, { field: 'interface', value: 'arms' }] });
  });

  it('prefers multiple structured issues over their duplicate legacy summary', () => {
    const parsed = designValidationIssues(error({
      issues: [
        { code: 'design_relations_missing', message: 'Missing relations', details: { definition: 'D-00' } },
        { code: 'design_axis_unsupported', message: 'No matching hole', details: { definition: 'D-01', interface: 'arms' } },
      ],
      problems: 'design_relations_missing: duplicate legacy fallback; {}',
    }));
    expect(parsed?.issues.map((issue) => issue.reason)).toEqual(['relations', 'axis']);
  });

  it('keeps unknown engineering diagnostics but excludes arbitrary traces and payloads', () => {
    const parsed = designValidationIssues(error({ issues: [{
      code: 'design_new_rule', message: 'New engineering constraint failed\nTraceback hidden',
      details: { definition: 'D-02', traceback: 'private provider trace', prompt: 'private prompt', data: { huge: 'payload' } },
    }] }));
    expect(parsed?.issues[0]).toMatchObject({ reason: 'unknown', message: 'New engineering constraint failed', context: [{ field: 'definition', value: 'D-02' }] });
    expect(JSON.stringify(parsed)).not.toMatch(/Traceback|private|payload/);
  });

  it.each([undefined, null, '{bad json', 42, { issues: [null, {}, { code: 7 }] }, { problems: { unexpected: true } }])(
    'handles malformed details without displaying the umbrella English message: %j', (details) => {
      expect(designValidationIssues(error(details))).toEqual({ issues: [], truncated: false });
    },
  );

  it('falls back to a valid historical record when the structured list is malformed', () => {
    expect(designValidationIssues(error({ issues: [null], problems: 'design_body_missing: explicit positive body required; {"definition":"D-01"}' }))?.issues[0])
      .toMatchObject({ code: 'design_body_missing', reason: 'body' });
  });

  it('bounds issue counts and diagnostic text without mutating stored errors', () => {
    const value = error({ issues: Array.from({ length: 20 }, (_, n) => ({ code: 'design_future', message: 'x'.repeat(1000), details: { definition: `D-${n}` } })) });
    const before = JSON.stringify(value);
    const parsed = designValidationIssues(value);
    expect(parsed?.issues).toHaveLength(12);
    expect(parsed?.truncated).toBe(true);
    expect(parsed?.issues[0].message.length).toBeLessThanOrEqual(321);
    expect(JSON.stringify(value)).toBe(before);
  });

  it.each([{ issues_truncated: true, issues_omitted: 8 }, { issues_omitted: 1 }])(
    'retains server omission metadata when the stored list is already bounded: %j', (metadata) => {
      const value = error({ issues: Array.from({ length: 12 }, (_, n) => ({
        code: 'design_axis_unsupported', details: { interface: `axis_${n}` },
      })), ...metadata });
      const before = JSON.stringify(value);
      expect(designValidationIssues(value)).toMatchObject({ truncated: true });
      expect(designValidationIssues(value)?.issues).toHaveLength(12);
      expect(JSON.stringify(value)).toBe(before);
    },
  );

  it.each([{ issues_truncated: 'false', issues_omitted: '8' }, { issues_truncated: false, issues_omitted: 0 }])(
    'does not infer omitted issues from invalid or empty metadata: %j', (metadata) => {
      expect(designValidationIssues(error({ issues: [{ code: 'design_body_missing' }], ...metadata }))?.truncated).toBe(false);
    },
  );

  it('does not reinterpret unrelated tool or provider errors', () => {
    expect(designValidationIssues({ code: 'provider_error', message: 'provider failure', details: { problems: 'raw trace' } })).toBeNull();
  });

  it.each<[ConstraintFailure, Record<string, unknown>, { field: DesignIssueField; value: string }[]]>([
    ['quote_not_in_source', {}, []],
    ['value_differs', { actual: 60 }, [{ field: 'actual', value: '60' }]],
    ['length_not_stated', { stated_mm: [10, 60, 100] }, [{ field: 'stated_mm', value: '10, 60, 100' }]],
    ['count_not_stated', { stated_counts: [4] }, [{ field: 'stated_counts', value: '4' }]],
    ['material_not_stated', {}, []],
    ['part_number_not_stated', {}, []],
    ['unsupported_field', {}, []],
  ])('reads a structured %s refusal with the quote, the field, the value and what the server read', (failed, extra, read) => {
    expect(designValidationIssues(error({ issues: [refusal(failed, extra)] }))?.issues).toMatchObject([{ failed, context: [...QUOTED, ...read] }]);
  });

  it.each([
    ['en', 'Length constraint check failed: the quoted words do not state this length.',
      'Quote: 底板 100×60×10 · Constraint: c1 · Field: definitions, base, size_mm, 0 · Constraint value: 100 · Read from the quote (mm): 10, 60, 100',
      'Quantity constraint check failed: the quoted words do not state this count.', 'Constraint value: 4 · Counts read from the quote: 2',
      /A design constraint does not match|Quantity constraint validation failed/],
    ['zh', '长度约束校验未通过：引用的原文中没有读到该长度。',
      '原文: 底板 100×60×10 · 约束: c1 · 字段: definitions, base, size_mm, 0 · 约束值: 100 · 从原文读到 (mm): 10, 60, 100',
      '数量约束校验未通过：引用的原文中没有读到该数量。', '约束值: 4 · 从原文读到的数量: 2', /设计约束与原始需求不一致|请核对数量/],
  ] as const)('shows the cause, the quote, the field, the value and the numbers read in %s', (lang, length, line, count, counts, generic) => {
    const html = render(lang, { issues: [refusal('length_not_stated', { stated_mm: [10, 60, 100] }), refusal('count_not_stated',
      { field_path: ['quantities', 'I-01'], value: 4, stated_counts: [2] }, 'quantity constraint differs from its source')] });
    for (const text of [length, line, count, counts]) expect(html).toContain(text);
    expect(html).not.toMatch(generic);
  });

  it.each<[unknown]>([['future_cause'], ['LENGTH_NOT_STATED'], [7], [null], [['length_not_stated']]])('ignores an unknown failed code: %j', (failed) => {
    const parsed = designValidationIssues(error({ issues: [refusal(failed, { actual: 60, stated_mm: [10] })] }))?.issues[0];
    expect(parsed).not.toHaveProperty('failed');
    // Without a known cause the constraint's value and readings stay hidden; the quote, id and field remain.
    expect(parsed).toMatchObject({ reason: 'constraint', context: QUOTED.slice(0, 3) });
    expect(render('en', { issues: [refusal(failed)] })).toContain('A design constraint does not match the original request');
    expect(render('zh', { issues: [refusal(failed)] })).toContain('设计约束与原始需求不一致');
  });

  it('shows no constraint value for an issue that is not a constraint refusal', () => {
    expect(designValidationIssues(error({ issues: [{ code: 'design_parameter_invalid', message: 'parameter value is outside its declared bounds',
      details: { key: 'h', value: 900, min: 0, max: 500 } }] }))?.issues[0].context).toEqual([]);
  });

  it('reads the cause and the numbers from a legacy string record, also when the bound dropped the quote', () => {
    const parsed = designValidationIssues(error(JSON.stringify({ problems: [
      '2 independent validation problems; fix all listed problems:',
      `design_constraint_mismatch: length constraint differs from its source; ${JSON.stringify({ id: 'c1', failed: 'length_not_stated',
        field_path: ['definitions', 'base', 'size_mm', 0], value: 100, stated_mm: [10, 60, 100], truncated: true })}`,
      `design_constraint_mismatch: quantity constraint differs from its source; ${JSON.stringify({ id: 'p' })}`,
    ].join('\n') })));
    expect(parsed?.issues[0]).toMatchObject({ failed: 'length_not_stated', context: [...QUOTED.slice(1), { field: 'stated_mm', value: '10, 60, 100' }] });
    expect(parsed?.issues[1]).toMatchObject({ reason: 'quantity', context: [{ field: 'id', value: 'p' }] });
    expect(parsed?.issues[1]).not.toHaveProperty('failed');
  });

  it('bounds the person\'s words at 160 characters', () => {
    const parsed = designValidationIssues(error({ issues: [{ code: 'design_constraint_mismatch',
      details: { id: 'c1', failed: 'quote_not_in_source', source_quote: `底板${'x'.repeat(400)}\nsecond line` } }] }));
    expect(parsed?.issues[0].context[0]).toEqual({ field: 'source_quote', value: `底板${'x'.repeat(158)}…` });
  });
});
