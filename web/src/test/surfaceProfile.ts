// Tests only: the sf-s1/1 profile document as GET /capabilities/surface serves it (server/app/cad/surface_profile.py
// profile()), parsed the way the editor reads it.
import { parseSurfaceProfile, type SurfaceProfile } from '../api/surface';

export function surfaceProfileDoc(enabled = true): unknown {
  return {
    version: 'sf-s1/1',
    enabled,
    curves: {
      bezier: { degrees: [2, 3], points: 'degree + 1' },
      bspline: { degrees: [2, 3], points: [4, 16], knots: 'explicit, clamped, non-decreasing, interior multiplicity at most the degree' },
      rational: false, periodic: false, interpolated: false, closure_mm: 1e-6,
    },
    loft: { sections: [2, 16], pairing: ['auto', 'ordered'], interpolation: ['native', 'bounded_c1'], guides: false, stations: true, continuity: ['G0', 'G1'] },
    space_sweep: { segments: [1, 16], segment_kinds: ['line', 'bezier', 'bspline'], frames: ['parallel', 'fixed'], twist: true, twist_max_deg: 3600.0,
      tangent_tol_deg: 0.05, fixed_min_angle_deg: 5.0 },
    shell: { face_thickness: true },
    checks: { g0_mm: 0.02, g1_deg: 1.0, detect_mm: 2.0, station_tol_mm: 0.05, budget_s: 60.0, max_samples: 400000 },
    export: { protocols: ['AP203', 'AP214'], exact: true },
    s2_patches: false,
  };
}

export function surfaceProfile(enabled = true): SurfaceProfile {
  const p = parseSurfaceProfile(surfaceProfileDoc(enabled));
  if (!p) throw new Error('the profile fixture no longer parses');
  return p;
}
