import {BookOpen, ExternalLink, FileText, Sparkles} from 'lucide-react';
import {useNavigate} from 'react-router-dom';
import type {MemoSource} from '../../types/api/memo';

interface MemoSourcesBarProps {
    sources?: MemoSource[];
    onSelectMemoSource?: (source: MemoSource) => void;
}

const isSafeHttpUrl = (url?: string): url is string =>
    typeof url === 'string' && /^https?:\/\//i.test(url.trim());

export default function MemoSourcesBar({sources, onSelectMemoSource}: MemoSourcesBarProps) {
    const navigate = useNavigate();

    if (!Array.isArray(sources) || sources.length === 0) {
        return null;
    }

    return (
        <div
            className="mt-3 flex flex-wrap items-center gap-1.5 text-xs"
            onClick={(event) => event.stopPropagation()}
            onDoubleClick={(event) => event.stopPropagation()}
        >
            <span className="text-[11px] font-medium text-slate-400">来源</span>
            {sources.map((source, index) => {
                const collId = source.collId || source.coll_id;
                const label = source.title || source.domain || '关联资料';

                if (source.kind === 'web' && isSafeHttpUrl(source.url)) {
                    return (
                        <a
                            key={`web-${source.url}-${index}`}
                            href={source.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            title={source.url}
                            className="inline-flex max-w-full items-center gap-1 rounded-md border border-slate-200 bg-slate-50 px-2 py-0.5 text-[11px] font-medium text-slate-600 transition hover:border-orange-200 hover:bg-orange-50 hover:text-orange-700"
                        >
                            <ExternalLink className="h-3 w-3 shrink-0 text-slate-400" />
                            <span className="max-w-[200px] truncate">{label}</span>
                            {source.domain && source.domain !== label && (
                                <span className="hidden sm:inline text-[10px] text-slate-400">· {source.domain}</span>
                            )}
                        </a>
                    );
                }

                if (source.kind === 'article') {
                    const clickable = Boolean(collId && source.id);
                    return (
                        <button
                            key={`article-${source.id || index}`}
                            type="button"
                            disabled={!clickable}
                            onClick={() => clickable && navigate(`/article/${collId}/${source.id}`)}
                            className="inline-flex max-w-full items-center gap-1 rounded-md border border-orange-100 bg-orange-50/60 px-2 py-0.5 text-[11px] font-medium text-orange-700 transition hover:border-orange-200 hover:bg-orange-50 disabled:cursor-default disabled:opacity-80"
                        >
                            <FileText className="h-3 w-3 shrink-0" />
                            <span className="max-w-[180px] truncate">{label}</span>
                        </button>
                    );
                }

                if (source.kind === 'book') {
                    const clickable = Boolean(collId && source.id);
                    return (
                        <button
                            key={`book-${source.id || index}`}
                            type="button"
                            disabled={!clickable}
                            onClick={() => clickable && navigate(`/books/${collId}/guide/${source.id}`)}
                            className="inline-flex max-w-full items-center gap-1 rounded-md border border-amber-100 bg-amber-50/60 px-2 py-0.5 text-[11px] font-medium text-amber-800 transition hover:border-amber-200 hover:bg-amber-50 disabled:cursor-default disabled:opacity-80"
                        >
                            <BookOpen className="h-3 w-3 shrink-0" />
                            <span className="max-w-[180px] truncate">{label}</span>
                        </button>
                    );
                }

                if (source.kind === 'memo') {
                    return (
                        <button
                            key={`memo-${source.id || index}`}
                            type="button"
                            onClick={() => onSelectMemoSource?.(source)}
                            className="inline-flex max-w-full items-center gap-1 rounded-md border border-violet-100 bg-violet-50/60 px-2 py-0.5 text-[11px] font-medium text-violet-700 transition hover:border-violet-200 hover:bg-violet-50"
                        >
                            <Sparkles className="h-3 w-3 shrink-0" />
                            <span className="max-w-[180px] truncate">{label}</span>
                        </button>
                    );
                }

                return null;
            })}
        </div>
    );
}
