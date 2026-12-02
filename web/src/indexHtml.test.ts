// AC22 (task 11-26 AI assembly P0, part E): the fonts are self-hosted. index.html loads nothing from another origin
// (no <link> or <script> to http(s):// or //); IBM Plex Sans / Mono come from @fontsource imports in main.tsx, where
// vite fingerprints the woff2 files; Chinese text uses the system CJK fonts listed in --font-sans.
// @ts-expect-error no @types/node in this browser-only project (as drafting/recognition.test.ts)
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const read = (file: string): string => readFileSync(new URL(file, import.meta.url), 'utf8') as string;

/** Every URL a <link href> or <script src> of the page names (comments dropped). */
function loaded(html: string): string[] {
  const page = html.replace(/<!--[\s\S]*?-->/g, '');
  const urls: string[] = [];
  for (const [tag] of page.matchAll(/<(?:link|script)\b[^>]*>/gi)) {
    for (const m of tag.matchAll(/\b(?:href|src)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/gi)) urls.push(m[1] ?? m[2] ?? m[3]);
  }
  return urls;
}

describe('self-hosted fonts', () => {
  it('index.html names no external origin in a <link> or <script>', () => {
    const urls = loaded(read('../index.html'));
    expect(urls).toContain('/src/main.tsx'); // the reader sees the page's tags
    expect(urls.filter((u) => /^\s*(?:[a-z][a-z0-9+.-]*:)?\/\//i.test(u) && !u.trim().startsWith('data:'))).toEqual([]);
    expect(read('../index.html')).not.toMatch(/fonts\.(?:googleapis|gstatic)\.com/);
  });

  it('the reader catches an external stylesheet, preconnect and script', () => {
    const html = '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin /><link href=//cdn.example/x.css rel=stylesheet>'
      + "<script src='http://cdn.example/a.js'></script><link rel=\"icon\" href=\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg'%3E\" />";
    expect(loaded(html).filter((u) => /^\s*(?:[a-z][a-z0-9+.-]*:)?\/\//i.test(u))).toEqual(
      ['https://fonts.gstatic.com', '//cdn.example/x.css', 'http://cdn.example/a.js']);
  });

  it('IBM Plex Sans 400-700 and Mono 400-600 are imported from @fontsource; no Noto Sans SC', () => {
    const imports = [...read('./main.tsx').matchAll(/^import '(@fontsource\/[^']+)';/gm)].map((m) => m[1]);
    expect(imports).toEqual([
      '@fontsource/ibm-plex-sans/400.css', '@fontsource/ibm-plex-sans/500.css', '@fontsource/ibm-plex-sans/600.css',
      '@fontsource/ibm-plex-sans/700.css', '@fontsource/ibm-plex-mono/400.css', '@fontsource/ibm-plex-mono/500.css',
      '@fontsource/ibm-plex-mono/600.css',
    ]);
    const tokens = read('./styles/tokens.css');
    expect(tokens).toMatch(/--font-sans: 'IBM Plex Sans', 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', system-ui/);
    expect(tokens).not.toContain('Noto Sans SC');
  });
});
