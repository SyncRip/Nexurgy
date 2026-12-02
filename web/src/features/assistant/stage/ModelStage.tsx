// The model stage (task 11-05-model-stage-layout, parent design §6): while a model, surface or assembly of the
// conversation is generated, the 3D view is the main area, the chat is docked at the side (AssistantPanel keeps it
// mounted) and the timeline runs along the bottom. A model request shows the preview of each race member, review, heal
// and diagnosis (findings highlight their faces / edges through the viewer's selection layer) and replays after the
// run; an assembly lists its part rows beside the view and shows each part as it is saved, then the saved assembly in
// the interactive assembly viewer, with 拆解视图 (task 11-27-ux-first-minutes,
// .trellis/spec/frontend/assistant-first-minutes.md) and, beside it, the design's parameter panel
// (assistant-first-minutes-design.md). Lazy: three.js is its own chunk.

import '../../part/workspace.css';
import '../../assembly/assembly.css';
import { Box, MessageSquare, PanelRightClose, PanelRightOpen } from 'lucide-react';
import { useMemo, useState } from 'react';
import { getScene } from '../../../api/assemblies';
import { AI_TERMINAL, type AiConversationDetail, type AiOperation } from '../../../api/assistant';
import type { Finding } from '../../../api/cadTools';
import type { RunProgress } from '../../../api/progress';
import { isApiError } from '../../../api/client';
import { getRevision } from '../../../api/endpoints';
import type { UUID } from '../../../api/types';
import { Chip } from '../../../components/ui/Badges';
import { useResource } from '../../../hooks/useResource';
import { useI18n } from '../../../i18n/I18nProvider';
import type { ToolMode } from '../../../three/viewer';
import { useAssemblyAppearance } from '../../appearance/hooks';
import { AssemblyViewport } from '../../assembly/AssemblyViewport';
import { conformScope } from '../../cad/ResultState';
import { findingLabel } from '../../engines/labels';
import { useOperationEngine } from '../../engines/useOperationEngine';
import { useRevisionMesh } from '../../part/model/hooks';
import { Viewport } from '../../part/model/Viewport';
import { useRunProgress } from '../../progress/useRunProgress';
import { useServerNow } from '../../progress/useServerNow';
import { conversationRunning, currentDesign } from '../DesignAfterBuild';
import { ParameterPanel } from '../ParameterPanel';
import { assemblyEvents, engineEvents, findingSelection, LANES, shownPreview, type StageEvent } from './events';
import { PartList } from './PartList';
import { partRows, type PartRow } from './partRows';
import { eventText, StageTimeline, useReplay } from './StageTimeline';
import { useStagePreview } from './useStagePreview';

const NO_MARKERS = { points: [] };
const NONE: number[] = [];
const NO_KEYS: ReadonlySet<string> = new Set();
const TOP_FINDINGS = 12;

export interface ModelStageProps {
  op: AiOperation;
  chatOpen: boolean;
  onToggleChat: () => void;
  onClose: () => void;
  auto: boolean;
  onAuto: (on: boolean) => void;
  /** The conversation (11-27-ux-first-minutes E: the parameter panel beside an assembly); absent: no panel. */
  detail?: AiConversationDetail | null;
}

export default function ModelStage({ op, chatOpen, onToggleChat, onClose, auto, onAuto, detail = null }: ModelStageProps) {
  const { t } = useI18n();
  const running = !AI_TERMINAL.has(op.status);
  const title = op.part ? [op.part.number, op.part.name].filter(Boolean).join(' · ') : t(`as.kind.${op.kind}`);
  return (
    <section className={`ms${op.kind === 'assembly_create' ? ' ms-asm-stage' : ''}`} aria-label={t('ms.title')} data-op-id={op.id}>
      <header className="ms-head">
        <Box aria-hidden className="ms-head-ico" />
        <div className="ms-head-titles">
          <h2 className="ms-head-title">{t('ms.title')}</h2>
          <span className="ellip small faint" title={title}>{title}</span>
        </div>
        <Chip tone={running ? 'pending' : op.status === 'succeeded' ? 'ok' : op.status === 'failed' ? 'err' : 'warn'}>
          {t(`as.status.${op.status}`)}
        </Chip>
        <label className="ms-auto small" title={t('ms.autoHint')}>
          <input type="checkbox" checked={auto} onChange={(e) => onAuto(e.target.checked)} /> <span>{t('ms.auto')}</span>
        </label>
        <button type="button" className="btn sm ghost icon ms-chat-toggle" onClick={onToggleChat} aria-pressed={chatOpen}
          aria-label={t(chatOpen ? 'ms.chat.hide' : 'ms.chat.show')} title={t(chatOpen ? 'ms.chat.hide' : 'ms.chat.show')}>
          {chatOpen ? <PanelRightClose /> : <PanelRightOpen />}
        </button>
        <button type="button" className="btn sm primary ms-back" onClick={onClose} aria-label={t('ms.back')}>
          <MessageSquare aria-hidden /> <span>{t('ms.back')}</span>
        </button>
      </header>
      {/* keyed by operation: another request on stage starts from its own live frame, never this one's replay state */}
      {op.kind === 'assembly_create' ? <AssemblyStage key={op.id} op={op} running={running} detail={detail} /> : <EngineStage key={op.id} op={op} running={running} />}
    </section>
  );
}

function EngineStage({ op, running }: { op: AiOperation; running: boolean }) {
  const { t } = useI18n();
  const { record } = useOperationEngine(op);
  const saved = op.result?.cad_result ?? null;
  const scope = conformScope(op.result_state);
  const events = useMemo(() => engineEvents(record, saved, scope), [record, saved, scope]);
  const replay = useReplay(events.map((e) => e.key));
  const ev = events[replay.index] ?? null;
  const shown = shownPreview(events, replay.index);
  const preview = useStagePreview(op.id, shown?.ref ?? null);
  const [mode, setMode] = useState<ToolMode>('select');
  const [picked, setPicked] = useState<string | null>(null);
  const findings = ev?.kind === 'diagnosis' && shown?.own ? ev.findings : [];
  const finding = findings.find((f) => f.id === picked) ?? findings.find((f) => findingSelection(f)) ?? null;
  const selection = useMemo(() => findingSelection(finding), [finding]);
  const own = ev?.preview;
  const note = preview.error ? t(`ms.pv.${preview.error}`)
    : own && own.status !== 'ready' && own.status !== 'coarse' ? t(`ms.pv.${own.status}`)
      : shown && !shown.own ? t('ms.pv.earlier') : null;
  return (
    <>
      <div className="ms-view">
        <Viewport mesh={preview.doc} glb={null} fitToken={op.id} mode={mode} onModeChange={setMode} selection={selection}
          candidates={NONE} markers={NO_MARKERS} onPick={() => {}} loading={preview.loading} dimmed={!!shown && !shown.own}
          status={note ? <span className="chip warn ms-note">{note}</span> : undefined}
          empty={events.length ? t('ms.pv.none') : t(running ? 'ms.tl.waiting' : 'ms.tl.none')} />
      </div>
      <StageTimeline events={events} lanes={LANES} replay={replay} running={running}>
        {ev && <EventDetail ev={ev} findings={findings} finding={finding} onFinding={setPicked} />}
      </StageTimeline>
    </>
  );
}

function EventDetail({ ev, findings, finding, onFinding }: {
  ev: StageEvent;
  findings: Finding[];
  finding: Finding | null;
  onFinding: (id: string) => void;
}) {
  const { t, tn } = useI18n();
  return (
    <div className="ms-detail" aria-live="polite">
      <p className="small">{eventText(t, ev)}</p>
      {ev.kind === 'diagnosis' && findings.length > 0 && (
        <ul className="ms-findings" aria-label={t('ms.find.title')}>
          {findings.slice(0, TOP_FINDINGS).map((f) => {
            const faces = f.entities.face?.length ?? 0;
            const edges = f.entities.edge?.length ?? 0;
            const can = faces + edges > 0;
            return (
              <li key={f.id}>
                <button type="button" className={`ms-finding ${finding?.id === f.id ? 'on' : ''}`} disabled={!can}
                  aria-pressed={finding?.id === f.id} onClick={() => onFinding(f.id)}>
                  <b>{findingLabel(t, f.kind)}</b>
                  {f.op && <span className="faint"> · {t('ct.atOp', { op: f.op })}</span>}
                  {can && <span className="faint"> · {t('ms.find.entities', { faces, edges })}</span>}
                  {f.detail && <span className="faint ms-finding-detail"> · {f.detail}</span>}
                </button>
              </li>
            );
          })}
          {findings.length > TOP_FINDINGS && <li className="faint small">{tn('ct.diag.more', findings.length - TOP_FINDINGS)}</li>}
        </ul>
      )}
    </div>
  );
}

/** An assembly request: the part rows on the left (stacked above the view at ≤ 720 px; a built row shows its part), the
 * part or the saved assembly in the view, each saved part and the assembly on the timeline; and, when the request's
 * root adopted the conversation's current design with editable parameters, the parameter panel on the right
 * (11-27-ux-first-minutes E: the same panel as the chat's, a sheet at ≤ 720 px; `detail` absent: none). */
function AssemblyStage({ op, running, detail }: { op: AiOperation; running: boolean; detail: AiConversationDetail | null }) {
  const { t } = useI18n();
  const { progress } = useRunProgress(op.run?.id, { active: running, followResults: true });
  const events = useMemo(() => assemblyEvents(op, progress), [op, progress]);
  const replay = useReplay(events.map((e) => e.key));
  const ev = events[replay.index] ?? null;
  const listed = useMemo(() => partRows(null, progress, 0).total > 0, [progress]);
  const root = detail?.operations.find((o) => o.id === op.request.root_op_id) ?? null;
  const design = root && detail ? currentDesign(root, detail.operations) : null;
  // only with rows: a design without an editable parameter says so at journey level, not in a column of its own
  const panel = design?.parameters?.length && root && detail ? { root, design, detail } : null;
  const openPart = (row: PartRow) => {
    const i = events.findIndex((e) => e.kind === 'part' && e.revisionId === row.revisionId);
    if (i >= 0) replay.select(i);
  };
  return (
    <>
      <div className={`ms-asm${listed ? '' : ' ms-asm-solo'}${panel ? ' ms-asm-params' : ''}`}>
        {listed && <StageParts progress={progress} running={running} selected={ev?.kind === 'part' ? ev.revisionId : null} onSelect={openPart} />}
        <div className="ms-view">
          {ev?.kind === 'assembly'
            ? <AssemblyView key={ev.revisionId} revisionId={ev.revisionId} />
            : <PartView revisionId={ev?.kind === 'part' ? ev.revisionId : null} empty={t(running ? 'ms.tl.waiting' : 'ms.tl.none')} />}
        </div>
        {panel && (
          <aside className="ms-params" aria-label={t('fm.param.title')}>
            <ParameterPanel key={panel.design.ref.version_id} op={panel.root} plan={panel.design} operations={panel.detail.operations}
              running={conversationRunning(panel.detail.operations)} archived={panel.detail.conversation.archived} placement="stage" />
          </aside>
        )}
      </div>
      <StageTimeline events={events} lanes={['saved']} replay={replay} running={running}>
        {ev && <div className="ms-detail"><p className="small">{eventText(t, ev)}</p></div>}
      </StageTimeline>
    </>
  );
}

/** The part rows beside the view; only this list ticks (the modelling time) while the request runs, never the 3D view. */
function StageParts({ progress, running, selected, onSelect }: {
  progress: RunProgress | null;
  running: boolean;
  selected: string | null;
  onSelect: (row: PartRow) => void;
}) {
  const { t } = useI18n();
  const now = useServerNow(running);
  const parts = partRows(null, progress, now);
  return (
    <aside className="ms-parts" aria-label={t('ms.parts.title')}>
      <p className="ms-parts-head small">{t('fm.parts.count', { done: parts.done, total: parts.total })} · {t(`fm.parts.phase.${parts.phase}`)}</p>
      <PartList rows={parts.rows} selected={selected} onSelect={onSelect} label={t('ms.parts.title')} />
    </aside>
  );
}

/** The saved assembly, interactive (rotate, pick, 拆解视图): exactly this revision's scene and saved colors. The viewer
 * releases its WebGL context on unmount (phones allow only a few). */
function AssemblyView({ revisionId }: { revisionId: UUID }) {
  const { t } = useI18n();
  const scene = useResource((signal) => getScene(revisionId, { signal }), [revisionId]);
  const look = useAssemblyAppearance(revisionId);
  const [selected, setSelected] = useState<string | null>(null);
  const error = scene.error;
  return (
    <div className="ms-assembly">
      <AssemblyViewport scene={scene.data?.revision_id === revisionId ? scene.data : undefined} appearance={look.shown}
        selected={selected} hidden={NO_KEYS} isolated={null} onPick={setSelected} />
      {!!error && <span className="chip warn ms-note ms-assembly-error" role="status">{t('core.result.assemblyFailed', {
        reason: isApiError(error) ? `${error.code}${error.status ? ` · HTTP ${error.status}` : ''}` : String((error as Error).message ?? error) })}</span>}
    </div>
  );
}

function PartView({ revisionId, empty }: { revisionId: UUID | null; empty: string }) {
  const rev = useResource((signal) => getRevision(revisionId!, { signal }), [revisionId], { enabled: !!revisionId });
  const mesh = useRevisionMesh(revisionId && rev.data?.id === revisionId ? rev.data : null);
  const [mode, setMode] = useState<ToolMode>('select');
  return (
    <Viewport mesh={mesh.doc} glb={mesh.glb} fitToken={revisionId ?? ''} mode={mode} onModeChange={setMode} selection={null}
      candidates={NONE} markers={NO_MARKERS} onPick={() => {}} loading={!!revisionId && (rev.loading || mesh.loading)} empty={empty} />
  );
}
