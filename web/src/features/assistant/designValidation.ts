/** Bounded presentation data for immutable design refusals, including historical string-encoded details. */
export type DesignIssueReason = 'relations' | 'quantity' | 'constraint' | 'axis' | 'body' | 'geometry' | 'interference' | 'static' | 'unknown';
// The person's words lead; a hard-constraint refusal then names its field, its value and what the server read from the quote.
const CONTEXT_FIELDS = ['source_quote', 'definition', 'interface', 'id', 'unconnected', 'requirement', 'field_path', 'value', 'actual',
  'stated_mm', 'stated_counts', 'op', 'interference_count'] as const;
export type DesignIssueField = typeof CONTEXT_FIELDS[number];
/** Why a hard constraint was refused (`details.failed`); any other value is ignored. */
const CONSTRAINT_FAILURES = ['quote_not_in_source', 'value_differs', 'length_not_stated', 'count_not_stated', 'material_not_stated',
  'part_number_not_stated', 'unsupported_field'] as const;
export type ConstraintFailure = typeof CONSTRAINT_FAILURES[number];
// Shown only beside a known `failed`: elsewhere a `value` (a parameter's bound check) is no constraint value.
const CONSTRAINT_CONTEXT = new Set<DesignIssueField>(['value', 'actual', 'stated_mm', 'stated_counts']);
export interface DesignValidationIssue {
  code: string;
  reason: DesignIssueReason;
  failed?: ConstraintFailure;
  message: string;
  context: { field: DesignIssueField; value: string }[];
}
export interface DesignValidationDiagnostic {
  issues: DesignValidationIssue[];
  truncated: boolean;
}

const MAX_ISSUES = 12;
const MAX_DETAILS_CHARS = 24000;
const record = (value: unknown): Record<string, unknown> | null => value !== null && typeof value === 'object' && !Array.isArray(value)
  ? value as Record<string, unknown> : null;
const clip = (value: string, max: number) => value.length > max ? `${value.slice(0, max)}…` : value;
const line = (value: string, max: number) => clip(value.split(/[\r\n]/, 1)[0].replace(/[\u0000-\u001f\u007f]/g, '').trim(), max);

function decoded(value: unknown): Record<string, unknown> | null {
  if (typeof value !== 'string') return record(value);
  if (value.length > MAX_DETAILS_CHARS) return null;
  try { return record(JSON.parse(value)); } catch { return null; }
}

function reason(code: string, message: string): DesignIssueReason {
  switch (code) {
    case 'design_relations_missing': return 'relations';
    case 'design_constraint_mismatch': return /quantity/i.test(message) ? 'quantity' : 'constraint';
    case 'design_constraint_missing':
    case 'design_constraint_unsupported': return 'constraint';
    case 'design_axis_unsupported': return 'axis';
    case 'design_body_missing': return 'body';
    case 'design_geometry_mismatch': return 'geometry';
    case 'design_interference': return 'interference';
    case 'design_static_conflict': return 'static';
    default: return 'unknown';
  }
}

function contextValue(value: unknown): string {
  if (typeof value === 'string') return line(value, 160);
  if ((typeof value === 'number' && Number.isFinite(value)) || typeof value === 'boolean') return String(value);
  if (!Array.isArray(value)) return '';
  const values = value.slice(0, 12).flatMap((item) => typeof item === 'string' ? [line(item, 80)]
    : typeof item === 'number' && Number.isFinite(item) ? [String(item)] : []);
  return clip(`${values.join(', ')}${value.length > 12 ? ', …' : ''}`, 320);
}

function issue(value: unknown): DesignValidationIssue | null {
  const item = record(value);
  if (!item || typeof item.code !== 'string' || !/^[a-z][a-z0-9_]{0,79}$/.test(item.code)) return null;
  const message = typeof item.message === 'string' ? line(item.message, 320) : '';
  const details = decoded(item.details);
  const failed = CONSTRAINT_FAILURES.find((value) => value === details?.failed);
  return {
    code: item.code, reason: reason(item.code, message), ...(failed ? { failed } : {}),
    // Engineering summaries are displayable; unrelated provider/runtime messages and traces are not.
    message: item.code.startsWith('design_') ? message : '',
    context: CONTEXT_FIELDS.flatMap((field) => {
      if (!failed && CONSTRAINT_CONTEXT.has(field)) return [];
      const value = contextValue(details?.[field]);
      return value ? [{ field, value }] : [];
    }),
  };
}

function legacyIssues(problems: unknown): DesignValidationIssue[] {
  if (typeof problems !== 'string' || problems.length > MAX_DETAILS_CHARS) return [];
  // Legacy feedback is `code: message; {details}`. Only split at a new diagnostic line, never inside JSON.
  return problems.split(/\n(?=[a-z][a-z0-9_]+: )/).slice(0, MAX_ISSUES + 1).flatMap((problem) => {
    const match = /^([a-z][a-z0-9_]{0,79}):\s*([\s\S]*)$/.exec(problem);
    if (!match) return [];
    const separator = match[2].indexOf('; {');
    const message = separator < 0 ? match[2] : match[2].slice(0, separator);
    const details = separator < 0 ? null : decoded(match[2].slice(separator + 2));
    const parsed = issue({ code: match[1], message, details });
    return parsed ? [parsed] : [];
  });
}

export function designValidationIssues(error: { code: string; message?: string; details?: unknown }): DesignValidationDiagnostic | null {
  if (error.code !== 'invalid_design_plan') return null;
  const details = decoded(error.details);
  const structured = Array.isArray(details?.issues) ? details.issues.slice(0, MAX_ISSUES + 1).flatMap((value) => {
    const parsed = issue(value);
    return parsed ? [parsed] : [];
  }) : [];
  const issues = structured.length > 0 ? structured : legacyIssues(details?.problems);
  const omitted = details?.issues_omitted;
  const serverTruncated = details?.issues_truncated === true
    || (typeof omitted === 'number' && Number.isInteger(omitted) && omitted > 0);
  return {
    issues: issues.slice(0, MAX_ISSUES),
    truncated: serverTruncated || issues.length > MAX_ISSUES
      || (structured.length > 0 && Array.isArray(details?.issues) && details.issues.length > MAX_ISSUES),
  };
}
