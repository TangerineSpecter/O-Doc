export type InsightScheme = 'themes' | 'values' | 'inversion' | 'second_order' | 'reflection' | 'mbti';

export interface InsightScope {
    startDate?: string | null;
    endDate?: string | null;
    tags: string[];
    timeZone: string;
}

export interface InsightPreview {
    noteCount: number;
    overBudget: boolean;
}

export interface InsightSummary {
    id: string;
    scheme: InsightScheme;
    scope: InsightScope;
    title: string;
    noteCount: number;
    createdAt: string;
}

export interface InsightReport {
    title: string;
    summary: string;
    findings: {title: string; detail: string; sourceIds: string[]}[];
    nextStep: string;
}

export type InsightDetail = InsightSummary & {processedCount: number} & (
    {status: 'ready'; result: InsightReport; availableSourceIds: string[]} |
    {status: 'pending' | 'running' | 'failed'; error: string}
);

export interface InsightHistory {
    reports: InsightSummary[];
    activeJob: InsightDetail | null;
}

export interface InsightInput {
    scheme: InsightScheme;
    scope: InsightScope;
    requestKey: string;
}
