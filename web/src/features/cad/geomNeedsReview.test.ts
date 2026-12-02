import { describe, expect, it } from 'vitest';
import { geomCheckState, geomCheckTone, geomScope } from './status';

describe('a modify check that needs review (RD-S10)', () => {
  it('is its own warn state: neither not evaluated, nor a pass, nor a failure', () => {
    expect(geomCheckState('needs_review')).toBe('needs_review');
    expect(geomCheckTone('needs_review')).toBe('warn');
    expect(geomScope('needs_review', { scope: 'full' })).toBeNull();
  });
});
