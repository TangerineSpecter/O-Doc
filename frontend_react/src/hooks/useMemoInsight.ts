import {useEffect, useRef, useState} from 'react';
import {createInsight, deleteInsight, getInsight, getInsightHistory, previewInsight} from '../api/memoInsight';
import type {InsightDetail, InsightHistory, InsightPreview, InsightScheme, InsightScope} from '../types/api/memoInsight';
import {createRequestKey} from '../utils/requestKey';

const message = (error: unknown, fallback: string) => error instanceof Error ? error.message : fallback;
const isActive = (detail: InsightDetail | null) => detail?.status === 'pending' || detail?.status === 'running';

export function useInsightPreview(scope: InsightScope | null) {
    const [result, setResult] = useState<{scope: InsightScope; data?: InsightPreview; error?: string}>();
    const [attempt, setAttempt] = useState(0);

    useEffect(() => {
        if (!scope) return;
        const control = new AbortController();
        const timer = window.setTimeout(() => {
            previewInsight(scope, control.signal).then(
                data => {if (!control.signal.aborted) setResult({scope, data});},
                error => {if (!control.signal.aborted) setResult({scope, error: message(error, '无法获取匹配条数')});},
            );
        }, 160);
        return () => {
            window.clearTimeout(timer);
            control.abort();
        };
    }, [scope, attempt]);

    return {
        data: result?.scope === scope ? result?.data : undefined,
        error: result?.scope === scope ? result?.error : undefined,
        retry: () => {setResult(undefined); setAttempt(value => value + 1);},
    };
}

export function useMemoInsight() {
    const [history, setHistory] = useState<InsightHistory>();
    const [historyError, setHistoryError] = useState('');
    const [historyAttempt, setHistoryAttempt] = useState(0);
    const [detail, setDetail] = useState<InsightDetail | null>(null);
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    const [pollAttempt, setPollAttempt] = useState(0);
    const [pollError, setPollError] = useState('');
    const action = useRef<AbortController | null>(null);
    const restored = useRef(false);

    useEffect(() => () => action.current?.abort(), []);

    useEffect(() => {
        const control = new AbortController();
        getInsightHistory(control.signal).then(data => {
            if (control.signal.aborted) return;
            setHistory(data);
            setHistoryError('');
            if (!restored.current && data.activeJob && !action.current) setDetail(data.activeJob);
            restored.current = true;
        }, error => {
            if (!control.signal.aborted) setHistoryError(message(error, '无法加载历史洞察'));
        });
        return () => control.abort();
    }, [historyAttempt]);

    const activeId = isActive(detail) ? detail?.id : null;
    useEffect(() => {
        if (!activeId) return;
        const control = new AbortController();
        let timer: number;
        const poll = async () => {
            try {
                const next = await getInsight(activeId, control.signal);
                if (control.signal.aborted) return;
                setDetail(current => current?.id === activeId ? next : current);
                if (isActive(next)) timer = window.setTimeout(poll, 1100);
                if (next.status === 'ready') setHistoryAttempt(value => value + 1);
            } catch (error) {
                if (!control.signal.aborted) setPollError(message(error, '无法获取生成进度'));
            }
        };
        timer = window.setTimeout(poll, 650);
        return () => {
            window.clearTimeout(timer);
            control.abort();
        };
    }, [activeId, pollAttempt]);

    async function run(work: (signal: AbortSignal) => Promise<void>) {
        if (action.current) return;
        const control = new AbortController();
        action.current = control;
        setBusy(true);
        setError('');
        setPollError('');
        try {
            await work(control.signal);
        } catch (error) {
            if (!control.signal.aborted) setError(message(error, '操作失败，请重试'));
        } finally {
            action.current = null;
            if (!control.signal.aborted) setBusy(false);
        }
    }

    const start = (scheme: InsightScheme, scope: InsightScope) => run(async signal => {
        const next = await createInsight({scheme, scope, requestKey: createRequestKey()}, signal);
        setDetail(next);
        if (next.status === 'ready') setHistoryAttempt(value => value + 1);
    });

    return {
        history, historyError, detail, error, busy, pollError,
        refreshHistory: () => {setHistoryError(''); setHistoryAttempt(value => value + 1);},
        retryPoll: () => {setPollError(''); setPollAttempt(value => value + 1);},
        clear: () => {setDetail(null); setError(''); setPollError('');},
        start,
        open: (id: string) => run(async signal => setDetail(await getInsight(id, signal))),
        remove: (id: string) => run(async signal => {
            await deleteInsight(id, signal);
            setHistory(current => current && {...current, reports: current.reports.filter(report => report.id !== id)});
            setDetail(null);
        }),
    };
}
