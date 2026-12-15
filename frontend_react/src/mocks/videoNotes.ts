import type {Article, ArticleNode} from '../types/api/article';
import type {VideoNoteJob, VideoPreview, TranscriptPage} from '../types/api/videoNote';
import type {RecycleArticleItem} from '../types/api/recycle';
import type {ResourceItem} from '../types/api/resources';

const monthlySalesFrame = `<svg xmlns="http://www.w3.org/2000/svg" width="800" height="450" viewBox="0 0 800 450">
<rect width="800" height="450" fill="#112340"/>
<g fill="#fff" font-family="sans-serif" font-size="32">
<text x="54" y="74" font-weight="bold">月度销售额（元）</text>
<path stroke="#506282" d="M54 105H746M54 290H746"/>
<text x="54" y="175">11 月</text><text x="54" y="253">12 月</text>
<path stroke="#70bbff" stroke-width="34" d="M195 164h300M195 242h400"/>
<text x="520" y="175">30,000</text><text x="620" y="253">40,000</text>
<text x="54" y="375">总计</text><text x="620" y="375" font-weight="bold">70,000</text>
</g></svg>`;

const countFrame = monthlySalesFrame.replace('月度销售额（元）', '交易记录数（笔）')
    .replace('30,000', '120').replace('40,000', '160').replace('70,000', '280');
const frames = [{suffix: '-frame', image: monthlySalesFrame}, {suffix: '-count-frame', image: countFrame}];

interface LocalJob extends VideoNoteJob {
    collId: string;
    started: number;
    uploaded: boolean;
    editedContent?: string;
    revision?: number;
    articleDeleted?: boolean;
    articlePurged?: boolean;
    frameDeleted?: boolean;
    removedFrames?: string[];
    deletedAt?: string;
}

const key = 'odoc-local-video-jobs-v1';
const read = (): LocalJob[] => typeof sessionStorage === 'undefined' ? [] : JSON.parse(sessionStorage.getItem(key) || '[]');
export const clearVideoNoteMockData = () => sessionStorage.removeItem(key);
const save = (jobs: LocalJob[]) => sessionStorage.setItem(key, JSON.stringify(jobs));

function progress(job: LocalJob): LocalJob {
    if (!['queued', 'running'].includes(job.state)) return job;
    const elapsed = Date.now() - job.started;
    if (elapsed < 1000) return job;
    if (elapsed < 3200) return {...job, state: 'running', stage: '整理笔记'};
    if (job.sourceUrl.includes('douyin.com') && !job.uploaded)
        return {...job, state: 'awaiting_upload', stage: '等待上传视频', message: '分享链接需要验证，可以上传视频继续。'};
    return {...job, state: 'completed', title: job.title || '数据透视表操作笔记', stage: '已完成',
        articleId: 'local-video-' + job.id, message: ''};
}

function activeArticle(job: LocalJob) {
    return job.state === 'completed' && !job.articleDeleted && !job.articlePurged;
}

function finished(collId?: string | null) {
    return read().map(progress).filter(job => activeArticle(job) && (!collId || job.collId === collId));
}

function playback(source: string, stamp: string, seconds: number) {
    if (!source.includes('bilibili.com/video/')) return stamp;
    const url = new URL(source);
    url.searchParams.set('t', String(seconds));
    return `[${stamp}](${url})`;
}

function toArticle(job: LocalJob): Article {
    return {id: 1, collId: job.collId, articleId: job.articleId, title: job.title,
        sourceUrl: job.sourceUrl, creationSource: 'video_note', contentFormat: 'markdown', author: 'local-user', sort: 0, readCount: 0,
        isValid: true, permission: 'public', createdAt: job.createdAt, updatedAt: job.createdAt,
        content: job.editedContent ?? `[原视频](${job.sourceUrl})\n\n## 速读

按月比较销售额，先确认每行对应一笔交易，再用透视表对金额求和。结果异常时，检查金额列是否为文本。

## 从交易明细生成月报

${playback(job.sourceUrl, '00:32', 32)}

日期决定分组方式，金额决定统计口径。把两个字段分别放入行和值区域，就能直接比较各月收入。

1. **选择数据**\u3000选中包含表头的交易记录，插入数据透视表。
2. **按月分组**\u3000将日期拖到行区域，跨年数据同时保留年份。
3. **汇总金额**\u3000将销售额放入值区域，选择求和。

## 为什么总额看起来像笔数

${playback(job.sourceUrl, '00:56', 56)}

对照同一批交易，检查值字段的汇总方式。

| 求和 | 计数 |
| --- | --- |
| 累加每笔交易的金额，回答卖了多少钱。 | 统计非空记录数，回答有多少笔交易。 |

**图文精读**

![按月统计的销售额](/api/resource/view/${job.articleId}-frame)

**按月份核对总额** ${playback(job.sourceUrl, '00:38', 38)}

先看图中两个月的金额。11 月销售额为 3 万元，12 月为 4 万元，两项相加应当和底部的 7 万元一致。核对这一步可以发现月份分组是否遗漏了记录。

![按月统计的笔数](/api/resource/view/${job.articleId}-count-frame)

**切换统计口径** ${playback(job.sourceUrl, '00:59', 59)}

把值字段改成计数，11 月和 12 月分别显示 120 笔和 160 笔。柱形图看起来相似，单位却变成了笔数。核对销售额时需要切回求和。`};
}

export function videoMockResources(empty: boolean): ResourceItem[] {
    if (empty) return [];
    return read().map(progress).filter(job => job.state === 'completed' && !job.frameDeleted).flatMap(job =>
        frames.filter(({suffix}) => !job.removedFrames?.includes(suffix)).map(({suffix, image}) => ({
            id: `${job.articleId}${suffix}`, name: `视频笔记截图${suffix}.svg`, type: 'image', size: image.length,
            date: job.createdAt, linked: !job.articlePurged, fileExists: true, sourceType: 'content',
            sourceArticle: job.articlePurged ? null : {id: job.articleId, title: job.title, collId: job.collId},
        })));
}

export const videoArticleRows = (collId?: string | null) => finished(collId).map(toArticle);
export const videoTreeNodes = (collId: string | null): ArticleNode[] => finished(collId).map(job => ({
    articleId: job.articleId, id: job.articleId, title: job.title, creationSource: 'video_note',
    contentFormat: 'markdown', type: 'doc', children: [],
}));

export async function resolveVideoNote(request: Request, state: string | null) {
    const url = new URL(request.url);
    const path = url.pathname;
    const image = path.match(/^\/api\/resource\/(?:view|download)\/(local-video-[^/]+-frame)$/);
    if (image && request.method === 'GET') {
        return videoMockResources(state === 'empty').some(row => row.id === image[1])
            ? new Response(image[1].endsWith('-count-frame') ? countFrame : monthlySalesFrame, {headers: {'Content-Type': 'image/svg+xml'}})
            : Response.json({code: 404, msg: '图片不存在'}, {status: 404});
    }
    if (path === '/api/article/trash' || path.startsWith('/api/article/trash/local-video-')) {
        if (state === 'error') return Response.json({code: 503, msg: '回收站暂不可用'}, {status: 503});
        const jobs = read().map(progress);
        const trashed = jobs.filter(job => job.state === 'completed' && job.articleDeleted && !job.articlePurged);
        if (path === '/api/article/trash' && request.method === 'GET') {
            return state === 'empty' ? [] : trashed.map(job => ({
                itemType: 'article', id: job.articleId, title: job.title, collId: job.collId,
                anthologyTitle: '视频笔记文集', preview: toArticle(job).content?.slice(0, 360) ?? '',
                collectionAvailable: true, hasChildren: false, createdAt: job.createdAt,
                deletedAt: job.deletedAt ?? job.createdAt,
            } satisfies RecycleArticleItem));
        }
        const job = trashed.find(row => path === `/api/article/trash/${row.articleId}${request.method === 'POST' ? '/restore' : ''}`);
        if (!job || !['POST', 'DELETE'].includes(request.method)) {
            return Response.json({code: 404, msg: '笔记不存在'}, {status: 404});
        }
        if (request.method === 'POST') {
            job.articleDeleted = false;
        } else {
            job.removedFrames = frames.map(frame => frame.suffix).filter(suffix => {
                const frameUrl = `/api/resource/view/${job.articleId}${suffix}`;
                return toArticle(job).content?.includes(frameUrl) && !jobs.some(
                    other => other !== job && other.state === 'completed' && !other.articlePurged && toArticle(other).content?.includes(frameUrl),
                );
            });
            job.articlePurged = true;
        }
        save(jobs);
        return null;
    }
    if (request.method === 'DELETE' && path.startsWith('/api/article/delete/local-video-')) {
        const jobs = read().map(progress);
        const job = jobs.find(j => activeArticle(j) && path === '/api/article/delete/' + j.articleId);
        if (!job) return Response.json({code: 404, msg: '笔记不存在'}, {status: 404});
        job.articleDeleted = true;
        job.deletedAt = new Date().toISOString();
        save(jobs);
        return null;
    }
    if (request.method === 'GET' && path === '/api/article/annotations' &&
        url.searchParams.get('articleId')?.startsWith('local-video-')) {
        return {annotations: [], count: 0};
    }
    if (request.method === 'PUT' && path.startsWith('/api/article/update/local-video-')) {
        const jobs = read().map(progress);
        const job = jobs.find(j => activeArticle(j) && path.endsWith('/' + j.articleId));
        if (!job) return Response.json({code: 404, msg: '笔记不存在'}, {status: 404});
        const patch = await request.json();
        job.revision = (job.revision ?? 0) + 1;
        if (typeof patch.content === 'string') job.editedContent = patch.content;
        if (typeof patch.title === 'string') job.title = patch.title;
        save(jobs);
        return toArticle(job);
    }
    if (path.startsWith('/api/article/detail/local-video-')) {
        const job = finished().find(j => path.endsWith('/' + j.articleId));
        return job ? toArticle(job) : Response.json({code: 404, msg: '笔记不存在'}, {status: 404});
    }
    if (path.startsWith('/api/article/video-notes/') && state === 'error')
        return Response.json({code: 503, msg: '视频任务服务暂不可用'}, {status: 503});
    if (path.startsWith('/api/article/video-notes/') && path.endsWith('/transcript')) {
        const job = finished().find(j => path === '/api/article/video-notes/' + j.articleId + '/transcript');
        if (!job) return Response.json({code: 404, msg: '笔记不存在'}, {status: 404});
        const query = url.searchParams.get('q') || '';
        const chapter = url.searchParams.get('chapter');
        const offset = Number(url.searchParams.get('offset'));
        const rows = state === 'empty' ? [] : ['选择月份作为行字段', '销售额使用求和', '计数得到的是笔数']
            .map((text, index) => ({text, index, startMs: index * 15000, endMs: index * 15000 + 4000}));
        const matches = rows.filter(r => r.text.includes(query) && (!chapter || (r.index < 2 ? '0' : '2') === chapter));
        return {source: job.sourceUrl, chapters: rows.length ? [
            {index: 0, title: '核对销售额', startMs: 0, endMs: 30000},
            {index: 2, title: '计数', startMs: 30000, endMs: 34000},
        ] : [], total: matches.length, rows: matches.slice(offset, offset + 60).map(row => ({
            ...row, before: query ? rows[row.index - 1]?.text : '', after: query ? rows[row.index + 1]?.text : '',
        }))} satisfies TranscriptPage;
    }
    if (path.startsWith('/api/article/video-notes/jobs/') && path.endsWith('/pictures/0')) {
        return new Response(monthlySalesFrame, {headers: {'Content-Type': 'image/svg+xml'}});
    }
    if (path.startsWith('/api/article/video-notes/jobs/') && path.endsWith('/preview')) {
        const job = read().find(j => path.endsWith('/' + j.id + '/preview'));
        if (job?.state === 'review') {
            const original = finished().find(row => row.articleId === job.articleId);
            if (!original) return Response.json({code: 404, msg: '笔记不存在'}, {status: 404});
            return {stage: '待确认追加', revision: String(original.revision ?? 0), pictures: 1,
                changed: (original.revision ?? 0) !== (job.revision ?? 0),
                original: toArticle(original).content || '', content: '金额列需选用求和。'} satisfies VideoPreview;
        }
        return {stage: '核对原文', content: state === 'empty' ? '' : '## 速读\n按月份核对销售额。'} satisfies VideoPreview;
    }
    if (path.startsWith('/api/article/video-notes/') && path.endsWith('/review')) {
        const job = finished().find(j => path.endsWith('/' + j.articleId + '/review'));
        if (!job) return Response.json({code: 404, msg: '笔记不存在'}, {status: 404});
        const id = (await request.json()).requestId;
        const existing = read().find(row => row.id === id);
        if (existing) return existing.articleId === job.articleId && existing.state === 'review'
            ? existing : Response.json({code: 409, msg: '请求标识已使用'}, {status: 409});
        const proposal: LocalJob = {...job, id, editedContent: undefined, state: 'review', stage: '待确认追加'};
        save([proposal, ...read()]);
        return proposal;
    }
    if (!path.startsWith('/api/article/video-notes/jobs')) return undefined;
    if (state === 'error') return Response.json({code: 503, msg: '视频任务服务暂不可用'}, {status: 503});
    const jobs = read().map(progress);
    if (request.method === 'GET') return state === 'empty' ? [] : jobs.filter(j => j.collId === url.searchParams.get('collId'));
    if (path.endsWith('/jobs')) {
        const data = await request.json();
        const sourceUrl = data.shareText.replaceAll('\\://', '://').match(/https?:\/\/[^\s]+/)?.[0] || '';
        if (!/^https?:\/\/(?:www\.|m\.|v\.)?(?:bilibili\.com|douyin\.com|b23\.tv)\//.test(sourceUrl))
            return Response.json({code: 400, msg: '请粘贴 B 站或抖音视频链接'}, {status: 400});
        const existing = jobs.find(j => j.id === data.requestId);
        if (existing) return existing;
        const job: LocalJob = {id: data.requestId, collId: data.collId, state: 'queued', stage: '等待处理',
            sourceUrl, title: '', message: '', articleId: '', createdAt: new Date().toISOString(),
            started: Date.now(), uploaded: false};
        save([job, ...jobs]);
        return job;
    }
    const id = path.split('/').slice(-2)[0];
    const job = jobs.find(j => j.id === id);
    if (!job) return Response.json({code: 404, msg: '任务不存在'}, {status: 404});
    if (path.endsWith('/apply')) {
        const original = jobs.find(j => j.articleId === job.articleId && activeArticle(j));
        const {revision} = await request.json();
        if (job.state !== 'review' || !original || String(original.revision ?? 0) !== revision)
            return Response.json({code: 409, msg: '笔记已更改，请重新预览'}, {status: 409});
        original.revision = (original.revision ?? 0) + 1;
        original.editedContent = toArticle(original).content + '\n\n## 章节补充\n\n金额列需选用求和。';
        save(jobs.filter(j => j.id !== id));
        return original;
    }
    if (!['failed', 'awaiting_upload'].includes(job.state))
        return Response.json({code: 409, msg: '当前任务不能执行此操作'}, {status: 409});
    if (path.endsWith('/upload')) {
        const form = await request.formData();
        const file = form.get('file');
        if (!(file instanceof File) || !file.size) return Response.json({code: 400, msg: '请选择视频文件'}, {status: 400});
        if (Number(form.get('offset')) + file.size < Number(form.get('total'))) return job;
        job.title = file.name.replace(/\.[^.]+$/, '');
        job.uploaded = true;
    }
    Object.assign(job, {state: 'queued', stage: '等待处理', message: '', started: Date.now()});
    save(jobs);
    return job;
}
