// The tab's style-sheet contract, read from the sheet: jsdom computes no layout, so this guards the rules that keep a job
// row's Cancel reachable at 375 px and a run row's Remove at every width without swiping their tables (the real browser
// check measures the result), a run variant that wraps between words, and the ring of the focused cancel result line.
// @ts-expect-error no @types/node in this browser-only project (as stage/stageLayout.test.ts)
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

type Rule = { selectors: string[]; decls: Record<string, string>; media: string | null };

/** Top-level and @media rules of the sheet (comments dropped), each with its declarations. */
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
      if (head.startsWith('@media')) walk(body, head);
      else out.push({ media, selectors: head.split(',').map((s) => s.trim().replace(/\s+/g, ' ')),
        decls: Object.fromEntries(body.split(';').map((d) => d.split(':')).filter((d) => d.length > 1)
          .map(([k, ...v]) => [k.trim(), v.join(':').trim()])) });
      at = end;
    }
  };
  walk(css, null);
  return out;
}

const sheet = rules('./evaluation.css');
const narrow = (selector: string) =>
  Object.assign({}, ...sheet.filter((r) => r.media === '@media (max-width: 767px)' && r.selectors.includes(selector)).map((r) => r.decls));
const wide = (selector: string) =>
  Object.assign({}, ...sheet.filter((r) => r.media === null && r.selectors.includes(selector)).map((r) => r.decls));

describe('queue layout at 375 px', () => {
  it('pins the row action to the right edge of the scrolling job table', () => {
    const cell = narrow('table.t.ev-jobs td.act');
    expect([cell.position, cell.right], 'the Cancel cell stays at the right edge of the table box').toEqual(['sticky', '0']);
    expect(cell.background, 'it covers the cells scrolling under it').toBe('var(--surface)');
    expect([narrow('table.t.ev-jobs th.act').position, narrow('table.t.ev-jobs th.act').right]).toEqual(['sticky', '0']);
    expect(narrow('table.t.ev-jobs')['border-collapse'], 'separate borders move with the pinned cell').toBe('separate');
  });

  it('leaves the wide-screen job table alone', () => {
    const wideAct = sheet.filter((r) => r.media === null && r.selectors.some((s) => s.includes('.act')));
    const pinned = ['table.t.ev-runs ', 'table.t.ev-reviewers ', 'table.t.ev-rtests '];
    expect(wideAct.flatMap((r) => r.selectors).filter((s) => !pinned.some((p) => s.startsWith(p))), 'only the run and reviewer tables pin at every width').toEqual([]);
  });
});

describe('reviewers layout at 375 px and every width (scoring E5)', () => {
  it('pins Start a test and a test Cancel to the right edge of their table boxes, never undone by a media query', () => {
    for (const table of ['table.t.ev-reviewers', 'table.t.ev-rtests']) {
      const cell = wide(`${table} td.act`);
      expect([cell.position, cell.right, cell.background], table).toEqual(['sticky', '0', 'var(--surface)']);
      expect([wide(`${table} th.act`).position, wide(`${table} th.act`).right], table).toEqual(['sticky', '0']);
      expect(wide(table)['border-collapse'], 'separate borders move with the pinned cell').toBe('separate');
      expect(wide(`${table} td.act:empty`).background, 'a row without its action shows no pinned box').toBe('transparent');
    }
    expect(sheet.filter((r) => r.media !== null && r.selectors.some((s) => s.includes('.ev-reviewers') || s.includes('.ev-rtests')))).toEqual([]);
  });

  it('marks the pass mark on the lower-bound bar', () => {
    expect([wide('.ev-ibar-mark').position, wide('.ev-ibar-mark').width]).toEqual(['absolute', '2px']);
  });
});

describe('runs layout at every width, scoreboard layout at 375 px', () => {
  it('pins the Remove of a run row to the right edge of the run table box at every width (1280 px English included)', () => {
    const cell = wide('table.t.ev-runs td.act');
    expect([cell.position, cell.right, cell.background]).toEqual(['sticky', '0', 'var(--surface)']);
    expect([wide('table.t.ev-runs th.act').position, wide('table.t.ev-runs th.act').right]).toEqual(['sticky', '0']);
    expect(wide('table.t.ev-runs')['border-collapse'], 'separate borders move with the pinned cell').toBe('separate');
    expect(wide('table.t.ev-runs td.act:empty').background, 'a removed run shows no pinned box').toBe('transparent');
    // no media query may undo it, so the 375 px behaviour is the same rule
    expect(sheet.filter((r) => r.media !== null && r.selectors.some((s) => s.includes('.ev-runs')))).toEqual([]);
  });

  it('wraps a run variant between words, never one character per line', () => {
    expect(wide('.ev-variant')['overflow-wrap'], '`anywhere` lets the squeezed cell shrink to one character').toBe('break-word');
    expect(wide('.ev-variant')['word-break'], '`break-all` would break it per character too').toBeUndefined();
  });

  it('puts the two ranking cards side by side, one column when narrow, and lets their content shrink', () => {
    const grid = wide('.ev-rankings');
    expect(grid['grid-template-columns']).toBe('repeat(auto-fit, minmax(min(100%, 320px), 1fr))');
    expect(grid['min-width']).toBe('0');
    expect(wide('.ev-rank')['min-width']).toBe('0');
    // grid items down to a command block or a table box shrink, so only that box scrolls sideways
    for (const s of ['.ev-outcome', '.ev-commands', '.ev-commands > *', '.ev-drill']) expect(wide(s)['min-width'], s).toBe('0');
    expect(wide('.ev-cmd')['overflow-x']).toBe('auto');
  });
});

describe('cancel result line', () => {
  it('shows the app focus ring while it holds focus, at every width', () => {
    const ring = wide('.ev-outcome:focus-visible');
    expect(ring['box-shadow'], 'the shared focus token (app.css :focus-visible)').toBe('var(--focus)');
    expect(ring.outline).toBe('none');
    expect(sheet.filter((r) => r.media !== null && r.selectors.some((s) => s.includes('.ev-outcome')))).toEqual([]);
  });
});

describe('settings form at 375 px (scoring E6)', () => {
  it('lets the dry-run checkbox label wrap instead of widening the page (`.check` is nowrap app-wide)', () => {
    expect(wide('.ev-check')['white-space']).toBe('normal');
    expect(wide('.ev-check')['overflow-wrap']).toBe('anywhere');
    expect(narrow('.ev-check')).toEqual({});
  });
});

describe('proposal page at 375 px (routing R4)', () => {
  const routing = rules('../routing/routing.css');
  const rule = (selector: string) =>
    Object.assign({}, ...routing.filter((r) => r.media === null && r.selectors.includes(selector)).map((r) => r.decls));

  it('stacks the frozen Fixed and Live rankings: columns at least min(100%, 320px) wide, never undone by a media query', () => {
    expect(wide('.ev-rankings')['grid-template-columns']).toBe('repeat(auto-fit, minmax(min(100%, 320px), 1fr))');
    expect(wide('.ev-rank')['min-width']).toBe('0');
    expect(sheet.filter((r) => r.media !== null && r.selectors.some((s) => s.includes('.ev-rankings')))).toEqual([]);
  });

  it('wraps the two models, the rows and the outcome lines inside their own boxes', () => {
    expect(rule('.rt-prop-models')['flex-wrap']).toBe('wrap');
    expect(rule('.rt-prop-model')['min-width']).toBe('0');
    expect(rule('.rt-prop-row')['flex-wrap']).toBe('wrap');
    expect(rule('.rt-prop-row')['overflow-wrap']).toBe('anywhere');
    expect(wide('.ev-routing')['overflow-wrap']).toBe('anywhere');
  });
});
