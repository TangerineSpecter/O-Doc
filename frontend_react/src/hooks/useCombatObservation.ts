import {useEffect, useState} from 'react';
import {getCombatSnapshot} from '../api/combat';
import type {CombatEvent, CombatSnapshot} from '../types/api/combat';
import {mergePartyHistory} from '../components/Combat/partyObservationRecords';
import {appendCombatEvents} from '../components/Combat/presentation';

const OPEN_COMBAT_STATUSES = new Set(['preparing', 'active', 'paused', 'settling']);

export function useCombatObservation(id: string) {
    const [data, setData] = useState<{id: string; snapshot: CombatSnapshot; events: CombatEvent[]} | null>(null);
    const [error, setError] = useState('');
    useEffect(() => {
        let cursor = 0, active = true, pending = false, archivedComplete = false;
        let controller = new AbortController();
        let timer: number | undefined;
        const load = async () => {
            if (pending || document.hidden || archivedComplete) return;
            pending = true;
            controller = new AbortController();
            const signal = controller.signal;
            try {
                do {
                    const snapshot = await getCombatSnapshot(id, cursor, signal);
                    if (!active || signal.aborted) return;
                    cursor = snapshot.nextCursor;
                    setData(previous => {
                        const sameRun = previous?.id === id;
                        const party = snapshot.party;
                        const priorParty = sameRun ? previous.snapshot.party : null;
                        return {id, snapshot: party ? {...snapshot, party: {...party,
                            events: mergePartyHistory(priorParty?.id === party.id ? priorParty.events : [], party.events)}} : snapshot,
                            events: appendCombatEvents(sameRun ? previous.events : [], snapshot.events)};
                    });
                    setError('');
                    if (!snapshot.hasMore) {
                        const finished = !OPEN_COMBAT_STATUSES.has(snapshot.status)
                            && snapshot.party?.status !== 'active' && !snapshot.promotionBusy;
                        archivedComplete = Boolean(snapshot.historyArchived) || finished;
                        if (archivedComplete && timer !== undefined) window.clearInterval(timer);
                        break;
                    }
                } while (active && !document.hidden);
            } catch (e) {if (active && !signal.aborted) setError(e instanceof Error ? e.message : '连接中断');}
            finally {pending = false;}
        };
        setError('');
        timer = window.setInterval(() => {void load();}, 2000);
        void load();
        const visibility = () => {if (document.hidden) controller.abort(); else void load();};
        document.addEventListener('visibilitychange', visibility);
        return () => {active = false; controller.abort(); window.clearInterval(timer); document.removeEventListener('visibilitychange', visibility);};
    }, [id]);
    return {snapshot: data?.id === id ? data.snapshot : null, events: data?.id === id ? data.events : [], error};
}
