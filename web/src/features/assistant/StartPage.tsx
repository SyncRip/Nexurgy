// Start page (design §3.3): shown when no conversation is selected. Input +
// four clear actions; the project comes from the page, or is the current
// project (shown read-only; switching happens in the top bar or the area's
// scope picker), or is picked here when there is no current project. The
// conversation is created on the first send or when a page object is added.
// 11-27-ux-first-minutes F1 / F2: the scope statement under the intro and the examples by input type under the input.

import { useId, useRef, useState } from 'react';
import { getAiScopeStatement, listAiConversations, type AiStageState } from '../../api/assistant';
import { listProjects } from '../../api/endpoints';
import type { UUID } from '../../api/types';
import { useOptionalCurrentProject } from '../../components/shell/CurrentProject';
import { ErrorNotice } from '../../components/ui/States';
import { useResource } from '../../hooks/useResource';
import { hasKey } from '../../i18n/core';
import { useI18n } from '../../i18n/I18nProvider';
import { AgentRoleBadge } from '../agent-team/AgentRole';
import { useAssistantSession } from './AssistantProvider';
import { Composer, type ComposerPrefill } from './Composer';
import { StartExamples } from './StartExamples';
import './startPage.css';

export function StartPage({ onSelect, compact }: { onSelect: (id: UUID, projectId?: UUID) => void; compact?: boolean }) {
  const { t } = useI18n();
  const session = useAssistantSession();
  const projectId = session.startProjectId;
  const currentProject = useOptionalCurrentProject();
  // A selector here would disagree with the top bar, so it exists only without a current project.
  const fixed = !!currentProject?.projectId;
  const projects = useResource((signal) => listProjects({}, { signal }), [], { enabled: !fixed });
  const selId = useId();
  const list = (projects.data ?? []).filter((p) => !p.archived_at || p.id === projectId);
  const current = list.find((p) => p.id === projectId) ?? null;
  const shown = session.project && session.project.id === projectId ? session.project : null;
  // An example fills the composer and focuses it (a new nonce each click); it never sends.
  const [prefill, setPrefill] = useState<ComposerPrefill | null>(null);
  const nonce = useRef(0);

  return (
    <div className={`as-start ${compact ? 'compact' : ''}`}>
      <div className="as-start-intro">
        <AgentRoleBadge role="manager" />
        <h2>{t('as.start.title')}</h2>
        <p>{t('as.start.body')}</p>
      </div>
      <ScopeStatement />

      <div className="as-start-project">
        {fixed ? (
          <>
            <span className="as-start-project-k">{t('as.start.project')}</span>
            {shown ? (
              <span className="as-start-project-v" title={`${shown.code} · ${shown.name}`}>
                <span className="mono">{shown.code}</span> · {shown.name}
              </span>
            ) : (
              <span className="faint small">{currentProject?.projects && !currentProject.projectsLoading ? t('as.start.projectUnknown') : t('common.loading')}</span>
            )}
          </>
        ) : (
          <>
            <label htmlFor={selId}>{t('as.start.project')}</label>
            <select id={selId} className="select sm" value={projectId ?? ''} onChange={(e) => session.setStartProjectId(e.target.value || null)} disabled={!projects.data}>
              <option value="">{projects.data ? t('as.start.pickProject') : t('common.loading')}</option>
              {list.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.code} · {p.name}
                </option>
              ))}
            </select>
            {projectId && !current && projects.data && <span className="faint small">{t('as.start.projectUnknown')}</span>}
          </>
        )}
        {session.startTaskId && <span className="faint small">{t('as.start.taskBound')}</span>}
      </div>
      {!fixed && projects.error ? <ErrorNotice error={projects.error} onRetry={projects.reload} /> : null}

      {projectId ? (
        <Composer detail={null} projectId={projectId} compact={compact} prefill={prefill} />
      ) : (
        <p className="as-ctx-warn">{t('as.start.needProject')}</p>
      )}

      {projectId && <StartExamples onPick={(text) => setPrefill({ text, nonce: ++nonce.current })} />}
      {projectId && <StartRecents key={projectId} projectId={projectId} onSelect={onSelect} />}
    </div>
  );
}

/** Where the statement's dismissal is remembered, per browser. */
export const SCOPE_DISMISSED_KEY = 'partroute.assistant.scopeStatement.dismissed';

function scopeDismissed(): boolean {
  try {
    return localStorage.getItem(SCOPE_DISMISSED_KEY) === '1';
  } catch {
    return false;
  }
}

/** F1: what the assistant builds today and what not (fixed copy, `fm.scope.*`), with this server's stages and their
 * live probe states in a closed disclosure (read when first opened). Dismissal is remembered in this browser. */
function ScopeStatement() {
  const { t } = useI18n();
  const [dismissed, setDismissed] = useState(scopeDismissed);
  const [opened, setOpened] = useState(false);
  const stages = useResource((signal) => getAiScopeStatement({ signal }), [], { enabled: opened && !dismissed });
  if (dismissed) return null;
  const dismiss = () => {
    setDismissed(true);
    try {
      localStorage.setItem(SCOPE_DISMISSED_KEY, '1');
    } catch {
      /* storage blocked: hidden until the page is opened again */
    }
  };
  const known = (key: string, fallback: string) => (hasKey(key) ? t(key) : fallback);
  const state = (s: AiStageState) => known(`fm.scope.state.${s}`, s);

  return (
    <section className="fm-scope" aria-label={t('fm.scope.label')}>
      <div className="fm-scope-lines">
        <p>{t('fm.scope.builds')}</p>
        <p>{t('fm.scope.limits')}</p>
      </div>
      <button type="button" className="btn sm ghost fm-scope-dismiss" onClick={dismiss}>{t('fm.scope.dismiss')}</button>
      <details className="fm-scope-details">
        <summary onClick={() => setOpened(true)}>{t('fm.scope.details')}</summary>
        {stages.error ? <ErrorNotice error={stages.error} onRetry={stages.reload} /> : !stages.data ? (
          <p className="faint small">{t('fm.scope.loading')}</p>
        ) : (
          <ul className="fm-scope-stages">
            {stages.data.stages.map((s) => (
              <li key={s.stage} data-stage={s.stage} data-state={s.state}>
                <span className="fm-scope-stage">{known(`fm.scope.stage.${s.stage}`, s.stage)}</span>
                <span className={`fm-scope-state st-${s.state}`}>{state(s.state)}</span>
                {Object.entries(s.formats).map(([format, st]) => (
                  <span key={format} className={`fm-scope-state st-${st}`} data-format={format}>
                    {t('fm.scope.format', { format: format.toUpperCase(), state: state(st) })}
                  </span>
                ))}
              </li>
            ))}
          </ul>
        )}
      </details>
    </section>
  );
}

/** The project's latest conversations; remounted per project, so another project's rows never show. */
function StartRecents({ projectId, onSelect }: { projectId: UUID; onSelect: (id: UUID, projectId?: UUID) => void }) {
  const { t, fmt } = useI18n();
  const { listRevision } = useAssistantSession();
  const recent = useResource((signal) => listAiConversations({ project_id: projectId, archived: 'false', limit: 5 }, { signal }), [projectId, listRevision]);
  const rows = recent.data?.filter((c) => c.project.id === projectId) ?? [];
  if (!rows.length) return null;
  return (
    <section className="as-recent" aria-label={t('as.start.recent')}>
      <h3>{t('as.start.recent')}</h3>
      <ul>
        {rows.map((c) => (
          <li key={c.id}>
            <button type="button" className="as-switch-item" onClick={() => onSelect(c.id, c.project.id)}>
              <span className="as-switch-item-t">{c.title || t('as.session.untitled')}</span>
              <span className="as-switch-item-s">
                {c.task ? `${c.task.title} · ` : ''}
                {fmt.relative(c.last_activity_at)}
                {c.active_operations > 0 ? ` · ${t('as.session.active', { n: c.active_operations })}` : ''}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
