// Persisted colors are canonical 8-bit sRGB hex ("#RRGGBB") with a separate web-only alpha. Reading them needs no
// three.js, so the pages that only lay out or compare colors (previews in the assistant, panels) do not load the 3D
// engine; color.ts is where a color crosses into three.js.

const HEX = /^#?([0-9A-Fa-f]{6})$/;

/** "#RRGGBB" in upper case, or null for anything that is not 8-bit sRGB hex. */
export function canonicalSrgb(value: string): string | null {
  const m = HEX.exec(value.trim());
  return m ? `#${m[1].toUpperCase()}` : null;
}

/** Opacity of an appearance alpha (null = opaque). */
export function opacityOf(alpha: number | null | undefined): number {
  return alpha === null || alpha === undefined ? 1 : Math.min(1, Math.max(0, alpha));
}
