import {createRequestKey} from '../utils/requestKey';
import request from '../utils/request';
import type {TranscriptPage, VideoPreview, VideoNoteJob} from '../types/api/videoNote';

const base = '/article/video-notes/jobs';

export const listVideoJobs = (collId: string): Promise<VideoNoteJob[]> =>
    request.get(base, {params: {collId}});

export const createVideoJob = (collId: string, shareText: string, requestId: string): Promise<VideoNoteJob> =>
    request.post(base, {collId, shareText, requestId});

export const retryVideoJob = (id: string): Promise<VideoNoteJob> => request.post(`${base}/${id}/retry`);

export async function uploadVideo(id: string, file: File, progress: (value: number) => void): Promise<VideoNoteJob> {
    const session = createRequestKey();
    const bytes = 8 * 1024 ** 2;
    let job: VideoNoteJob | undefined;
    for (let offset = 0; offset < file.size; offset += bytes) {
        const data = new FormData();
        const chunk = file.slice(offset, offset + bytes);
        data.append('file', chunk, file.name);
        data.append('session', session);
        data.append('total', String(file.size));
        data.append('offset', String(offset));
        if (globalThis.crypto?.subtle) {
            const sum = await crypto.subtle.digest('SHA-256', await chunk.arrayBuffer());
            data.append('digest', Array.from(new Uint8Array(sum), b => b.toString(16).padStart(2, '0')).join(''));
        }
        job = await request.post(`${base}/${id}/upload`, data, {timeout: 600000});
        progress(Math.round((offset + chunk.size) / file.size * 100));
    }
    if (!job) throw new Error('视频为空');
    return job;
}

export const previewVideo = (id: string, signal: AbortSignal): Promise<VideoPreview> =>
    request.get(`${base}/${id}/preview`, {signal});

export const transcriptPage = (id: string, params: {q: string; chapter?: number; offset: number},
                               signal: AbortSignal): Promise<TranscriptPage> =>
    request.get(`/article/video-notes/${id}/transcript`, {params, signal});

export const reviewChapter = (id: string, chapter: number, requestId: string): Promise<VideoNoteJob> =>
    request.post(`/article/video-notes/${id}/review`, {chapter, requestId});

export const applyReview = (id: string, revision: string): Promise<VideoNoteJob> =>
    request.post(`${base}/${id}/apply`, {revision});

export const proposalImage = (id: string, index: number, signal: AbortSignal) =>
    request.get<never, Blob>(`${base}/${id}/pictures/${index}`, {responseType: 'blob', signal});
