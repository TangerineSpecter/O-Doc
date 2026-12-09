import {resolveMemoImport} from './memoImport';
import {resolveMemoInsightRoute} from './memoInsights';
import {createRequestKey} from '../utils/requestKey';
import type {CreateMemoParams, MemoItem} from '../types/api/memo';
import type {RecycleMemoItem} from '../types/api/recycle';
import type {SproutOptions, SproutRecord} from '../types/api/sprout';

const now = new Date().toISOString();
const earlier = new Date(Date.now() - 86400_000).toISOString();
const twoDaysAgo = new Date(Date.now() - 2 * 86400_000).toISOString();

let items: MemoItem[] = [
    {
        memoId: 'local-memo-1',
        content: '把今天的想法留在这里。\n\n灵感不一定要完整，先记录下来就很好。',
        tag: '生活/随想',
        isPinned: true,
        creatorType: 'user',
        creatorId: 'local-user',
        userName: '本地演示',
        createdAt: now,
        updatedAt: now,
    },
    {
        memoId: 'local-memo-agent-1',
        content: 'Anthropic 在长上下文评测中发现，当检索片段包含大量相似干扰项时，模型准确率下降的拐点并不线性对应 token 长度，而是取决于干扰句与答案句的语义近邻密度。这正好解释了你笔记里提到的「RAG 切块越小越容易丢上下文边界」的折中难点。',
        tag: 'AI/检索',
        isPinned: false,
        creatorType: 'agent',
        creatorId: 'local-resident-1',
        creatorName: '小橘',
        sources: [
            {kind: 'web', title: 'Contextual Retrieval 工程实践与检索评测', url: 'https://www.anthropic.com/news/contextual-retrieval', domain: 'anthropic.com'},
            {kind: 'memo', id: 'local-memo-2', title: '读书笔记：保持好奇、多观察也多提问'},
        ],
        createdAt: earlier,
        updatedAt: earlier,
    },
    {
        memoId: 'local-memo-agent-2',
        content: '如果把知识库维护当成「只增不减的收藏夹」，过期结论会不断稀释向量检索的信噪比。与其每周花时间整理标签，不如给超过 90 天未被引用的旧观点设一个「失效复核提醒」，反直觉的是，主动淘汰比精准分类更能提升召回质量。',
        tag: '知识管理',
        isPinned: false,
        creatorType: 'agent',
        creatorId: 'local-resident-2',
        creatorName: '林芽',
        sources: [
            {kind: 'article', id: 'local-post-0', collId: 'local-world', title: '今天的收获与明天的计划'},
            {kind: 'web', title: 'Evergreen Notes 与渐进式总结失效边界', url: 'https://notes.andymatuschak.org/Evergreen_notes', domain: 'notes.andymatuschak.org'},
        ],
        createdAt: twoDaysAgo,
        updatedAt: twoDaysAgo,
    },
    {
        memoId: 'local-memo-2',
        content: '## 读书笔记\n\n- 保持好奇\n- 多观察，也多提问',
        tag: '阅读',
        isPinned: false,
        creatorType: 'user',
        creatorId: 'local-user',
        userName: '本地演示',
        createdAt: twoDaysAgo,
        updatedAt: twoDaysAgo,
    },
];

export function randomLocalMemo(): MemoItem | undefined {
    return items[Math.floor(Math.random() * items.length)];
}

export async function resolveMemoRoute(request: Request, empty: boolean) {
    const url = new URL(request.url);
    const path = url.pathname;
    if (!path.startsWith('/api/memo/')) return undefined;
    const route = path.slice('/api/memo/'.length);
    if (route === 'insights' || route.startsWith('insights/')) {
        return resolveMemoInsightRoute(request, route, empty ? [] : items);
    }
    if (request.method === 'POST' && (route === 'import/preview' || route === 'import')) {
        return resolveMemoImport(request, route === 'import/preview', empty, items);
    }
    if (request.method === 'GET') {
        if (route === 'trash') return [] satisfies RecycleMemoItem[];
        if (route === 'sprouts') return [] satisfies SproutRecord[];
        if (route === 'sprouts/options') return {models: [], tools: []} satisfies SproutOptions;
    }
    if (route === 'list' && request.method === 'GET') {
        const keyword = (url.searchParams.get('keyword') || '').toLowerCase();
        const creatorType = url.searchParams.get('creator_type') || '';
        return (empty ? [] : items).filter(item => {
            if (creatorType && (item.creatorType || 'user') !== creatorType) return false;
            return `${item.content} ${item.tag}`.toLowerCase().includes(keyword);
        });
    }
    if (route === 'knowledge_graph' && request.method === 'GET') return {nodes: [], links: [], stats: {memoCount: 0, tagCount: 0, semanticLinkCount: 0}};
    if (route === 'sync_vectors' && request.method === 'POST') return {totalCount: items.length, syncedCount: items.length};
    if (route === 'batch_delete' && request.method === 'POST') {
        const data = await request.json() as {memo_ids?: string[]; memoIds?: string[]};
        const rawIds = Array.isArray(data.memo_ids) ? data.memo_ids : (Array.isArray(data.memoIds) ? data.memoIds : []);
        const idSet = new Set(rawIds.map(id => String(id)));
        const deletedIds = items.filter(item => idSet.has(item.memoId)).map(item => item.memoId);
        items = items.filter(item => !idSet.has(item.memoId));
        return {deletedCount: deletedIds.length, deletedIds};
    }
    if (route === 'create' && request.method === 'POST') {
        const data = await request.json() as CreateMemoParams;
        const item: MemoItem = {
            memoId: `local-${createRequestKey()}`,
            content: data.content,
            tag: data.tag || '',
            isPinned: !!data.isPinned,
            creatorType: 'user',
            creatorId: 'local-user',
            userName: '本地演示',
            createdAt: new Date().toISOString(),
            updatedAt: new Date().toISOString(),
        };
        items = [item, ...items];
        return item;
    }
    const [action, id] = route.split('/');
    const index = items.findIndex(item => item.memoId === id);
    if (index < 0) return undefined;
    if (action === 'detail' && request.method === 'GET') return items[index];
    if (action === 'update' && request.method === 'PUT') {
        const data = await request.json() as Partial<CreateMemoParams>;
        items[index] = {...items[index], ...data, updatedAt: new Date().toISOString()};
        return items[index];
    }
    if (action === 'delete' && request.method === 'DELETE') {items = items.filter(item => item.memoId !== id); return null;}
    return undefined;
}
