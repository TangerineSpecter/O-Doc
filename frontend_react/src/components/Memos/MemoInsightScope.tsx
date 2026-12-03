import {X} from 'lucide-react';
import {Select} from '../common/Select';

export type InsightPeriod = '90' | '30' | '365' | 'all' | 'custom';

const periods: {value: InsightPeriod; label: string}[] = [
    {value: '90', label: '最近 90 天'},
    {value: '30', label: '最近 30 天'},
    {value: '365', label: '最近一年'},
    {value: 'all', label: '全部时间'},
    {value: 'custom', label: '自定义日期'},
];

interface Props {
    period: InsightPeriod;
    onPeriod: (value: InsightPeriod) => void;
    start: string;
    end: string;
    onStart: (value: string) => void;
    onEnd: (value: string) => void;
    choices: string[];
    tags: string[];
    onTags: (tags: string[]) => void;
}

export function MemoInsightScope({period, onPeriod, start, end, onStart, onEnd, choices, tags, onTags}: Props) {
    const options = choices.filter(tag => !tags.includes(tag)).map(tag => ({value: tag, label: tag}));
    return (
        <div className="space-y-3">
            <div className="grid gap-3 sm:grid-cols-2">
                <div className="min-w-0 space-y-1.5">
                    <div className="text-sm font-medium text-slate-700">时间范围</div>
                    <Select value={period} options={periods} onChange={onPeriod} ariaLabel="时间范围" menuPortal={true}/>
                </div>
                <div className="min-w-0 space-y-1.5">
                    <div className="text-sm font-medium text-slate-700">标签</div>
                    <Select value="" options={options} onChange={tag => onTags([...tags, tag])}
                            ariaLabel="添加标签" placeholder={tags.length ? '添加标签' : '全部标签'}
                            disabled={tags.length >= 50} emptyMessage="没有更多标签" menuPortal={true}/>
                </div>
            </div>
            {period === 'custom' && (
                <div className="grid grid-cols-2 gap-3">
                    <label className="min-w-0 space-y-1 text-sm text-slate-700">
                        <span>开始日期</span>
                        <input type="date" value={start} onChange={event => onStart(event.target.value)}
                               className="block w-full min-w-0 rounded-lg border border-slate-200 px-2 py-2"/>
                    </label>
                    <label className="min-w-0 space-y-1 text-sm text-slate-700">
                        <span>结束日期</span>
                        <input type="date" value={end} onChange={event => onEnd(event.target.value)}
                               className="block w-full min-w-0 rounded-lg border border-slate-200 px-2 py-2"/>
                    </label>
                </div>
            )}
            {tags.length > 0 && (
                <div className="flex flex-wrap gap-2">
                    {tags.map(tag => (
                        <button key={tag} type="button" onClick={() => onTags(tags.filter(value => value !== tag))}
                                aria-label={`移除标签 ${tag}`} className="inline-flex max-w-full items-center gap-1.5 rounded-full bg-orange-50 px-2.5 py-1 text-xs font-medium text-orange-800">
                            <span className="min-w-0 truncate">{tag}</span><X className="h-3 w-3 shrink-0"/>
                        </button>
                    ))}
                </div>
            )}
        </div>
    );
}
