import type {MemoItem} from '../types/api/memo';

export type MemoCreatorScope = 'all' | 'user' | 'agent';

export interface MemoCreatorMeta {
    key: string;
    name: string;
    isAgent: boolean;
    creatorType: 'agent' | 'user';
    creatorId: string;
}

export function getMemoCreatorMeta(memo: MemoItem): MemoCreatorMeta {
    const source = memo as MemoItem & {
        agentName?: string;
        agent_name?: string;
        agent?: { name?: string };
        authorType?: 'agent' | 'user';
        creator_type?: 'agent' | 'user';
        creator_id?: string;
        creator_name?: string;
        createdByType?: 'agent' | 'user';
        createdByName?: string;
        user_id?: string;
        user_name?: string;
        authorName?: string;
    };
    const creatorType = source.creatorType || source.creator_type;
    const agentName = source.creatorName
        || source.creator_name
        || source.agentName
        || source.agent_name
        || source.agent?.name;
    const isAgent = creatorType === 'agent'
        || Boolean(agentName)
        || source.authorType === 'agent'
        || source.createdByType === 'agent';
    const creatorId = source.creatorId
        || source.creator_id
        || (isAgent ? '' : source.userId || source.user_id || '');
    const name = isAgent
        ? agentName || creatorId || 'Agent'
        : source.userName
            || source.user_name
            || source.authorName
            || source.createdByName
            || source.creatorName
            || source.creator_name
            || creatorId
            || '未知账号';

    const type = isAgent ? 'agent' : 'user';
    return {
        key: `${type}:${creatorId || `name:${name}`}`,
        name,
        isAgent,
        creatorType: type,
        creatorId,
    };
}

export function matchesCreatorScope(memo: MemoItem, scope: MemoCreatorScope): boolean {
    if (scope === 'all') return true;
    const creator = getMemoCreatorMeta(memo);
    return scope === 'agent' ? creator.isAgent : !creator.isAgent;
}

export function toggleSelectAllIds(currentSelected: Set<string>, visibleIds: string[]): Set<string> {
    if (visibleIds.length === 0) return new Set(currentSelected);
    const allSelected = visibleIds.every(id => currentSelected.has(id));
    const next = new Set(currentSelected);
    if (allSelected) {
        visibleIds.forEach(id => next.delete(id));
    } else {
        visibleIds.forEach(id => next.add(id));
    }
    return next;
}

export function pruneSelectedIds(currentSelected: Set<string>, validIds: Iterable<string>): Set<string> {
    const valid = new Set(validIds);
    const next = new Set<string>();
    currentSelected.forEach(id => {
        if (valid.has(id)) next.add(id);
    });
    return next;
}
