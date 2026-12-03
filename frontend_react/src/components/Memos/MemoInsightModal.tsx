import {useEffect, useId, useMemo, useState, type KeyboardEvent} from 'react';
import {createPortal} from 'react-dom';
import {ArrowLeft, ArrowUpRight, History, Trash2, X} from 'lucide-react';
import {useEscapeDismissal} from '../../hooks/useEscapeDismissal';
import {useInsightPreview, useMemoInsight} from '../../hooks/useMemoInsight';
import type {InsightScope} from '../../types/api/memoInsight';
import {MemoInsightScope, type InsightPeriod} from './MemoInsightScope';
import {MemoInsightResult} from './MemoInsightResult';
import {insightSchemes, schemeIds} from './insightSchemes';

function localDate(date: Date) {
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}

interface Props {
    initialTag: string;
    tags: string[];
    onClose: () => void;
    onSource: (id: string) => void;
}

export default function MemoInsightModal({initialTag, tags, onClose, onSource}: Props) {
    const titleId = useId();
    const [period, setPeriod] = useState<InsightPeriod>('90');
    const [start, setStart] = useState('');
    const [end, setEnd] = useState('');
    const [selectedTags, setSelectedTags] = useState(initialTag ? [initialTag] : []);
    const [showHistory, setShowHistory] = useState(false);
    const [confirmDelete, setConfirmDelete] = useState(false);
    const insight = useMemoInsight();
    const {detail, busy} = insight;
    const active = detail?.status === 'running' || detail?.status === 'pending';
    const scope = useMemo<InsightScope | null>(() => {
        const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
        if (period === 'custom') {
            return !start || !end || start > end ? null : {startDate: start, endDate: end, tags: selectedTags, timeZone};
        }
        if (period === 'all') return {tags: selectedTags, timeZone};
        const today = new Date();
        const from = new Date(today);
        from.setDate(today.getDate() - Number(period) + 1);
        return {startDate: localDate(from), endDate: localDate(today), tags: selectedTags, timeZone};
    }, [period, start, end, selectedTags]);
    const {data, error, retry} = useInsightPreview(detail || showHistory ? null : scope);

    useEscapeDismissal(true, onClose);
    useEffect(() => {
        const previous = document.activeElement;
        document.getElementById(titleId)?.focus();
        return () => {if (previous instanceof HTMLElement && previous.isConnected) previous.focus();};
    }, [titleId]);

    function keepFocus(event: KeyboardEvent<HTMLElement>) {
        if (event.key !== 'Tab') return;
        const controls = [...event.currentTarget.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled)')];
        if (!controls.length) return;
        const first = controls[0], last = controls[controls.length - 1];
        if ((event.shiftKey && (document.activeElement === first || document.activeElement?.id === titleId))
            || (!event.shiftKey && document.activeElement === last)) {
            event.preventDefault();
            (event.shiftKey ? last : first).focus();
        }
    }

    function back() {
        setConfirmDelete(false);
        if (showHistory) {
            setShowHistory(false);
        } else {
            insight.clear();
        }
    }

    return createPortal(
        <div data-modal-scroll-lock className="fixed inset-0 z-[115] flex items-center justify-center bg-slate-950/45 p-2 sm:p-5"
             onClick={event => {if (event.target === event.currentTarget) onClose();}}>
            <section data-ui role="dialog" aria-modal="true" aria-labelledby={titleId} onKeyDown={keepFocus}
                     className="flex max-h-[calc(100dvh-1rem)] w-full max-w-3xl flex-col overflow-hidden rounded-2xl bg-white shadow-xl sm:max-h-[calc(100dvh-2.5rem)]">
                <header className="flex shrink-0 items-center gap-2 border-b border-slate-200 px-4 py-3 sm:px-6">
                    {(showHistory || (detail && !active)) && (
                        <button type="button" aria-label="返回" disabled={busy} onClick={back} className="grid size-10 shrink-0 place-items-center rounded-lg hover:bg-slate-100"><ArrowLeft className="size-4"/></button>
                    )}
                    <h2 id={titleId} tabIndex={-1} className="min-w-0 flex-1 whitespace-nowrap text-lg font-semibold text-slate-950 outline-none">
                        {showHistory ? '历史洞察' : 'AI 洞察'}
                    </h2>
                    {!showHistory && (
                        <button type="button" disabled={busy} onClick={() => {setShowHistory(true); insight.refreshHistory();}}
                                className="flex min-h-10 shrink-0 items-center gap-1.5 rounded-lg px-2 text-sm font-medium text-slate-700 hover:bg-slate-100">
                            <History className="size-4"/>历史洞察
                        </button>
                    )}
                    <button type="button" aria-label="关闭 AI 洞察" onClick={onClose} className="grid size-10 shrink-0 place-items-center rounded-lg text-slate-600 hover:bg-slate-100">
                        <X className="size-5"/>
                    </button>
                </header>
                <div className="scrollbar-hide min-h-0 overflow-y-auto bg-slate-50 px-4 py-4 sm:px-6 sm:py-5">
                    {insight.error && <p role="alert" className="mb-3 text-sm text-red-700">{insight.error}</p>}
                    {showHistory ? (
                        <div className="space-y-3">
                            {active && <button type="button" onClick={() => setShowHistory(false)} className="text-sm font-semibold text-orange-800 hover:underline">查看正在生成的洞察</button>}
                            {insight.historyError ? (
                                <p role="alert" className="text-sm text-slate-700">{insight.historyError} <button type="button" className="font-semibold text-orange-800" onClick={insight.refreshHistory}>重试</button></p>
                            ) : !insight.history ? (
                                <p role="status" className="text-sm text-slate-600">正在读取历史洞察…</p>
                            ) : insight.history.reports.length === 0 ? (
                                <p className="rounded-2xl border border-slate-200 bg-white p-5 text-sm text-slate-600">还没有已完成的洞察。</p>
                            ) : insight.history.reports.map(report => (
                                <button key={report.id} type="button" disabled={busy || active} onClick={async () => {
                                    await insight.open(report.id);
                                    setShowHistory(false);
                                }} className="flex w-full items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white px-4 py-3 text-left hover:border-orange-300 disabled:opacity-60">
                                    <span className="min-w-0">
                                        <span className="block break-words font-semibold text-slate-900">{report.title}</span>
                                        <span className="mt-1 block text-xs text-slate-600">{insightSchemes[report.scheme].label} · {new Date(report.createdAt).toLocaleDateString()} · {report.noteCount} 条</span>
                                    </span>
                                    <ArrowUpRight className="size-4 shrink-0 text-slate-500"/>
                                </button>
                            ))}
                        </div>
                    ) : detail ? (
                        <>
                            {insight.pollError && <p role="alert" className="mb-3 text-sm text-slate-700">{insight.pollError} <button type="button" className="font-semibold text-orange-800" onClick={insight.retryPoll}>刷新进度</button></p>}
                            <MemoInsightResult detail={detail} onSource={onSource} disabled={busy} onRetry={() => void insight.start(detail.scheme, detail.scope)}/>
                            {detail.status === 'ready' && (
                                <div className="mt-6 flex flex-wrap items-center gap-3 text-sm">
                                    {confirmDelete ? (
                                        <>
                                            <span className="text-slate-700">从历史洞察和同步设备中删除这份报告？</span>
                                            <button type="button" disabled={busy} onClick={() => {setConfirmDelete(false); void insight.remove(detail.id);}}
                                                    className="font-semibold text-red-700 hover:underline">确认删除</button>
                                            <button type="button" disabled={busy} onClick={() => setConfirmDelete(false)} className="font-medium text-slate-700 hover:underline">取消</button>
                                        </>
                                    ) : <button type="button" onClick={() => setConfirmDelete(true)} className="inline-flex items-center gap-1.5 text-slate-600 hover:text-red-700"><Trash2 className="size-4"/>删除报告</button>}
                                </div>
                            )}
                        </>
                    ) : (
                        <>
                            <div className="rounded-2xl border border-slate-200 bg-white p-4">
                                <MemoInsightScope period={period} onPeriod={setPeriod} start={start} end={end} onStart={setStart} onEnd={setEnd}
                                                  choices={tags} tags={selectedTags} onTags={setSelectedTags}/>
                                <p aria-live="polite" className="mt-3 min-h-5 text-sm text-slate-600">
                                    {!scope ? '请填写有效的开始和结束日期。' : error ? <>{error} <button type="button" className="font-semibold text-orange-800" onClick={retry}>重试</button></>
                                        : data ? data.overBudget ? `命中 ${data.noteCount} 条闪念，请缩小范围。` : data.noteCount ? `命中 ${data.noteCount} 条闪念` : '选中范围内没有闪念。' : '正在统计匹配的闪念…'}
                                </p>
                            </div>
                            <h3 className="mb-2 mt-5 text-sm font-semibold text-slate-900">选择方案后立即开始</h3>
                            <div className="grid gap-2.5 sm:grid-cols-2">
                                {schemeIds.map(id => {
                                    const scheme = insightSchemes[id];
                                    return (
                                        <button key={id} type="button" disabled={!scope || !data?.noteCount || data.overBudget || busy} onClick={() => {if (scope) void insight.start(id, scope);}}
                                                className="group flex min-w-0 gap-3 rounded-xl border border-slate-200 bg-white p-3.5 text-left transition hover:border-orange-400 hover:bg-orange-50/40 focus-visible:outline focus-visible:outline-2 focus-visible:outline-orange-600 disabled:cursor-not-allowed disabled:opacity-55">
                                            <scheme.icon className="mt-0.5 size-5 shrink-0 text-slate-700"/>
                                            <span className="min-w-0 flex-1">
                                                <span className="block text-sm font-semibold text-slate-950">{scheme.label}</span>
                                                <span className="mt-1 block text-sm leading-5 text-slate-700">{scheme.description}</span>
                                                <span className="mt-2 block text-xs text-slate-600">建议 {scheme.range}</span>
                                            </span>
                                            <ArrowUpRight className="size-4 shrink-0 text-slate-500 group-hover:text-orange-800"/>
                                        </button>
                                    );
                                })}
                            </div>
                        </>
                    )}
                </div>
            </section>
        </div>, document.body,
    );
}
