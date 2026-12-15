import {useEffect, useState} from 'react';
import {createRequestKey} from '../utils/requestKey';
import {proposalImage, reviewChapter, previewVideo, transcriptPage} from '../api/videoNote';
import type {TranscriptPage, VideoPreview} from '../types/api/videoNote';

export function useTranscriptPage(id: string, q: string, chapter: number | undefined, offset: number) {
    const [state, set] = useState<{data?: TranscriptPage; error?: string}>({});
    useEffect(() => {
        const controller = new AbortController();
        const timer = setTimeout(async () => {
            set({});
            try {
                const data = await transcriptPage(id, {q, chapter, offset}, controller.signal);
                if (!controller.signal.aborted) set({data});
            } catch {
                if (!controller.signal.aborted) set({error: '字幕暂时不可用，请稍后重试'});
            }
        }, q ? 280 : 0);
        return () => {clearTimeout(timer); controller.abort();};
    }, [id, q, chapter, offset]);
    return state;
}

export function useVideoPreview(id: string) {
    const [preview, set] = useState<VideoPreview>();
    useEffect(() => {
        const controller = new AbortController();
        let timer: ReturnType<typeof setTimeout>;
        async function load() {
            try {
                const data = await previewVideo(id, controller.signal);
                if (!controller.signal.aborted) set(data);
                if (data.revision) return;
            } catch {
                if (!controller.signal.aborted) set({stage: '预览暂不可用，正在重试', content: ''});
            }
            if (!controller.signal.aborted) timer = setTimeout(load, 6000);
        }
        void load();
        return () => {clearTimeout(timer); controller.abort();};
    }, [id]);
    return preview;
}


export function useChapterReview(id: string, chapter: number) {
    const [state, set] = useState<'ready' | 'pending' | 'done' | 'error'>('ready');
    const [key] = useState(createRequestKey);
    async function submit() {
        set('pending');
        try {
            await reviewChapter(id, chapter, key);
            set('done');
        } catch {
            set('error');
        }
    }
    return {state, submit};
}

export function useProposalImage(id: string, index: number) {
    const [image, set] = useState<string>();
    useEffect(() => {
        const controller = new AbortController();
        let url = '';
        void proposalImage(id, index, controller.signal).then(blob => {
            if (!controller.signal.aborted) {
                url = URL.createObjectURL(blob);
                set(url);
            }
        }).catch(() => {if (!controller.signal.aborted) set('');});
        return () => {
            controller.abort();
            if (url) URL.revokeObjectURL(url);
        };
    }, [id, index]);
    return image;
}
