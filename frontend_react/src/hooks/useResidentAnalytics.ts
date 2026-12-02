import {useEffect, useState} from 'react';
import axios from 'axios';
import {getResidentAnalytics} from '../api/residentAnalytics';
import type {AnalyticsFilters, ResidentAnalytics, ResidentAnalyticsSourceError} from '../types/api/residentAnalytics';

export function useResidentAnalytics(filters: AnalyticsFilters, refresh: number, valid: boolean) {
    const {start_date, end_date, actor_id} = filters;
    const key = JSON.stringify([start_date, end_date, actor_id, refresh, valid]);
    const [result, setResult] = useState<{key: string; data: ResidentAnalytics | null; error: string; progress?: string} | null>(null);
    useEffect(() => {
        let controller = new AbortController();
        let timer: ReturnType<typeof setTimeout> | undefined;
        let disposed = false;
        let pending = true;
        const fetchReport = () => {
            if (disposed || document.hidden) return;
            controller.abort();
            controller = new AbortController();
            const signal = controller.signal;
            getResidentAnalytics({start_date, end_date, actor_id}, signal).then(data => {
                if (disposed || signal.aborted) return;
                if ('archivePending' in data) {
                    pending = true;
                    setResult({key, data: null, error: '', progress: `后台已整理 ${data.readyDays} / ${data.totalDays} 天，完成后自动显示`});
                    timer = setTimeout(fetchReport, 3000);
                } else {
                    pending = false;
                    setResult({key, data, error: ''});
                }
            }).catch((error: unknown) => {
                const response = axios.isAxiosError<ResidentAnalyticsSourceError>(error) ? error.response : undefined;
                const message = response?.status === 409
                    ? response.data.msg : '居民数据加载失败，请刷新重试';
                if (!disposed && !signal.aborted) {
                    pending = false;
                    setResult({key, data: null, error: message});
                }
            });
        };
        const onVisibility = () => {
            clearTimeout(timer);
            if (document.hidden) controller.abort();
            else if (valid && pending) fetchReport();
        };
        setResult(null);
        if (valid) {
            document.addEventListener('visibilitychange', onVisibility);
            fetchReport();
        }
        return () => {
            disposed = true;
            document.removeEventListener('visibilitychange', onVisibility);
            controller.abort();
            clearTimeout(timer);
        };
    }, [start_date, end_date, actor_id, key, valid]);
    // A new filter key immediately hides the old data, even before the effect cancels its request.
    const current = valid && result?.key === key;
    return {data: current ? result.data : null, residents: current ? result.data?.residents || [] : [],
        progress: current ? result.progress : null, loading: valid && (!current || Boolean(result.progress)), error: current ? result.error : ''};
}
