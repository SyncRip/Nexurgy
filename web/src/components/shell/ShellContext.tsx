// Pages tell the shell what to show: breadcrumbs, the project the page
// belongs to (which also becomes the current project, see CurrentProject.tsx),
// and whether the top-bar project switcher applies (a page with its own scope
// picker hides it).

import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import type { Project } from '../../api/types';
import { useOptionalCurrentProject } from './CurrentProject';

export interface Crumb {
  label: string;
  to?: string;
  /** Render in mono (codes, part numbers). */
  mono?: boolean;
}

interface ShellValue {
  /** Rail width in px; driven by the drag handle and the collapse button. */
  railWidth: number;
  setRailWidth: (px: number) => void;
  /** Derived: the rail is in its compact (icons-only) layout. */
  railCollapsed: boolean;
  /** Collapse to the compact width, or restore the default. */
  setRailCollapsed: (value: boolean) => void;
  listDensity: 'comfortable' | 'compact';
  setListDensity: (value: 'comfortable' | 'compact') => void;
  crumbs: Crumb[];
  setCrumbs: (c: Crumb[]) => void;
  project: Project | null;
  setProject: (p: Project | null) => void;
  /** The top-bar project switcher is hidden while a page asks for it (useHideProjectSwitcher). */
  projectSwitcherHidden: boolean;
  /** +1 / -1: pages that currently hide the switcher. */
  hideProjectSwitcher: (delta: 1 | -1) => void;
}

const ShellContext = createContext<ShellValue | null>(null);

// Rail sizing. The compact (icons-only) layout kicks in once the width is
// dragged below the threshold; the default and compact widths match the CSS
// tokens --rail-w / --rail-w-compact so the handle and the layout agree.
export const RAIL_DEFAULT_W = 232;
export const RAIL_COMPACT_W = 64;
export const RAIL_MAX_W = 360;
const RAIL_COMPACT_AT = 140;

function savedPreference(key: string): string | null {
  try { return localStorage.getItem(key); } catch { return null; }
}

function initialRailWidth(): number {
  // Honour an explicit width if stored; otherwise fall back to the legacy
  // collapsed flag so existing users keep their choice.
  const w = Number(savedPreference('partroute.railWidth'));
  if (Number.isFinite(w) && w > 0) return Math.min(RAIL_MAX_W, Math.max(RAIL_COMPACT_W, w));
  return savedPreference('partroute.railCollapsed') === 'true' ? RAIL_COMPACT_W : RAIL_DEFAULT_W;
}

export function ShellProvider({ children }: { children: ReactNode }) {
  const [railWidth, setRailWidth] = useState(initialRailWidth);
  const [listDensity, setListDensity] = useState<'comfortable' | 'compact'>(() => savedPreference('partroute.listDensity') === 'compact' ? 'compact' : 'comfortable');
  const railCollapsed = railWidth < RAIL_COMPACT_AT;
  // The button snaps between compact and default; drag covers everything between.
  const setRailCollapsed = useCallback((value: boolean) => setRailWidth(value ? RAIL_COMPACT_W : RAIL_DEFAULT_W), []);
  useEffect(() => {
    try {
      localStorage.setItem('partroute.railWidth', String(Math.round(railWidth)));
      localStorage.setItem('partroute.railCollapsed', String(railCollapsed));
      localStorage.setItem('partroute.listDensity', listDensity);
    } catch { /* 浏览器禁用存储时，当前页面的偏好仍然有效。 */ }
  }, [railWidth, railCollapsed, listDensity]);
  const [crumbs, setCrumbs] = useState<Crumb[]>([]);
  const [project, setProject] = useState<Project | null>(null);
  const [hiders, setHiders] = useState(0);
  const hideProjectSwitcher = useCallback((delta: 1 | -1) => setHiders((n) => Math.max(0, n + delta)), []);
  const projectSwitcherHidden = hiders > 0;
  const value = useMemo(
    () => ({ crumbs, setCrumbs, project, setProject, projectSwitcherHidden, hideProjectSwitcher, railWidth, setRailWidth, railCollapsed, setRailCollapsed, listDensity, setListDensity }),
    [crumbs, project, projectSwitcherHidden, hideProjectSwitcher, railWidth, railCollapsed, setRailCollapsed, listDensity],
  );
  return <ShellContext.Provider value={value}>{children}</ShellContext.Provider>;
}

export function useShell(): ShellValue {
  const v = useContext(ShellContext);
  if (!v) throw new Error('useShell must be used inside <ShellProvider>');
  return v;
}

/** Set the breadcrumbs for the current page; cleared on unmount. */
export function useCrumbs(crumbs: Crumb[]): void {
  const { setCrumbs } = useShell();
  const key = JSON.stringify(crumbs);
  useEffect(() => {
    setCrumbs(JSON.parse(key) as Crumb[]);
  }, [key, setCrumbs]);
  useEffect(() => () => setCrumbs([]), [setCrumbs]);
}

/** Declare the project the page belongs to (null clears it on unmount); it becomes the current project. */
export function useShellProject(project: Project | null | undefined): void {
  const { setProject } = useShell();
  const setCurrent = useOptionalCurrentProject()?.setProjectId;
  useEffect(() => {
    if (project) setProject(project);
  }, [project, setProject]);
  const projectId = project?.id;
  useEffect(() => {
    if (projectId) setCurrent?.(projectId);
  }, [projectId, setCurrent]);
  useEffect(() => () => setProject(null), [setProject]);
}

/**
 * 页面自带范围入口，或本身就是全部项目列表时隐藏顶部项目切换器；卸载后恢复。
 */
export function useHideProjectSwitcher(): void {
  const { hideProjectSwitcher } = useShell();
  useEffect(() => {
    hideProjectSwitcher(1);
    return () => hideProjectSwitcher(-1);
  }, [hideProjectSwitcher]);
}
