import './todos.css';
import { Bell, ArrowRight, RefreshCw } from 'lucide-react';
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { isAbortError } from '../../api/client';
import { listTodos, todoHref, type TodoItem, type TodosOut } from '../../api/todos';
import { useUser } from '../../auth/AuthProvider';
import { Chip } from '../../components/ui/Badges';
import { Popover } from '../../components/ui/Popover';
import { EmptyState, ErrorNotice, SkeletonRows } from '../../components/ui/States';
import { useI18n } from '../../i18n/I18nProvider';
import { onApprovalsChanged } from '../approvals/meta';
import { useAssistant } from '../assistant/AssistantProvider';
import { useEvalLabels } from '../evaluation/labels';
import { onTodosChanged } from './events';
import { singleFlight } from './singleFlight';

interface TodosState { data?: TodosOut; items: TodoItem[]; error: unknown; loading: boolean; moreBusy: boolean; reload: () => void; more: () => void }
const Context = createContext<TodosState | null>(null);
// /todos is read one request at a time (singleFlight). A visible tab polls every POLL_MS;
// a hidden one reads at most every BACKGROUND_POLL_MS, whatever asks. Assistant, approval
// and todo events reload once, EVENT_QUIET_MS after the last of a burst.
const POLL_MS = 15_000;
const BACKGROUND_POLL_MS = 60_000;
const EVENT_QUIET_MS = 2_000;

export function TodosProvider({ children }: { children: ReactNode }) {
  const { id } = useUser();
  const { onOperationEvent } = useAssistant();
  const location = useLocation();
  const [data, setData] = useState<TodosOut>();
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [pages, setPages] = useState<TodoItem[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [moreBusy, setMoreBusy] = useState(false);
  const [moreError, setMoreError] = useState<unknown>(null);
  const generation = useRef(0);
  const flight = useRef<ReturnType<typeof singleFlight>>(null);
  useEffect(() => {
    const f = (flight.current = singleFlight(async (signal) => {
      generation.current += 1; setCursor(null); setLoading(true);
      try { const next = await listTodos({}, { signal }); if (!signal.aborted) { setData(next); setError(null); } }
      catch (e) { if (!signal.aborted && !isAbortError(e)) setError(e); }
      finally { if (!signal.aborted) setLoading(false); }
    }));
    return () => f.dispose();
  }, [id]);
  const reload = useCallback(() => { flight.current?.request(); }, []);
  const refresh = useCallback(() => {
    const f = flight.current;
    if (f && (!document.hidden || Date.now() - f.startedAt >= BACKGROUND_POLL_MS)) f.request();
  }, []);
  useEffect(() => { generation.current += 1; setPages([]); setCursor(data?.next_cursor ?? null); setMoreError(null); }, [data]);
  useEffect(refresh, [id, location.pathname, refresh]); // first read per user, then one per route change
  useEffect(() => {
    let quiet = 0;
    const soon = () => { clearTimeout(quiet); quiet = window.setTimeout(refresh, EVENT_QUIET_MS); };
    const timer = window.setInterval(refresh, POLL_MS);
    const off = onApprovalsChanged(soon);
    const op = onOperationEvent(soon);
    const offTodos = onTodosChanged(soon);
    document.addEventListener('visibilitychange', refresh);
    return () => { clearTimeout(quiet); clearInterval(timer); off(); op(); offTodos(); document.removeEventListener('visibilitychange', refresh); };
  }, [refresh, onOperationEvent]);
  const more = () => {
    if (!cursor || moreBusy) return;
    const gen = generation.current;
    flight.current?.run(async (signal) => {
      setMoreBusy(true); setMoreError(null);
      try {
        const next = await listTodos({ cursor }, { signal });
        if (gen === generation.current) { setPages((old) => [...old, ...next.items]); setCursor(next.next_cursor); }
      } catch (e) { if (!signal.aborted && gen === generation.current) setMoreError(e); }
      finally { setMoreBusy(false); }
    });
  };
  const items = [...(data?.items ?? []), ...pages];
  return <Context.Provider value={{ data: data ? { ...data, next_cursor: cursor } : undefined, items, error: moreError ?? error, loading, reload, moreBusy, more }}>{children}</Context.Provider>;
}

export function useTodos() { const value = useContext(Context); if (!value) throw new Error('TodosProvider is required'); return value; }

export function TodoList({ compact = false, onOpen }: { compact?: boolean; onOpen?: () => void }) {
  const { t, tn, fmt } = useI18n();
  const evalLabels = useEvalLabels();
  const state = useTodos();
  // An `evaluation_mark` item's title and reason are the server's fixed English words: shown in the reader's language,
  // with the number of comparisons waiting; so are a `routing_proposal`'s (by its type, naming no model). Every other
  // source keeps the server's text.
  const words = (item: TodoItem) => (item.source === 'evaluation_mark'
    ? { title: t('eval.cmp.title'), summary: tn('core.todo.evaluation_mark.waiting', item.reason.count) }
    : item.source === 'routing_proposal'
      ? { title: t('core.todo.routing_proposal.title'), summary: t(item.reason.code === 'return' ? 'core.todo.routing_proposal.return' : 'core.todo.routing_proposal.change') }
      : { title: item.title, summary: item.reason.summary });
  // Where the item belongs: the project's code and the object; an item of no project (a routing proposal) names its kind.
  const where = (item: TodoItem) => (item.project
    ? `${item.project.code} · ${item.object.label}${item.version?.label ? ` · ${item.version.label}` : ''}`
    : item.object.type === 'routing_kind' ? evalLabels.taskKind(item.object.id) : item.object.label);
  return <div className="stack-sm">
    <div className="row"><strong>{state.data ? t('core.todo.total', { n: state.data.total }) : t('core.todo.title')}</strong><span className="grow" /><button className="btn ghost icon sm" aria-label={t('status.refresh')} disabled={state.loading} onClick={state.reload}><RefreshCw className={state.loading ? 'spin-icon' : ''} /></button></div>
    <ErrorNotice error={state.error} onRetry={state.reload} />
    {!state.data && !state.error ? <SkeletonRows rows={3} /> : state.data && !state.items.length ? <EmptyState compact title={t('core.todo.empty')} body={t('core.todo.emptyBody')} /> : <ul className="wb-todo">{(compact ? state.items.slice(0, 8) : state.items).map((item) => {
      const href = todoHref(item);
      const { title, summary } = words(item);
      return <li key={item.key}>{href ? <Link className="wb-todo-row" to={href} onClick={onOpen}><span className="wb-todo-main"><span className="strong">{title}</span><span className="small faint">{where(item)}</span><span className="small">{summary}</span><span className="small faint">{fmt.relative(item.created_at)}</span></span><span><Chip tone="pending">{t(`core.todo.${item.source}`)}</Chip><ArrowRight aria-label={t('core.todo.open')} /></span></Link> : <p>{title} · {t('core.focus.missing')}</p>}</li>;
    })}</ul>}
    {!compact && state.data?.next_cursor && <button className="btn sm" disabled={state.moreBusy} onClick={state.more}>{t(state.moreBusy ? 'common.loading' : 'core.todo.more')}</button>}
    {compact && <Link to="/home" onClick={onOpen}>{t('core.todo.title')} <ArrowRight className="inline-ico" /></Link>}
  </div>;
}

export function TodoCard({ description }: { description?: string }) { const { t } = useI18n(); return <section className="panel wb-card"><header className="wb-todo-heading"><h2>{t('core.todo.title')}</h2>{description && <p>{description}</p>}</header><TodoList /></section>; }
export function TodoBell() {
  const { t } = useI18n();
  const state = useTodos();
  return <Popover label={t('core.todo.title')} trigger={<><Bell />{state.data && state.data.total > 0 && <span className="badge">{state.data.total}</span>}</>} triggerClassName="btn ghost icon" align="end">{(close) => <div className="todo-popover"><TodoList compact onOpen={close} /></div>}</Popover>;
}
