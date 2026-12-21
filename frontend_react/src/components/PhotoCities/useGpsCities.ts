import {useEffect, useMemo, useRef, useState} from 'react';
import {bindCity, lookup} from '../../api/photoCities';
import type {GeoLocation, CityCandidate} from '../../types/api/setting';
import {boundCity, possibleMatch} from '../../utils/photoCities';
import {message, type Library} from './useCityLibrary';

export function useGpsCities(key: string, library: Library, manual: boolean, onChange: (city?: GeoLocation) => void) {
    const [completed, complete] = useState<object>();
    const request = useMemo(() => ({key}), [key]);
    const [status, setStatus] = useState('');
    const [options, setOptions] = useState<CityCandidate[]>([]);
    const autoSelected = useRef(false);
    const latest = useRef({library, onChange});
    useEffect(() => {latest.current = {library, onChange};});
    const enabled = library.service?.enabled && library.service.autoGps && !library.error;
    useEffect(() => {
        if (manual || !enabled) return;
        if (autoSelected.current) {
            autoSelected.current = false;
            latest.current.onChange();
        }
        if (!key) return;
        let live = true;

        const run = async () => {
            setOptions([]);
            setStatus('');
            const results = new Map<string, CityCandidate>();
            let missing = false;
            const cities = latest.current.library.cities;
            for (const pair of key.split(';')) {
                const [latitude, longitude] = pair.split(',').map(Number);
                const [result] = await lookup({latitude, longitude, automatic: true});
                if (!live) return;
                if (!result) { missing = true; continue; }
                const id = boundCity(cities, result)?.id || 'geo:' + result.geonameId;
                results.set(id, result);
            }
            const values = [...results.values()];
            const candidate = values[0];
            if (!candidate) { setStatus('未找到附近城市，请手动选择'); return; }
            const known = boundCity(cities, candidate);
            if (values.length > 1 || missing || (!known && cities.some(city => possibleMatch(city, candidate)))) {
                setStatus(values.length > 1 ? '识别到多个城市，请选择组图地点' :
                    missing ? '部分坐标未匹配，请确认城市' : '可能已有相同城市，请选择已有地点或确认新增');
                setOptions(values);
                return;
            }
            const chosen = known ?? await bindCity(candidate);
            if (!live) return;
            latest.current.library.remember(chosen);
            autoSelected.current = true;
            latest.current.onChange(chosen);
            setStatus(known ? 'GPS 已关联已有城市' : 'GPS 已识别并加入地点库');
        };
        const timer = window.setTimeout(() => run().catch(error => {
            if (live) setStatus(message(error) + '，可手动选择或继续保存');
        }).finally(() => { if (live) complete(request); }), 200);
        return () => { live = false; window.clearTimeout(timer); };
    }, [key, enabled, manual, request]);
    const pending = !!key && !manual && (library.loading || (!!enabled && completed !== request));
    if (pending) return {pending, status: '正在识别拍摄城市…', options: []};
    if (manual || !enabled || !key) return {pending, status: '', options: []};
    return {pending, status, options};
}
