// RunCanvas wheel behaviour: only a host inside a scrolling page (pageScroll) lets the plain wheel scroll the page;
// every other host keeps React Flow's wheel zoom and scroll prevention. The minimap has its own wheel zoom, so a
// scrolling page and the narrow work panel render none.

import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { WorkflowRun } from '../../../api/types';
import { I18nProvider } from '../../../i18n/I18nProvider';
import { ThemeProvider } from '../../../prefs/ThemeProvider';
import type { Lookups } from '../lookups';
import { RunCanvas } from './RunCanvas';

const flow = vi.hoisted(() => ({ props: [] as Record<string, unknown>[], minimaps: 0 }));
afterEach(() => {
  flow.props = [];
  flow.minimaps = 0;
});

vi.mock('@xyflow/react', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ReactFlow: (p: Record<string, unknown> & { children?: ReactNode }) => {
    flow.props.push(p);
    return <>{p.children}</>;
  },
  Background: () => null,
  Controls: () => null,
  MiniMap: () => {
    flow.minimaps += 1;
    return null;
  },
}));

const RUN = {
  id: 'run-1',
  graph: { nodes: [], edges: [], groups: [] },
  nodes: [],
} as unknown as WorkflowRun;
const LOOKUPS: Lookups = {
  files: [], filesError: null, reloadFiles: () => {},
  modelConfigs: [], modelConfigsError: null,
  fileVersion: () => undefined, modelConfig: () => undefined,
};

function flowProps(extra: { pageScroll?: boolean; compact?: boolean }) {
  renderToStaticMarkup(
    <I18nProvider>
      <ThemeProvider>
        <RunCanvas run={RUN} defs={new Map()} lookups={LOOKUPS} selected={null} onSelect={() => {}} {...extra} />
      </ThemeProvider>
    </I18nProvider>,
  );
  expect(flow.props).toHaveLength(1);
  return flow.props[0];
}

describe('RunCanvas wheel behaviour', () => {
  it('lets the plain wheel scroll the page when the canvas sits in a scrolling page; pinch zoom stays on', () => {
    const p = flowProps({ pageScroll: true });
    expect(p.zoomOnScroll).toBe(false);
    expect(p.preventScrolling).toBe(false);
    expect(p.zoomOnPinch ?? true).toBe(true);
  });

  it('keeps wheel zoom for the other hosts', () => {
    for (const extra of [{}, { compact: true }]) {
      flow.props = [];
      const p = flowProps(extra);
      expect(p.zoomOnScroll ?? true).toBe(true);
      expect(p.preventScrolling ?? true).toBe(true);
    }
  });

  it('renders no minimap in a scrolling page, whose wheel would otherwise zoom the canvas', () => {
    flowProps({ pageScroll: true });
    expect(flow.minimaps).toBe(0);
  });

  it('keeps the minimap for a full canvas, and none in the narrow work panel', () => {
    flowProps({});
    expect(flow.minimaps).toBe(1);
    flow.props = [];
    flow.minimaps = 0;
    flowProps({ compact: true });
    expect(flow.minimaps).toBe(0);
  });
});
