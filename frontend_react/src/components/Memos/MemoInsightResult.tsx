import {ExternalLink, LoaderCircle} from 'lucide-react';
import type {InsightDetail} from '../../types/api/memoInsight';
import {insightSchemes} from './insightSchemes';

interface Props {
    detail: InsightDetail;
    onSource: (id: string) => void;
    onRetry: () => void;
    disabled: boolean;
}

export function MemoInsightResult({detail, onSource, onRetry, disabled}: Props) {
    if (detail.status === 'failed') {
        return (
            <div className="rounded-2xl border border-orange-200 bg-orange-50 p-5">
                <h3 className="font-semibold text-slate-900">本次洞察未完成</h3>
                <p className="mt-2 text-sm text-slate-700">{detail.error}</p>
                <button type="button" onClick={onRetry} disabled={disabled}
                        className="mt-3 text-sm font-semibold text-orange-800 hover:underline disabled:opacity-50">重新执行</button>
            </div>
        );
    }
    if (detail.status !== 'ready') {
        const label = detail.status === 'pending' ? '等待开始' : detail.processedCount === detail.noteCount ? '正在汇总报告' : '正在分析闪念';
        return (
            <div className="rounded-2xl border border-slate-200 bg-white p-5" aria-live="polite">
                <h3 className="flex items-center gap-2 font-semibold text-slate-900">
                    <LoaderCircle className="h-4 w-4 animate-spin text-orange-700"/>{label}
                </h3>
                <p className="mt-2 text-sm text-slate-600">{insightSchemes[detail.scheme].label} · 已处理 {detail.processedCount} / {detail.noteCount} 条</p>
                <progress aria-label="笔记分析进度" value={detail.processedCount} max={detail.noteCount} className="mt-3 h-2 w-full accent-orange-600"/>
            </div>
        );
    }

    const sources = [...new Set(detail.result.findings.flatMap(finding => finding.sourceIds))];
    const dateRange = (!detail.scope.startDate && !detail.scope.endDate)
        ? '全部时间' : `${detail.scope.startDate ?? '最早'} 至 ${detail.scope.endDate ?? '现在'}`;
    return (
        <article className="space-y-4 text-slate-800">
            <header>
                <p className="text-sm font-medium text-orange-800">{insightSchemes[detail.scheme].label}</p>
                <h3 className="mt-1 break-words text-2xl font-semibold text-slate-950">{detail.result.title}</h3>
                <p className="mt-2 break-words text-xs leading-5 text-slate-600">
                    {dateRange} · {detail.scope.tags.length ? detail.scope.tags.join('、') : '全部标签'} · 分析 {detail.noteCount} 条
                </p>
                <p className="mt-3 whitespace-pre-wrap break-words text-sm leading-6">{detail.result.summary}</p>
            </header>
            {detail.result.findings.map((finding, index) => (
                <section key={index} className="rounded-2xl border border-slate-200 bg-white p-4 sm:p-5">
                    <h4 className="break-words font-semibold text-slate-950">{finding.title}</h4>
                    <p className="mt-1.5 whitespace-pre-wrap break-words text-sm leading-6">{finding.detail}</p>
                    {finding.sourceIds.length > 0 && (
                        <ul className="mt-3 flex flex-wrap gap-2">
                            {finding.sourceIds.map(id => (
                                <li key={id}>
                                    {detail.availableSourceIds.includes(id) ? (
                                        <button type="button" onClick={() => onSource(id)} className="inline-flex items-center gap-1 rounded-md bg-orange-50 px-2 py-1 text-xs font-medium text-orange-800 hover:bg-orange-100">
                                            原笔记 {sources.indexOf(id) + 1}<ExternalLink className="h-3 w-3"/>
                                        </button>
                                    ) : <span className="rounded-md bg-slate-100 px-2 py-1 text-xs text-slate-600">原笔记已不可用</span>}
                                </li>
                            ))}
                        </ul>
                    )}
                </section>
            ))}
            <section className="border-l-2 border-orange-300 pl-4">
                <h4 className="font-semibold text-slate-950">下一步</h4>
                <p className="mt-1 whitespace-pre-wrap break-words text-sm leading-6">{detail.result.nextStep}</p>
            </section>
        </article>
    );
}
