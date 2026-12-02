// Isometric line sketch of the sample bracket. Static as the WebGL fallback,
// drawn stroke by stroke when `animated` is set.
import { motion } from 'motion/react';
import { layout } from '../../domain/bracket';
import type { BracketParams } from '../../domain/types';
import { EASE_OUT } from './motion';

type P3 = [number, number, number];

export function IsoSketch({ p, label, animated = false }: { p: BracketParams; label: string; animated?: boolean }) {
  const L = layout(p);
  const c = Math.cos(Math.PI / 6);
  const s = 0.5;
  const pr = (x: number, y: number, z: number) => [(x - z) * c, -y + (x + z) * s] as const;
  const poly = (pts: P3[]) => pts.map((q) => pr(...q).map((v) => v.toFixed(1)).join(',')).join(' ');
  const hl = p.length / 2;
  const hd = p.baseDepth / 2;
  const T = p.baseThk;
  const H = p.wallHeight;
  const circle = (cx: number, cy: number, z: number, r: number) =>
    Array.from({ length: 49 }, (_, i) => {
      const a = (i / 48) * Math.PI * 2;
      return [cx + r * Math.cos(a), cy + r * Math.sin(a), z] as P3;
    });
  const faces: { pts: P3[]; fill?: string }[] = [
    { pts: [[-hl, 0, hd], [hl, 0, hd], [hl, T, hd], [-hl, T, hd]], fill: 'color-mix(in srgb, var(--measure) 8%, transparent)' },
    { pts: [[hl, 0, hd], [hl, 0, -hd], [hl, H, -hd], [hl, H, L.wallZ1], [hl, T, L.wallZ1], [hl, T, hd]], fill: 'color-mix(in srgb, var(--measure) 5%, transparent)' },
    { pts: [[-hl, T, hd], [hl, T, hd], [hl, T, L.wallZ1], [-hl, T, L.wallZ1]] },
    { pts: [[-hl, T, L.wallZ1], [hl, T, L.wallZ1], [hl, H, L.wallZ1], [-hl, H, L.wallZ1]], fill: 'color-mix(in srgb, var(--measure) 10%, transparent)' },
    { pts: [[-hl, H, L.wallZ1], [hl, H, L.wallZ1], [hl, H, -hd], [-hl, H, -hd]] },
  ];
  const bores = [-p.centerDist / 2, p.centerDist / 2].map((x) => circle(x, p.boreHeight, L.wallZ1, p.boreDia / 2));
  const draw = (i: number) =>
    animated
      ? { initial: { pathLength: 0, fillOpacity: 0 }, animate: { pathLength: 1, fillOpacity: 1 }, transition: { pathLength: { duration: 0.9, delay: i * 0.12, ease: EASE_OUT }, fillOpacity: { duration: 0.5, delay: 0.5 + i * 0.12 } } }
      : {};
  return (
    <svg viewBox="-150 -150 300 230" role="img" aria-label={label}>
      <g fill="none" stroke="var(--measure)" strokeWidth="0.8" strokeLinejoin="round">
        {faces.map((f, i) => (
          <motion.polygon key={i} points={poly(f.pts)} fill={f.fill ?? 'none'} {...draw(i)} />
        ))}
        {bores.map((pts, i) => (
          <motion.polyline key={`b${i}`} points={poly(pts)} stroke="var(--accent)" {...draw(faces.length + i)} />
        ))}
      </g>
    </svg>
  );
}
