import {useEffect, useState} from 'react';
import {getAgentRunRecord} from '../api/setting';
import type {AgentRunRecordConfig} from '../types/api/setting';

export function useAgentRunRecord(id?: string | null) {
    const [record, setRecord] = useState<AgentRunRecordConfig | null>(null);
    const [error, setError] = useState('');
    useEffect(() => {
        let live = true, inFlight = false, terminal = false;
        let controller = new AbortController();
        let timer: ReturnType<typeof setInterval> | undefined;
        setRecord(null); setError('');
        if (!id) return;
        const reload = async () => {
            if (inFlight || terminal || document.hidden) return;
            inFlight = true;
            controller.abort();
            controller = new AbortController();
            try {
                const value = await getAgentRunRecord(id, controller.signal);
                if (live && !controller.signal.aborted) {
                    setRecord(value);
                    setError('');
                    if (value.status !== 'running') {
                        terminal = true;
                        clearInterval(timer);
                    }
                }
            } catch (e) {
                if (live && !controller.signal.aborted) setError(e instanceof Error ? e.message : '执行详情刷新失败');
            } finally {inFlight = false;}
        };
        timer = setInterval(() => {void reload();}, 10000);
        void reload();
        const onVisibility = () => {if (!document.hidden && !terminal) void reload();};
        document.addEventListener('visibilitychange', onVisibility);
        return () => {
            live = false;
            controller.abort();
            clearInterval(timer);
            document.removeEventListener('visibilitychange', onVisibility);
        };
    }, [id]);
    return {record, error};
}
