import {useEffect, useRef, useState} from 'react';
import {actOnTravel, getTravel} from '../api/travel';
import type {TravelJourney, TravelOperation} from '../types/api/travel';

const TERMINAL_TRAVEL_STATUSES = new Set(['completed', 'failed', 'cancelled', 'skipped']);

/** 打开的详情独立刷新；操作前发出的查询不能覆盖操作结果。 */
export function useTravelDetail(initial: TravelJourney, skipInitialFetch = false) {
    const [journey, setJourney] = useState(initial);
    const [error, setError] = useState('');
    const epoch = useRef(0);
    const mutating = useRef(false);
    const refresh = useRef<() => void>(() => undefined);
    const fetchedIdRef = useRef('');
    const photoStatus = journey.snapshot.photo?.status;
    const shouldPoll = !TERMINAL_TRAVEL_STATUSES.has(journey.status)
        || photoStatus === 'pending' || photoStatus === 'generating';
    useEffect(() => {
        setJourney(initial);
        setError('');
    }, [initial]);
    useEffect(() => {
        let controller = new AbortController();
        let live = true;
        let inFlight = false;
        const reload = async () => {
            if (inFlight || mutating.current || document.hidden) return;
            inFlight = true;
            controller.abort();
            controller = new AbortController();
            const version = epoch.current;
            try {
                const result = await getTravel(initial.id, controller.signal);
                if (live && version === epoch.current) {setJourney(result); setError('');}
            } catch (e) {
                if (live && !controller.signal.aborted && version === epoch.current) setError(e instanceof Error ? e.message : '旅行详情刷新失败');
            } finally {
                inFlight = false;
            }
        };
        refresh.current = () => {void reload();};
        if (!skipInitialFetch && fetchedIdRef.current !== initial.id) {
            fetchedIdRef.current = initial.id;
            void reload();
        }
        let timer: ReturnType<typeof setInterval> | undefined;
        const onVisibility = () => {if (!document.hidden) void reload();};
        if (shouldPoll) {
            timer = setInterval(() => {void reload();}, 15000);
            document.addEventListener('visibilitychange', onVisibility);
        }
        return () => {
            live = false;
            epoch.current += 1;
            controller.abort();
            clearInterval(timer);
            if (shouldPoll) document.removeEventListener('visibilitychange', onVisibility);
            refresh.current = () => undefined;
        };
    }, [initial.id, shouldPoll, skipInitialFetch]);
    const act = async (action: TravelOperation, extra?: {assetId?: string; confirmCharge?: boolean}) => {
        const version = ++epoch.current;
        mutating.current = true;
        try {
            const result = await actOnTravel(initial.id, action, extra);
            if (version === epoch.current) {
                setJourney(previous => ({...result, nodes: previous.nodes}));
                setError('');
            }
        } finally {
            mutating.current = false;
            refresh.current();
        }
    };
    return {journey, error, act};
}
