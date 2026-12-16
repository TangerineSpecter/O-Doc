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
        content: job.editedContent ?? `[原视频](${job.sourceUrl})

## 速读

按月汇总交易数据时，用**数据透视表**把日期映射到行区域、金额映射到值区域并确认口径为 \`求和\`，即可快速生成月报并规避把“笔数”误当“金额”的常见坑。

- **适用场景**　单行对应单笔交易的明细台账，跨年记录需同时保留年份分组。
- **核心动作**　建立透视表后先核对值字段汇总方式，再校验合计与原始明细一致。
- **排错要点**　若金额列包含文本格式或空值，汇总方式会自动回退为 \`计数\`。

## 数据透视表的工作流与口径机制

${playback(job.sourceUrl, '00:12', 12)}

透视表本质上是按**分组维度（行/列）**切分原始明细，再对**度量字段（值）**执行聚合函数。日期字段决定时间粒度，金额字段的聚合方式决定输出口径。

\`\`\`mermaid
flowchart LR
    A["交易明细表"] --> B["行区域：按年+月分组"]
    B --> C{"值字段类型"}
    C -- "纯数值" --> D["默认求和：销售额"]
    C -- "含文本或空值" --> E["回退计数：交易笔数"]
\`\`\`

## 从交易明细生成月报的操作步骤

${playback(job.sourceUrl, '00:32', 32)}

按以下顺序配置字段即可生成可复核的月度汇总；如需在 Python 中批量校验同一份台账，也可用 \`pandas\` 做等价复算。

1. **选择数据**　选中包含完整表头的交易明细，插入数据透视表。
2. **按月分组**　将日期拖入行区域，跨年台账务必勾选“年 + 月”双层分组。
3. **汇总金额**　将销售额拖入值区域，确认聚合口径为 \`求和\` 并核对底部总计。

\`\`\`python
import pandas as pd

df = pd.read_excel("sales.xlsx")
monthly = df.groupby(df["date"].dt.to_period("M"))["amount"].sum()
print(monthly)
\`\`\`

**图文精读**

![按月统计的销售额](/api/resource/view/${job.articleId}-frame)

**按月份核对总额** ${playback(job.sourceUrl, '00:38', 38)}

先对照图中两个月的金额：11 月为 \`30,000\` 元，12 月为 \`40,000\` 元，与底部总计 \`70,000\` 元完全一致，可快速确认分组无遗漏。

## 求和与计数的指标对比

${playback(job.sourceUrl, '00:56', 56)}

面对同一批交易记录，\`求和\` 与 \`计数\` 产生的柱形轮廓高度相似，但业务含义完全不同。

| 维度 | 求和（SUM） | 计数（COUNT） |
| --- | --- | --- |
| 统计口径 | 累加每笔交易金额 | 统计非空记录条数 |
| 回答问题 | 一共卖了多少钱 | 一共成交多少笔 |
| 典型误触原因 | 金额列格式规范时默认生效 | 金额列混入文本、空格或短横线时自动回退 |

\`\`\`chart
type: bar
title: 季度月度销售额示例（元）
10月, 25000
11月, 30000
12月, 40000
\`\`\`

**图文精读**

![按月统计的笔数](/api/resource/view/${job.articleId}-count-frame)

**切换统计口径核对单位** ${playback(job.sourceUrl, '00:59', 59)}

将值字段切换为 \`计数\` 后，11 月和 12 月显示为 \`120\` 笔与 \`160\` 笔（总计 \`280\` 笔），核对销售额前务必切回 \`求和\`。

## 常见误区与适用边界

${playback(job.sourceUrl, '01:08', 68)}

> w 若原始明细存在合并单元格、小计行混入或金额列带货币符号文本，透视表会静默漏算或改用计数，汇总前必须先做列清洗。

- **跨年合并陷阱**　只按“月”分组会把不同年份的 11 月加到一起，务必同时勾选年份。
- **动态刷新提醒**　源表新增行后透视表不会自动重算，需手动刷新或将源区转为超级表。`};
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
