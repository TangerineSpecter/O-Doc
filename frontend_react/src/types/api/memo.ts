export interface MemoSource {
    kind: 'web' | 'article' | 'book' | 'memo';
    title: string;
    url?: string;
    domain?: string;
    id?: string;
    collId?: string;
    coll_id?: string;
}

export interface MemoItem {
    memoId: string;
    content: string;
    tag: string;
    isPinned: boolean;
    sources?: MemoSource[];
    userId?: string;
    userName?: string;
    agentName?: string;
    agent?: {
        name?: string;
    };
    creatorType?: 'agent' | 'user';
    creatorId?: string;
    creatorName?: string;
    authorType?: 'agent' | 'user';
    createdByType?: 'agent' | 'user';
    createdAt: string;
    updatedAt: string;
}

export interface CreateMemoParams {
    content: string;
    tag?: string;
    isPinned?: boolean;
}

export interface MemoListParams {
    keyword?: string;
    creator_type?: 'agent' | 'user';
}

export interface BatchDeleteMemosResult {
    deletedCount: number;
    deletedIds: string[];
}

export interface MemoGraphNode {
    id: string;
    name: string;
    category: 'memo' | 'tag';
    value: number;
    symbolSize: number;
    memo?: MemoItem;
}

export interface MemoGraphLink {
    source: string;
    target: string;
    relation: '标签' | '相似' | string;
    value: number;
    similarity?: number;
}

export interface MemoKnowledgeGraphStats {
    memoCount: number;
    tagCount: number;
    semanticLinkCount: number;
}

export interface MemoKnowledgeGraph {
    nodes: MemoGraphNode[];
    links: MemoGraphLink[];
    stats: MemoKnowledgeGraphStats;
}

export interface MemoKnowledgeGraphParams extends MemoListParams {
    tag?: string;
    creator_type?: 'agent' | 'user';
    creator_id?: string;
    creator_name?: string;
    limit?: number;
    threshold?: number;
}

export interface MemoVectorSyncResult {
    totalCount: number;
    syncedCount: number;
}

export type MemoImportRow = {
    rowNumber: number;
} & (
    | {status: 'ready' | 'duplicate'; content: string; tag: string}
    | {status: 'invalid'; message: string}
);

export interface MemoImportPreview {
    rows: MemoImportRow[];
    readyCount: number;
    duplicateCount: number;
    invalidCount: number;
}

export interface MemoImportResult {
    importedCount: number;
    skippedCount: number;
}
