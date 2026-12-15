import {useState} from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {useProposalImage, useVideoPreview} from '../../hooks/useVideoReading';

function Picture({id, index}: {id: string; index: number}) {
    const image = useProposalImage(id, index);
    return image ? <img className="rounded-lg" src={image} alt={`补充截图 ${index + 1}`}/> :
        <span>{image === '' ? '图片暂不可用' : '正在读取图片…'}</span>;
}

export default function VideoPreview({id, busy, apply}: {
    id: string; busy: boolean; apply: (id: string, revision: string) => Promise<void>;
}) {
    const [index, select] = useState(0);
    const preview = useVideoPreview(id);
    return <div className="mt-2 rounded-lg bg-white p-3">
        <p className="text-xs text-slate-500" role="status">{preview?.stage ?? '正在读取预览…'} · 只读</p>
        {preview?.revision && <details className="my-2">
            <summary className="cursor-pointer">{preview.changed ? '原文已修改，请对照当前正文' : '查看当前正文'}</summary>
            <div className="whitespace-pre-wrap break-words max-h-40 overflow-y-auto scrollbar-hide">{preview.original}</div>
        </details>}
        <div className="prose prose-sm mt-2 max-h-64 overflow-auto scrollbar-hide">
            <ReactMarkdown skipHtml remarkPlugins={[remarkGfm]} disallowedElements={['img']}>
                {preview?.content || '首批内容生成后会在这里显示。'}
            </ReactMarkdown>
        </div>
        {!!preview?.pictures && <>
            <Picture key={index} id={id} index={index}/>
            <div className="flex justify-between my-2">
                <button disabled={!index} onClick={() => select(index - 1)}>上一张</button>
                {index + 1} / {preview.pictures}
                <button disabled={index + 1 >= preview.pictures} onClick={() => select(index + 1)}>下一张</button>
            </div>
        </>}
        {preview?.revision && <button disabled={busy} className="text-blue-700 mt-2"
            onClick={() => void apply(id, preview.revision!)}>
            确认追加补充稿和 {preview.pictures} 张图，保留原文
        </button>}
    </div>;
}
