import {useCallback, useEffect, useRef, useState} from 'react';
import {getAgentWorldSummary} from '../api/setting';
import type {AgentWorldSummary} from '../types/api/setting';

export function useAgentWorld(paused = false) {
    const [summary, setSummary] = useState<AgentWorldSummary | null>(null);
    const [agentId, setAgentId] = useState('');
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const requestId = useRef(0);
    const loadAbort = useRef<AbortController | null>(null);
    const wasPausedRef = useRef(paused);

    const load = useCallback(async (quiet = false) => {
        const currentRequest = ++requestId.current;
        loadAbort.current?.abort();
        const controller = new AbortController();
        loadAbort.current = controller;
        if (!quiet) setLoading(true);
        try {
            const summaryResult = await getAgentWorldSummary(controller.signal);
            if (currentRequest !== requestId.current) return;
            setSummary(summaryResult);
            setError('');
        } catch (loadError) {
            if (controller.signal.aborted || currentRequest !== requestId.current) return;
            setError(loadError instanceof Error ? loadError.message : '加载 Agent 世界失败');
        } finally {
            if (loadAbort.current === controller) loadAbort.current = null;
            if (currentRequest === requestId.current && !quiet) setLoading(false);
        }
    }, []);

    useEffect(() => {
        void load();
        return () => {
            requestId.current += 1;
            loadAbort.current?.abort();
        };
    }, [load]);

    useEffect(() => {
        if (wasPausedRef.current && !paused) {
            void load(true);
        }
        wasPausedRef.current = paused;
        if (paused) return undefined;
        const interval = summary?.activeAgentCount ? 5000 : 30000;
        const timer = window.setInterval(() => {
            if (document.hidden) return;
            void load(true);
        }, interval);
        return () => window.clearInterval(timer);
    }, [load, paused, summary?.activeAgentCount]);

    return {
        summary,
        agentId,
        setAgentId,
        loading,
        error,
        reload: load,
    };
}
