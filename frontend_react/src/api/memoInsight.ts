import request from '../utils/request';
import type {InsightDetail, InsightHistory, InsightInput, InsightPreview, InsightScope} from '../types/api/memoInsight';

const base = '/memo/insights';

export const previewInsight = (scope: InsightScope, signal: AbortSignal) =>
    request.post<unknown, InsightPreview>(`${base}/preview`, scope, {signal});

export const createInsight = (data: InsightInput, signal: AbortSignal) =>
    request.post<unknown, InsightDetail>(base, data, {signal});

export const getInsightHistory = (signal: AbortSignal) =>
    request.get<unknown, InsightHistory>(base, {signal});

export const getInsight = (id: string, signal: AbortSignal) =>
    request.get<unknown, InsightDetail>(`${base}/${id}`, {signal});

export const deleteInsight = (id: string, signal: AbortSignal) =>
    request.delete<unknown, void>(`${base}/${id}`, {signal});
