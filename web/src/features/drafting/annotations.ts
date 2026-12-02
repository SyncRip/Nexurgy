// Manufacturing annotation values (mirror of server/app/cad/annotation_spec.py): exact decimal strings compared
// digit by digit (never through floats), fit codes with their case, the tolerance shape rules, and the text of GD&T
// frames and roughness requirements. Pure: no geometry, no React.

import type { DatumRef, FcfEntity, RoughnessEntity, Tolerance } from '../../api/drafting';

/** Same pattern and length limit as annotation_spec.DEC_PATTERN / Dec. */
export const DEC_PATTERN = /^[+-]?(\d+(\.\d*)?|\.\d+)$/;
export const DEC_MAX = 24;
export const FIT_PATTERN = /^[A-Za-z]{1,2}\d{1,2}(\/[A-Za-z]{1,2}\d{1,2})?$/;
/** A datum reference in a frame: a letter or a common datum (annotation_spec.DatumRef). */
export const DATUM_LETTER_PATTERN = /^[A-Z](-[A-Z])?$/;
/** The letter of a datum feature symbol (drafting.Datum): one or two capitals, never a common datum. */
export const DATUM_SYMBOL_PATTERN = /^[A-Z]{1,2}$/;
export const ROUGHNESS_PARAMETER_PATTERN = /^R(a|z|q|t|p|v|sm|max|y)$/;

export const isDec = (s: string): boolean => s.length <= DEC_MAX && DEC_PATTERN.test(s);
export const isFit = (s: string): boolean => FIT_PATTERN.test(s);

interface DecParts {
  sign: -1 | 0 | 1;
  int: string;
  frac: string;
}

function decParts(s: string): DecParts {
  if (!isDec(s)) throw new Error(`not a decimal: ${s}`);
  const neg = s.startsWith('-');
  const body = s.replace(/^[+-]/, '');
  const [i = '', f = ''] = body.split('.');
  const int = i.replace(/^0+/, '');
  const frac = f.replace(/0+$/, '');
  return { sign: !int && !frac ? 0 : neg ? -1 : 1, int, frac };
}

/** Exact comparison of two decimal strings (-1, 0, 1): "20" equals "20.000", "0.021" is below "0.21". */
export function compareDec(a: string, b: string): number {
  const pa = decParts(a);
  const pb = decParts(b);
  if (pa.sign !== pb.sign) return pa.sign < pb.sign ? -1 : 1;
  if (pa.sign === 0) return 0;
  let mag = 0;
  if (pa.int.length !== pb.int.length) mag = pa.int.length < pb.int.length ? -1 : 1;
  else if (pa.int !== pb.int) mag = pa.int < pb.int ? -1 : 1;
  else {
    const n = Math.max(pa.frac.length, pb.frac.length);
    const fa = pa.frac.padEnd(n, '0');
    const fb = pb.frac.padEnd(n, '0');
    mag = fa === fb ? 0 : fa < fb ? -1 : 1;
  }
  return pa.sign * mag;
}

export const isZeroDec = (s: string): boolean => decParts(s).sign === 0;

/** The decimal with the opposite sign, written the same way ("+0.021" → "-0.021"). */
export function negateDec(s: string): string {
  const body = s.replace(/^[+-]/, '');
  return s.startsWith('-') ? `+${body}` : `-${body}`;
}

/** A deviation as shown next to a size: a positive value carries "+", zero carries no sign, digits stay as written. */
export function signedDev(s: string): string {
  if (!isDec(s)) return s;
  const p = decParts(s);
  const body = s.replace(/^[+-]/, '');
  if (p.sign === 0) return body;
  return p.sign > 0 ? `+${body}` : `-${body}`;
}

export type ToleranceIssue = 'dec' | 'fit' | 'needs_deviations' | 'symmetric' | 'upper_below_lower' | 'needs_limits' | 'limits_order' | 'needs_fit';

/** The first rule a tolerance breaks (same rules as annotation_spec.Tolerance), or null when it is valid. */
export function toleranceIssue(t: Tolerance): ToleranceIssue | null {
  const decs = [t.upper, t.lower, t.limit_upper, t.limit_lower].filter((v): v is string => v != null);
  if (decs.some((v) => !isDec(v))) return 'dec';
  if (t.fit != null && !isFit(t.fit)) return 'fit';
  const hasDev = t.upper != null || t.lower != null;
  const hasLim = t.limit_upper != null || t.limit_lower != null;
  switch (t.kind) {
    case 'symmetric':
    case 'deviation':
      if (t.upper == null || t.lower == null || hasLim || t.fit != null) return 'needs_deviations';
      if (t.kind === 'symmetric') return compareDec(t.upper, '0') > 0 && compareDec(t.lower, negateDec(t.upper)) === 0 ? null : 'symmetric';
      return compareDec(t.upper, t.lower) >= 0 ? null : 'upper_below_lower';
    case 'limits':
      if (t.limit_upper == null || t.limit_lower == null || hasDev || t.fit != null) return 'needs_limits';
      return compareDec(t.limit_upper, t.limit_lower) > 0 ? null : 'limits_order';
    case 'fit':
      if (t.fit == null || hasLim) return 'needs_fit';
      if (!hasDev) return null;
      if (t.upper == null || t.lower == null) return 'needs_deviations';
      return compareDec(t.upper, t.lower) >= 0 ? null : 'upper_below_lower';
  }
}

// ─── GD&T frame and roughness text ─────────────────────────────────────────

const circled = (m: string) => `(${m})`;

/** Text of the tolerance cell: Ø zone, value, material condition, modifiers ("Ø0.05(M)"). */
export function fcfToleranceText(e: Pick<FcfEntity, 'zone_diameter' | 'value' | 'material' | 'modifiers'>): string {
  const mods = (e.modifiers ?? []).map((m) => (m.length === 1 ? circled(m) : ` ${m}`)).join('');
  return `${e.zone_diameter ? 'Ø' : ''}${e.value}${e.material ? circled(e.material) : ''}${mods}`;
}

export function datumCellText(d: DatumRef): string {
  return `${d.letter}${d.material ? circled(d.material) : ''}`;
}

/** The requirement under the roughness symbol's line: limit, cutoff, parameter and value ("U 0.8/Rz 3.2"). */
export function roughnessRequirement(e: Pick<RoughnessEntity, 'parameter' | 'value' | 'unit' | 'cutoff' | 'limit'>): string {
  return `${e.limit ? `${e.limit} ` : ''}${e.cutoff ? `${e.cutoff}/` : ''}${e.parameter} ${e.value}${e.unit === 'mm' ? ' mm' : ''}`;
}
