import {Select} from '../common/Select';
import {useState} from 'react';
import {Captions, ChevronDown, LockKeyhole} from 'lucide-react';
import {useChapterReview, useTranscriptPage} from '../../hooks/useVideoReading';

function clock(ms: number) {
    const second = Math.floor(ms / 1000);
    return new Date(second * 1000).toISOString().slice(second >= 3600 ? 11 : 14, 19);
}

function ReviewButton({id, chapter}: {id: string; chapter: number}) {
    const {state, submit} = useChapterReview(id, chapter);
    return state === 'done' ? <p role="status">已提交，请到「视频笔记 → 本机最近任务」核对补充稿。</p> :
        <button className="text-blue-700" disabled={state === 'pending'} onClick={submit}>
            {state === 'error' ? '提交失败，点击重试' : '重新核对本章图文（保留原文）'}
        </button>;
}

function TranscriptBody({id}: {id: string}) {
    const [query, search] = useState('');
    const [chapter, choose] = useState<number>();
    const [offset, move] = useState(0);
    const {data, error} = useTranscriptPage(id, query, chapter, offset);
    const link = data?.source.match(/^https:\/\/www\.bilibili\.com\/video\/(?:BV\w+|av\d+)\/\?p=\d+$/);
    const [focus, locate] = useState<number>();
    function chapterFor(index: number) {
        const sections = data?.chapters || [];
        return sections.reduce((prev, section) => section.index <= index ? section : prev, sections[0]);
    }
    function reveal(index: number) {
        const start = chapterFor(index).index;
        search('');
        choose(start);
        move(Math.floor((index - start) / 60) * 60);
        locate(index);
    }
    return <div className="mt-3 space-y-3">
        <input type="search" value={query} placeholder="搜索整段视频的字幕" aria-label="搜索完整字幕" maxLength={120}
            className="w-full rounded-lg border border-slate-200 px-3 py-2"
            onChange={event => {search(event.target.value); choose(undefined); locate(undefined); move(0);}}/>
        {error ? <p role="alert">{error}</p> : !data ? <p role="status">正在读取字幕…</p> :
            !data.chapters.length ? <p>暂无字幕，请确认笔记已同步或重新生成旧版笔记。</p> : <>
                <Select ariaLabel="按章节查看字幕" value={String(chapter ?? -1)}
                    accentClassName="bg-blue-50 text-blue-700"
                    options={[{value: '-1', label: '全部章节'}, ...data.chapters.map(item => ({
                        value: String(item.index),
                        label: item.title,
                        description: clock(item.startMs) + (item.endMs ? '–' + clock(item.endMs) : ''),
                    }))]}
                    onChange={key => {choose(key === '-1' ? undefined : Number(key)); locate(undefined); move(0);}}/>
                {chapter !== undefined && <ReviewButton key={chapter} id={id} chapter={chapter}/>}
                <div key={offset} className="scrollbar-hide max-h-80 space-y-3 overflow-y-auto">
                    {!data.rows.length && <p>没有找到匹配的字幕</p>}
                    {data.rows.map(row => <div key={row.index} ref={node => {
                        if (node && focus === row.index && !query) node.scrollIntoView({block: 'center'});
                    }} className={`flex items-baseline gap-3 ${focus === row.index ? 'bg-blue-100 rounded-md' : ''}`}>
                        {link ? <a target="_blank" rel="noopener noreferrer" className="text-blue-700 tabular-nums"
                            href={data.source + '&t=' + Math.floor(row.startMs / 1000)}>{clock(row.startMs)}</a> :
                            <span className="tabular-nums text-slate-500">{clock(row.startMs)}</span>}
                        <span className="break-words min-w-0">
                            {query.trim() && <button type="button" className="block text-xs text-blue-700 mb-1"
                                onClick={() => reveal(row.index)}>定位原句 · {chapterFor(row.index).title}</button>}
                            {row.before && <span className="block text-xs text-slate-500">{row.before}</span>}
                            {row.text}
                            {row.after && <span className="block text-xs text-slate-500">{row.after}</span>}
                        </span>
                    </div>)}
                </div>
                <div className="flex gap-4 text-xs text-slate-600">
                    <span>共 {data.total} 条</span>
                    {data.total > 60 && <>
                        <button disabled={!offset} onClick={() => move(offset - 60)}>上一页</button>
                        <button disabled={offset + 60 >= data.total} onClick={() => move(offset + 60)}>下一页</button>
                    </>}
                </div>
            </>}
    </div>;
}

export default function VideoTranscript({id}: {id: string}) {
    const [open, toggle] = useState(false);
    return <aside data-private-transcript className="article-print-hidden print:hidden mb-4 rounded-xl bg-slate-50 p-4 text-sm text-slate-700">
        <button type="button" className="flex w-full items-center gap-2" aria-expanded={open} onClick={() => toggle(!open)}>
            <Captions size={18}/>完整字幕
            <span className="ml-auto inline-flex gap-1 items-center text-xs text-slate-500"><LockKeyhole size={12}/>仅自己可见</span>
            <ChevronDown size={16} className={open ? 'rotate-180' : ''}/>
        </button>
        {open && <TranscriptBody id={id}/>}
    </aside>;
}
