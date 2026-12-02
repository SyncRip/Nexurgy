import { useState } from 'react';
import { useFeature } from '../../api/capabilities';
import { getProject,updateProject } from '../../api/endpoints';
import type { ProjectPatch } from '../../api/types';
import { projectCapabilities } from '../../auth/permissions';
import { useCurrentProject } from '../../components/shell/CurrentProject';
import { EmptyState,ErrorNotice,SkeletonRows } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { useI18n } from '../../i18n/I18nProvider';
import { MembersTab } from '../../pages/project/MembersTab';
import { AutoColorSwitch } from '../appearance/AutoColorSwitch';
import { CadToolSettings } from '../engines/CadToolSettings';
import { DefaultTurboSwitch } from '../turbo/ProjectPolicy';

export function ProjectSettings() {
  const { t } = useI18n();
  const current = useCurrentProject();
  const res = useResource((signal) => getProject(current.projectId!, { signal }), [current.projectId], { enabled: !!current.projectId });
  const project = res.data?.id === current.projectId ? res.data : undefined;
  const caps = projectCapabilities(project);
  // Rolled back: the automatic-coloring setting has nothing to apply to, so it is not offered.
  const appearanceWrites = useFeature('appearance');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const change = async (patch: Omit<ProjectPatch, 'expected_version'>) => {
    if (!project || !caps.manage || project.version == null) return;
    setBusy(true); setError(null);
    try { res.setData(await updateProject(project.id, { ...patch, expected_version: project.version })); current.reloadProjects(); }
    catch (e) { setError(e); res.reload(); }
    finally { setBusy(false); }
  };
  if (!current.projectId) return <EmptyState title={t('core.settings.project')} body={t('area.noProject.body')} />;
  if (!project) return <><ErrorNotice error={res.error} onRetry={res.reload} />{!res.error && <SkeletonRows rows={3} />}</>;
  return <div className="stack"><section className="panel"><div className="panel-h"><h2>{project.code} · {project.name}</h2></div><div className="panel-b stack">
    <DefaultTurboSwitch checked={project.default_execution_policy === 'turbo'} onChange={(on) => void change({ default_execution_policy: on ? 'turbo' : 'standard' })} disabled={!caps.manage || busy || project.version == null} />
    {project.cad_tools && (
      <CadToolSettings value={project.cad_tools} onChange={(cad_tools) => void change({ cad_tools })} disabled={!caps.manage || busy || project.version == null} />
    )}
    {project.auto_color !== undefined && appearanceWrites && (
      <AutoColorSwitch value={project.auto_color} effective={project.auto_color_effective ?? true} onChange={(on) => void change({ auto_color: on })} disabled={!caps.manage || busy || project.version == null} />
    )}
    <p className="faint small">{t('core.settings.policyHint')}</p><ErrorNotice error={error} />
  </div></section><MembersTab project={project} caps={caps} reloadProject={res.reload} /></div>;
}
