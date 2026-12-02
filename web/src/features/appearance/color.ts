// The one place a persisted color crosses into three.js. Persisted colors are canonical sRGB hex ("#RRGGBB");
// three.js materials hold linear-sRGB values (ColorManagement is on) and the renderer encodes sRGB on output.
// THREE.Color parses a hex/CSS string as sRGB and converts it to the working (linear) space exactly once;
// getHexString() converts back. Never set channels with setRGB without naming the color space, and never apply a
// gamma by hand on top of this conversion (that would be the double-gamma fault). Reading the hex itself needs no
// three.js (srgb.ts).

import * as THREE from 'three';
import { canonicalSrgb } from './srgb';

/** A material color (linear working space) from a persisted sRGB hex. */
export function colorOf(srgb: string): THREE.Color {
  return new THREE.Color(canonicalSrgb(srgb) ?? '#000000');
}
