import {HttpResponse} from 'msw';
import type {InsightDetail, InsightHistory, InsightInput, InsightPreview, InsightReport, InsightScope} from '../types/api/memoInsight';
import type {MemoItem} from '../types/api/memo';

type ReadyInsight = Extract<InsightDetail, {status: 'ready'}>;
const reports = new Map<string, ReadyInsight>();
let job: {detail: ReadyInsight; readyAt: number} | undefined;

const dateInZone = (date: string, timeZone: string) =>
    new Intl.DateTimeFormat('en-CA', {year: 'numeric', month: '2-digit', day: '2-digit', timeZone}).format(new Date(date));

function matching(scope: InsightScope, items: MemoItem[]) {
    return items.filter(item => {
        const date = dateInZone(item.createdAt, scope.timeZone);
        return (!scope.startDate || date >= scope.startDate) && (!scope.endDate || date <= scope.endDate)
            && (!scope.tags.length || scope.tags.some(tag => item.tag === tag || item.tag.startsWith(`${tag}/`)));
    });
}

function overBudget(items: MemoItem[]) {
    if (items.length > 1000) return true;
    const encoder = new TextEncoder();
    let batches = 1;
    let bytes = 2;
    for (const item of items) {
        const size = encoder.encode(JSON.stringify({
            id: item.memoId, content: item.content, tag: item.tag, created_at: item.createdAt.replace(/Z$/, '+00:00'),
        })).byteLength + 1;
        if (size + 2 > 12000) return true;
        if (bytes + size > 12000) {
            batches += 1;
            bytes = 2;
        }
        bytes += size;
    }
    return batches > 8;
}

const samples: Record<InsightInput['scheme'], Omit<InsightReport, 'findings'>> = {
    themes: {title: '给想法留一点发芽的时间', summary: '这些闪念反复提到观察、记录和提问。它们可以组成一个小的回顾循环。', nextStep: '为最近记录的一个想法补上一条还想追问的问题。'},
    values: {title: '时间花在回顾还是收集', summary: '这些材料提示你可能更看重理解的深度；现有线索还不足以判断优先级。', nextStep: '回顾一次具体选择，写下你放弃了什么。'},
    inversion: {title: '什么会让回顾失效', summary: '一直积累新笔记会让回顾被推迟。明确回顾时段能暴露这个风险。', nextStep: '在本周留出十分钟，只挑一条旧笔记回看。'},
    second_order: {title: '把即时记录变成长期线索', summary: '降低记录门槛可能增加素材，同时也会增加后续整理的成本。', nextStep: '观察降低门槛后一周内，复看的次数有没有变化。'},
    reflection: {title: '允许想法在记录时保持不完整', summary: '可以尝试观察自己何时会因为想得还不够完整而推迟记录。', nextStep: '先记一句观察，再把判断留到明天。'},
    mbti: {title: '这些材料只支持初步观察', summary: '记录中有关于观察与提问的线索。E/I、S/N、T/F 和 J/P 都需要更多跨场景材料才能估计。', nextStep: '如果愿意，加入日常选择、人际互动和解决问题的不同场景再分析。'},
};

function promote() {
    if (job && Date.now() >= job.readyAt) {
        reports.set(job.detail.id, job.detail);
        job = undefined;
    }
}

function jobStatus(target: NonNullable<typeof job>): InsightDetail {
    const {id, scheme, scope, noteCount, createdAt} = target.detail;
    return {id, scheme, scope, noteCount, createdAt, title: '', status: 'running', processedCount: 0, error: ''};
}

const error = (msg: string, status: number) => HttpResponse.json({code: status, msg, data: null}, {status});

export async function resolveMemoInsightRoute(request: Request, route: string, items: MemoItem[]) {
    const {method} = request;
    if (route === 'insights/preview' && method === 'POST') {
        const notes = matching(await request.json() as InsightScope, items);
        return {noteCount: notes.length, overBudget: overBudget(notes)} satisfies InsightPreview;
    }
    promote();
    if (route === 'insights' && method === 'GET') {
        return {
            reports: items.length ? [...reports.values()].reverse().map(({id, scheme, scope, title, noteCount, createdAt}) =>
                ({id, scheme, scope, title, noteCount, createdAt})) : [],
            activeJob: job && items.length ? jobStatus(job) : null,
        } satisfies InsightHistory;
    }
    if (route === 'insights' && method === 'POST') {
        const {scheme, scope, requestKey} = await request.json() as InsightInput;
        const notes = matching(scope, items);
        if (!notes.length) return error('当前范围没有可分析的闪念', 400);
        if (overBudget(notes)) return error('笔记超出本次洞察预算，请缩小时间或标签范围', 400);
        if (!samples[scheme]) return error('洞察方案无效', 400);
        if (job) return jobStatus(job);
        const existing = reports.get(requestKey);
        if (existing) return existing;
        const sample = samples[scheme];
        const sourceIds = notes.slice(0, 2).map(note => note.memoId);
        job = {
            readyAt: Date.now() + 1600,
            detail: {
                id: requestKey, scheme, scope, title: sample.title, noteCount: notes.length,
                processedCount: notes.length, createdAt: new Date().toISOString(), status: 'ready',
                availableSourceIds: sourceIds,
                result: {...sample, findings: [{title: '回看相关闪念', detail: '这组来源可供你核对上面的观察。', sourceIds}]},
            },
        };
        return jobStatus(job);
    }
    const id = /^insights\/([a-f0-9]{32})$/.exec(route)?.[1];
    if (!id) return undefined;
    if (method === 'GET') {
        if (job?.detail.id === id) return jobStatus(job);
        const result = reports.get(id);
        if (!result) return error('洞察记录不存在', 404);
        return {...result, availableSourceIds: result.availableSourceIds.filter(source => items.some(item => item.memoId === source))};
    }
    if (method === 'DELETE') return reports.delete(id) ? null : error('洞察记录不存在', 404);
    return undefined;
}
