import type {Article, ArticleNode} from '../types/api/article';
import type {VideoNoteJob} from '../types/api/videoNote';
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

interface LocalJob extends VideoNoteJob {
    collId: string;
    started: number;
    uploaded: boolean;
    editedContent?: string;
    articleDeleted?: boolean;
    articlePurged?: boolean;
    frameDeleted?: boolean;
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

function finished(collId?: string | null) {
    return read().map(progress).filter(job => job.state === 'completed' && !job.articleDeleted && (!collId || job.collId === collId));
}

function playback(source: string, stamp: string, seconds: number) {
    if (!source.includes('bilibili.com/video/')) return stamp;
    const url = new URL(source);
    url.searchParams.set('t', String(seconds));
    return `[${stamp}](${url})`;
}

function toArticle(job: LocalJob): Article {
    return {id: 1, collId: job.collId, articleId: job.articleId, title: job.title,
        sourceUrl: job.sourceUrl, creationSource: 'video_note', contentFormat: 'markdown', author: 'admin', sort: 0, readCount: 0,
        isValid: true, permission: 'public', createdAt: job.createdAt, updatedAt: job.createdAt,
        content: job.editedContent ?? `[原视频](${job.sourceUrl})\n\n## 速读

按月比较销售额，先确认每行对应一笔交易，再用透视表对金额求和。结果异常时，检查金额列是否为文本。

## 从交易明细生成月报

${playback(job.sourceUrl, '00:32', 32)}

日期决定分组方式，金额决定统计口径。把两个字段分别放入行和值区域，就能直接比较各月收入。

1. **选择数据**\u3000选中包含表头的交易记录，插入数据透视表。
2. **按月分组**\u3000将日期拖到行区域，跨年数据同时保留年份。
3. **汇总金额**\u3000将销售额放入值区域，选择求和。

![按月统计的销售额](/api/resource/view/${job.articleId}-frame)

## 为什么总额看起来像笔数

${playback(job.sourceUrl, '00:56', 56)}

对照同一批交易，检查值字段的汇总方式。

| 求和 | 计数 |
| --- | --- |
| 累加每笔交易的金额，回答卖了多少钱。 | 统计非空记录数，回答有多少笔交易。 |`};
}

export function videoMockResources(empty: boolean): ResourceItem[] {
    if (empty) return [];
    return read().map(progress).filter(job => job.state === 'completed' && !job.frameDeleted).map(job => ({
        id: `${job.articleId}-frame`, name: '视频笔记截图.svg', type: 'image', size: monthlySalesFrame.length,
        date: job.createdAt, linked: !job.articlePurged, fileExists: true, sourceType: 'content',
        sourceArticle: job.articlePurged ? null : {id: job.articleId, title: job.title, collId: job.collId},
    }));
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
            ? new Response(monthlySalesFrame, {headers: {'Content-Type': 'image/svg+xml'}})
            : Response.json({code: 404, msg: '图片不存在'}, {status: 404});
    }
    if (path === '/api/article/trash' || path.startsWith('/api/article/trash/local-video-')) {
        if (state === 'error') return Response.json({code: 503, msg: '回收站暂不可用'}, {status: 503});
        const jobs = read().map(progress);
        const trashed = jobs.filter(job => job.articleDeleted && !job.articlePurged);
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
            const frameUrl = `/api/resource/view/${job.articleId}-frame`;
            job.frameDeleted = Boolean(toArticle(job).content?.includes(frameUrl)) && !jobs.some(
                other => other !== job && other.articleId && !other.articlePurged && toArticle(other).content?.includes(frameUrl),
            );
            job.articlePurged = true;
        }
        save(jobs);
        return null;
    }
    if (request.method === 'DELETE' && path.startsWith('/api/article/delete/local-video-')) {
        const jobs = read().map(progress);
        const job = jobs.find(j => j.articleId && path === '/api/article/delete/' + j.articleId && !j.articleDeleted);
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
        const job = jobs.find(j => j.articleId && !j.articleDeleted && path.endsWith('/' + j.articleId));
        if (!job) return Response.json({code: 404, msg: '笔记不存在'}, {status: 404});
        const patch = await request.json();
        if (typeof patch.content === 'string') job.editedContent = patch.content;
        if (typeof patch.title === 'string') job.title = patch.title;
        save(jobs);
        return toArticle(job);
    }
    if (path.startsWith('/api/article/detail/local-video-')) {
        const job = finished().find(j => path.endsWith('/' + j.articleId));
        return job ? toArticle(job) : Response.json({code: 404, msg: '笔记不存在'}, {status: 404});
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
    if (path.endsWith('/upload')) {
        const file = (await request.formData()).get('file');
        if (!(file instanceof File) || !file.size) return Response.json({code: 400, msg: '请选择视频文件'}, {status: 400});
        job.title = file.name.replace(/\.[^.]+$/, '');
        job.uploaded = true;
    }
    Object.assign(job, {state: 'queued', stage: '等待处理', message: '', started: Date.now()});
    save(jobs);
    return job;
}
