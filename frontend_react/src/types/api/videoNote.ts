export interface VideoNoteJob {
    id: string;
    state: 'queued' | 'running' | 'awaiting_upload' | 'failed' | 'expired' | 'review' | 'completed';
    stage: string;
    title: string;
    sourceUrl: string;
    message: string;
    articleId: string;
    createdAt: string;
}

export interface TranscriptPage {
    source: string;
    chapters: {index: number; title: string; startMs: number; endMs?: number}[];
    total: number;
    rows: {index: number; startMs: number; endMs: number; text: string; before?: string; after?: string; origin?: string}[];
}
export interface VideoPreview {
    stage: string;
    content: string;
    changed?: boolean;
    revision?: string;
    original?: string;
    pictures?: number;
}
