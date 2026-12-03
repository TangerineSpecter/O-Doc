import request from '../utils/request';
import type {
    BatchDeleteMemosResult,
    CreateMemoParams,
    MemoImportPreview,
    MemoImportResult,
    MemoItem,
    MemoKnowledgeGraph,
    MemoKnowledgeGraphParams,
    MemoListParams,
    MemoVectorSyncResult
} from '../types/api/memo';

export type {
    BatchDeleteMemosResult,
    CreateMemoParams,
    MemoImportPreview,
    MemoImportResult,
    MemoItem,
    MemoKnowledgeGraph,
    MemoKnowledgeGraphParams,
    MemoListParams,
    MemoSource,
    MemoVectorSyncResult,
} from '../types/api/memo';

export const getMemoList = (params?: MemoListParams) => {
    return request.get<any, MemoItem[]>('/memo/list', {params});
};

export const getMemoDetail = (memoId: string) => {
    return request.get<any, MemoItem>(`/memo/detail/${memoId}`);
};

export const getMemoKnowledgeGraph = (params?: MemoKnowledgeGraphParams) => {
    return request.get<any, MemoKnowledgeGraph>('/memo/knowledge_graph', {params});
};

export const syncMemoVectors = () => {
    return request.post<any, MemoVectorSyncResult>('/memo/sync_vectors');
};

export const createMemo = (data: CreateMemoParams) => {
    return request.post<any, MemoItem>('/memo/create', data);
};

export const updateMemo = (memoId: string, data: Partial<CreateMemoParams>) => {
    return request.put<any, MemoItem>(`/memo/update/${memoId}`, data);
};

export const deleteMemo = (memoId: string) => {
    return request.delete<any, void>(`/memo/delete/${memoId}`);
};

export const batchDeleteMemos = (memoIds: string[]) => {
    return request.post<any, BatchDeleteMemosResult>('/memo/batch_delete', {memo_ids: memoIds});
};

export const previewMemoImport = (file: File) => {
    const body = new FormData();
    body.append('file', file);
    return request.post<unknown, MemoImportPreview>('/memo/import/preview', body);
};

export const importMemos = (file: File, rowNumbers: number[]) => {
    const body = new FormData();
    body.append('file', file);
    for (const row of rowNumbers) body.append('rows', String(row));
    return request.post<unknown, MemoImportResult>('/memo/import', body);
};
