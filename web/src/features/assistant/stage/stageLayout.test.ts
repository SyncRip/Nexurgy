// AC38 (BHD1-018): the stage's layout contract, read from the style sheets. jsdom computes no layout, so this guards the
// rules that keep the saved assembly view inside the stage's view box; the real-browser viewport matrix measures the
// result. Since 11-27-ux-first-minutes (AC13) the saved assembly is the interactive viewer (AssemblyViewport), not a picture.
// @ts-expect-error no @types/node in this browser-only project (as drafting/recognition.test.ts)
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

type Rule = { selectors: string[]; decls: Record<string, string>; media: string | null };

/** The rules of a style sheet (comments dropped), each with its declarations and the conditions of every enclosing
 * at-rule joined by spaces (`media`, e.g. "@media (min-width: 721px) @container ms (max-width: 1000px)"; null at the top
 * level). */
function rules(file: string): Rule[] {
  const css = (readFileSync(new URL(file, import.meta.url), 'utf8') as string).replace(/\/\*[\s\S]*?\*\//g, '');
  const out: Rule[] = [];
  const walk = (text: string, media: string | null) => {
    let at = 0;
    while (at < text.length) {
      const open = text.indexOf('{', at);
      if (open < 0) break;
      const head = text.slice(at, open).trim();
      let depth = 1;
      let end = open + 1;
      for (; end < text.length && depth; end++) depth += text[end] === '{' ? 1 : text[end] === '}' ? -1 : 0;
      const body = text.slice(open + 1, end - 1);
      if (head.startsWith('@')) walk(body, media ? `${media} ${head}` : head);
      else out.push({ media, selectors: head.split(',').map((s) => s.trim().replace(/\s+/g, ' ')),
        decls: Object.fromEntries(body.split(';').map((d) => d.split(':')).filter((d) => d.length > 1)
          .map(([k, ...v]) => [k.trim(), v.join(':').trim()])) });
      at = end;
    }
  };
  walk(css, null);
  return out;
}

/** The declarations every rule outside media queries naming exactly `selector` gives it, later ones win. */
function decls(sheet: Rule[], selector: string): Record<string, string> {
  return Object.assign({}, ...sheet.filter((r) => r.media === null && r.selectors.includes(selector)).map((r) => r.decls));
}

/** The same under exactly the conditions `media`. */
function under(sheet: Rule[], media: string, selector: string): Record<string, string> {
  return Object.assign({}, ...sheet.filter((r) => r.media === media && r.selectors.includes(selector)).map((r) => r.decls));
}

const stage = rules('./stage.css');
const assembly = rules('../../assembly/assembly.css');
const assistant = rules('../assistant.css');

/** The view's width in a stage `w` px wide for grid columns `columns` whose one flexible track is the view: every other
 * track at its largest (`minmax(a, b)` → b, `clamp(a, p%, b)` → p% of w kept within [a, b]), as the grid gives them
 * before the 1fr track takes the rest. */
function viewWidth(columns: string, w: number): number {
  const tracks = columns.match(/(?:minmax|clamp)\([^)]*\)|\S+/g) ?? [];
  const px = (v: string) => Number(v.replace('px', ''));
  return w - tracks.filter((t) => !t.includes('1fr')).reduce((sum, t) => {
    const args = t.slice(t.indexOf('(') + 1, -1).split(',').map((a) => a.trim());
    if (t.startsWith('clamp')) return sum + Math.min(Math.max((Number(args[1].replace('%', '')) / 100) * w, px(args[0])), px(args[2]));
    return sum + px(args[1]);
  }, 0);
}

describe('stage layout contract (AC38)', () => {
  it('bounds the saved assembly viewer by the view, like the part canvas', () => {
    expect(decls(stage, '.ms-view').overflow, 'AC38-P1: the view clips what it shows; nothing paints over the timeline').toBe('hidden');
    const box = decls(stage, '.ms-assembly');
    expect([box.position, box.inset], 'AC38-P1: the assembly box is the view box (as .vw-host), not its content height')
      .toEqual(['absolute', '0']);
    const viewer = { ...decls(assembly, '.asm-vw'), ...decls(stage, '.ms-assembly > .asm-vw') };
    expect([viewer.height, viewer['min-height']], 'AC38-P1: the viewer fills the box (the structure tab floors of 420px and 300px do not apply)')
      .toEqual(['100%', '0']);
    expect(viewer.overflow, 'AC38-P1: the viewer clips its canvas and toolbar').toBe('hidden');
    expect(decls(assembly, '.asm-vw-host'), 'AC38-P1: the canvas host is the viewer box').toMatchObject({ position: 'absolute', inset: '0' });
  });

  it('puts the part rows beside the view, and above it at <= 720px, never over the view or the timeline (11-27 B1, AC7)', () => {
    expect(decls(stage, '.ms-asm'), 'the list and the view share the view row, clipped to it').toMatchObject({
      display: 'grid', 'grid-template-columns': 'minmax(180px, 260px) minmax(0, 1fr)', 'min-height': '0', overflow: 'hidden' });
    expect(decls(stage, '.ms-parts'), 'the list scrolls inside its own column').toMatchObject({ 'overflow-y': 'auto', 'min-height': '0' });
    const phone = (selector: string) => Object.assign({}, ...stage.filter((r) => r.media?.includes('max-width: 720px') && r.selectors.includes(selector))
      .map((r) => r.decls));
    expect(phone('.ms-asm'), 'one column: the list (first in the DOM) stacks above the view').toMatchObject({
      'grid-template-columns': 'minmax(0, 1fr)', 'grid-template-rows': 'auto minmax(0, 1fr)' });
    expect(phone('.ms-parts')['max-height'], 'a short strip, so the view keeps its floor').toBe('128px');
    const floors = stage.filter((r) => r.media?.includes('max-width: 767px') && r.selectors.some((s) => s.endsWith('> .ms.ms-asm-stage')))
      .map((r) => r.decls['grid-template-rows']);
    expect(floors, 'the view row of an assembly stage grows by the list strip (200px / 120px + 128px)')
      .toEqual(['auto minmax(328px, 1fr) auto', 'auto minmax(248px, 1fr) auto']);
  });

  it('keeps a wrapping viewer toolbar above the canvas, never over it (R17-16)', () => {
    expect(decls(assembly, '.asm-vw'), 'the viewer is a flex column and the container its toolbar asks').toMatchObject({
      container: 'asm-vw / inline-size', display: 'flex', 'flex-direction': 'column' });
    const narrow = '@container asm-vw (max-width: 640px)';
    expect(under(assembly, narrow, '.asm-vw-toolbar'), 'below its one-row width the toolbar is in the flow, first')
      .toMatchObject({ position: 'relative', order: '-1' });
    expect(under(assembly, narrow, '.asm-vw-host'), 'and the canvas host takes only the rest of the viewer')
      .toMatchObject({ position: 'relative', flex: '1 1 auto', 'min-height': '0' });
    expect(decls(assembly, '.asm-vw-toolbar').position, 'a wide viewer keeps its toolbar over the canvas').toBe('absolute');
    expect(decls(assembly, '.asm-vw-host'), 'a wide viewer keeps the host as the viewer box').toMatchObject({ position: 'absolute', inset: '0' });
    const phone = Object.assign({}, ...stage.filter((r) => r.media === '@media (max-width: 767px)' && r.selectors.includes('.ms-view .asm-vw-explode-label'))
      .map((r) => r.decls));
    expect(phone.display, 'on the phone stage the 拆解 toggle is icon-only, so the toolbar keeps one row').toBe('none');
  });

  it('keeps the 3D view usable beside the list and the panel with the chat open (R17-17)', () => {
    expect(decls(stage, '.ms')['container'], 'the stage is the container its view minimum asks').toBe('ms / inline-size');
    const narrow = '@media (min-width: 721px) @container ms (max-width: 1000px)';
    const grid = under(stage, narrow, '.ms-asm.ms-asm-params');
    expect(grid, 'the list above the panel in one right column, the view the whole height').toEqual({
      'grid-template-columns': 'minmax(0, 1fr) clamp(260px, 36%, 300px)', 'grid-template-rows': 'auto minmax(0, 1fr)',
      'grid-template-areas': "'view parts' 'view params'" });
    expect(under(stage, narrow, '.ms-asm.ms-asm-solo.ms-asm-params'), 'the same view width without the list').toEqual(grid);
    expect(under(stage, narrow, '.ms-asm.ms-asm-params > .ms-view')['grid-area']).toBe('view');
    expect(under(stage, narrow, '.ms-asm.ms-asm-params > .ms-parts')).toMatchObject({ 'grid-area': 'parts', 'max-height': '40dvh' });
    expect(under(stage, narrow, '.ms-asm.ms-asm-params > .ms-params')['grid-area']).toBe('params');
    // 1440 with the chat open: 848 (360px chat) to 648 (560px chat); the three columns again above 1000
    for (const w of [648, 848, 1000]) expect(viewWidth(grid['grid-template-columns'], w), `view at ${w}`).toBeGreaterThanOrEqual(388);
    const wide = decls(stage, '.ms-asm.ms-asm-params')['grid-template-columns'];
    expect(viewWidth(wide, 848), 'the three columns left the view 268px at 848 (the defect)').toBe(268);
    for (const w of [1001, 1208]) expect(viewWidth(wide, w), `view at ${w}`).toBeGreaterThanOrEqual(420);
    const phone = Object.assign({}, ...stage.filter((r) => r.media === '@media (max-width: 720px)' && r.selectors.includes('.ms-asm.ms-asm-params'))
      .map((r) => r.decls));
    expect(phone['grid-template-columns'], 'phones keep the stacked list and the sheet').toBe('minmax(0, 1fr)');
  });
});

describe('phone chat (R17-18)', () => {
  it('keeps the conversation composer compact on a phone, so the log is not left 190px', () => {
    const composer = '.as-fullpage > .as-panel > .as-composer:not(.as-line)';
    const phone = (selector: string) => under(assistant, '@media (max-width: 767px)', `${composer} ${selector}`);
    expect(phone('.as-textarea'), 'a 56-84px input, as with attachments').toEqual({ height: '56px', 'min-height': '56px', 'max-height': '84px' });
    expect(phone('.as-input-bar')['flex-wrap'], 'Attach, the hint and Send on one row').toBe('nowrap');
    expect(phone('.as-input-bar > .grow').display).toBe('none');
    expect(phone('.as-input-bar > .btn').flex, 'the buttons keep their size').toBe('none');
    expect(phone('.as-input-hint'), 'the hint is one ellipsised line').toEqual({
      flex: '1', 'min-width': '0', overflow: 'hidden', 'text-overflow': 'ellipsis', 'white-space': 'nowrap' });
    // the unwrapped bar never widens the composer past the screen (the 390 browser check: 549 / 721 px without these)
    expect(under(assistant, '@media (max-width: 767px)', composer)['grid-template-columns']).toBe('minmax(0, 1fr)');
    expect(phone('.as-input')).toEqual({ 'min-width': '0', 'grid-template-columns': 'minmax(0, 1fr)' });
    for (const items of [`${composer} > *`, `${composer} .as-input > *`]) {
      expect(under(assistant, '@media (max-width: 767px)', items), items).toEqual({ 'min-width': '0', 'max-width': '100%' });
    }
    // only the conversation's composer (the panel's own child): the start page's composer sits deeper
    expect(assistant.filter((r) => r.selectors.some((sel) => sel.startsWith(composer))).every((r) => r.media === '@media (max-width: 767px)')).toBe(true);
  });
});
